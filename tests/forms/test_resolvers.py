"""Form-mutation construction, omitted-field, binding and save-time seam tests.

Package-side contracts include generated input and returned-form identities,
private data/file mappings, original exception details and optimizer-plan state.
Consumer-visible construction hooks, scoped choices, narrowed updates and the
plain form's write-phase guard and expired deadline live in
``examples/fakeshop/test_query/test_form_construction_api.py``; omitted relation
keys, replacement and decode refusals (a hidden Relay many-to-many member
and an ``async def get_queryset`` relation target included) live in
``examples/fakeshop/test_query/test_form_relation_binding_api.py``. An explicit
``null`` the form coerces to a storable value is answered over HTTP by the shipped
prefixed item forms and ``updateItemViaForm`` in ``test_products_api.py``, and on a
required image by a holder form in ``test_uploads_api.py``.

The shipped form surfaces are exercised by ``test_products_api.py``,
``test_library_api.py``, ``test_scalars_mutation_api.py`` and
``test_uploads_api.py`` under ``examples/fakeshop/test_query/``.

Also kept here because fakeshop has no column or form for them: the save-time
rule for a ``blank=True, null=False`` column the form cleans to a value it cannot
store (``None``, foreign key included, or ``""`` on a column that stores no empty
string) over a non-text choice column, a PostgreSQL ``ArrayField`` (fakeshop runs
on SQLite) and a plain integer column; a model ``save()`` narrowing an update's
``update_fields`` away from that column (the ``"__all__"`` envelope) or naming it
by field name or ``attname`` (its ``null`` error); a consumer ``ValidationError``
raised before the row saves (mapped as raised); a refused save of a sibling row
or a failure after the row saved (the ``"__all__"`` envelope); a retried save
(the attempt that raised is read); a ``ModelForm.save()`` override over a
client-assigned key; a field that is no model-choice field over a relation column, handed the
row's key sent or omitted; fields whose widget reads several form-data keys
(PostgreSQL's ``SplitArrayField``, a consumer ``MultiValueField``); and an update
omitting a column through consumer code fakeshop's forms do not declare (a lossy
``DateField`` subclass, a ``disabled`` field, a hook's bound value or fresh copy of the
row, a ``clean_<field>``, a form or model ``clean()``, an ``HStoreField``-shaped column),
and a decimal past PostgreSQL ``numeric``'s format in a column with no ``max_digits``
(which fakeshop cannot declare on the Django floor), written through an alias that reads
as PostgreSQL. A value the write alias cannot store is refused before model validation
inside ``is_valid()`` converts or binds it: a ``clean_<field>``'s value beside a form error
collected before it; a bounded decimal past ``numeric``'s format under a two-field and a
conditional ``UniqueConstraint`` and ``unique_together`` (fakeshop's live row runs on
SQLite); a model's own ``clean_fields`` / ``validate_unique`` / ``validate_constraints``
overrides, each run once with the refused column excluded; a ``validate_unique`` a
``get_form`` hook sets on the instance, run and kept; and a form ``clean()`` skipping
``super().clean()`` under a model ``clean()`` setting the value. An exception
``is_valid()`` raises propagates: a form ``clean()``'s own ``OverflowError``, any other
exception and a plain form's.
"""

from __future__ import annotations

import contextlib
import datetime
import decimal
import functools
import io
import itertools
import json
import uuid
from collections.abc import Callable, Generator, Iterator
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, Protocol, TypeAlias
from urllib.parse import urlencode

import django
import pytest
import strawberry
from apps.glossary import models as glossary_models
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products.services import seed_data
from apps.scalars import models as scalars_models
from asgiref.sync import async_to_sync
from django import forms
from django.contrib.postgres.validators import ArrayMaxLengthValidator
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.files.base import File
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DataError, IntegrityError, connection, models, transaction
from django.db.models.signals import pre_save
from django.http import QueryDict
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.datastructures import MultiValueDict
from django.utils.functional import SimpleLazyObject
from PIL import Image
from strawberry import relay
from strawberry.types import ExecutionResult
from strawberry.types.base import get_object_definition
from strawberry.types.enum import StrawberryEnumDefinition
from typing_extensions import override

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
from django_strawberry_framework.optimizer.plans import OptimizationPlan
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils import widgets as widgets_module
from django_strawberry_framework.utils._narrowing import (
    dict_of,
    enum_value,
    list_of,
    mapping_get,
    pk_of,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.errors import (
    FieldError,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.querysets import SyncMisuseError, visible_related_object
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._catalog_data import categories_from_seed, items_from_seed
from tests._generated_inputs import keyword_constructor as _keyword_constructor
from tests._idioms import (
    CONSTRAINT_ENVELOPE,
    NULL_AMOUNT_ERROR,
    NULL_IS_PRIVATE_ERROR,
    PAST_NUMERIC,
    STORED_JSON,
    TEST_ASYNC_RECOURSE,
    AllowAll,
    PairWidget,
    PingQuery,
    async_identity_hook,
    is_object_dict,
    json_at,
    model_tables,
    saved_pk,
)
from tests._info import make_info, unread_info
from tests._postgres_fields import FakeSplitArrayWidget
from tests._postgresql_stand_in import numeric_refusing_postgresql

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence
    from typing import TypeVar

    from django.contrib.postgres.fields import ArrayField
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.models.expressions import Combinable
    from django.forms.utils import _FilesT

    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them.
    _Bool: TypeAlias = models.BooleanField[bool | Combinable, bool]
    _Int: TypeAlias = models.IntegerField[float | int | str | Combinable, int]
    _NullInt: TypeAlias = models.IntegerField[float | int | str | Combinable | None, int | None]
    _Text: TypeAlias = models.TextField[str | Combinable, str]
    _JSON: TypeAlias = models.JSONField[object, object]
    _NullStamp: TypeAlias = models.DateTimeField[
        str | datetime.datetime | datetime.date | Combinable | None,
        datetime.datetime | None,
    ]
    _NullDate: TypeAlias = models.DateField[
        str | datetime.date | Combinable | None,
        datetime.date | None,
    ]
    _Amount: TypeAlias = models.DecimalField[
        str | float | decimal.Decimal | Combinable,
        decimal.Decimal,
    ]
    _Time: TypeAlias = models.TimeField[
        str | datetime.time | datetime.datetime | Combinable,
        datetime.time,
    ]
    _M = TypeVar("_M", bound=models.Model)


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
    form_class: type[forms.BaseForm] | None = None,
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

    form_cls = form_class or _item_model_form()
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
    provided_data, provided_files, error = form_resolvers._decode_form_data(
        CreateItem,
        data,
        info,
        specs=CreateItem._input_field_specs,
    )
    assert error is None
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
    provided_data, provided_files, error = form_resolvers._decode_form_data(
        CreateMedia,
        data,
        info,
        specs=CreateMedia._input_field_specs,
    )
    assert error is None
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
    provided_data, _files, error = form_resolvers._decode_form_data(
        CreateBook,
        data,
        info,
        specs=CreateBook._input_field_specs,
    )
    assert error is None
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
# partial-update omitted fields
# ---------------------------------------------------------------------------


def _update_media_file_schema(
    *,
    disabled: str | None = None,
) -> tuple[strawberry.Schema, type[DjangoType]]:
    """Build an ``updateMedia`` ModelForm mutation over every ``MediaSpecimen`` file column.

    ``disabled`` names the one file field (``optional_attachment`` or ``spare_image``) the
    form declares ``disabled``.
    """

    class MediaForm(forms.ModelForm[scalars_models.MediaSpecimen]):
        if disabled == "optional_attachment":
            optional_attachment = forms.FileField(disabled=True, required=False)
        if disabled == "spare_image":
            spare_image = forms.ImageField(disabled=True, required=False)

        class Meta:
            model = scalars_models.MediaSpecimen
            fields = (
                "label",
                "attachment",
                "image",
                "optional_attachment",
                "spare_image",
            )

    class MediaT(DjangoType, relay.Node):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("id", "label")
            primary = True

    assert registry.get(scalars_models.MediaSpecimen) is MediaT

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = MediaForm
            operation = "update"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    finalize_django_types()
    return _schema(Mutation), MediaT


def _stored_media_specimen() -> scalars_models.MediaSpecimen:
    return scalars_models.MediaSpecimen.objects.create(
        label=_uniq("Spec"),
        attachment="scalar_media/files/stored.txt",
        image="scalar_media/images/stored.png",
        optional_attachment="scalar_media/files/optional.txt",
        spare_image="scalar_media/images/spare.png",
    )


_UPDATE_MEDIA = (
    "mutation($id: ID!, $d: MediaFormPartialInput!){ updateMedia(id:$id, data:$d){ "
    "node{ label } errors{ field codes } } }"
)


@pytest.mark.django_db
def test_update_explicit_null_on_an_optional_file_clears_it() -> None:
    """An explicit ``null`` on an optional file field is Django's clear, never "no change".

    The form flavor binds it through ``files=`` as ``False`` (``_file_clears``), which the
    optional ``FileField`` of the ``blank=True`` column cleans to ``False`` and the model
    field stores as the empty name. The other stored files are untouched.
    """
    schema, media_type = _update_media_file_schema()
    specimen = _stored_media_specimen()
    res = schema.execute_sync(
        _UPDATE_MEDIA,
        variable_values={
            "id": global_id_for(media_type, saved_pk(specimen)),
            "d": {"optionalAttachment": None},
        },
    )
    assert res.errors is None, res.errors
    assert json_at(res.data, "updateMedia", "errors") == []
    specimen.refresh_from_db()
    assert specimen.optional_attachment.name == ""
    assert specimen.attachment.name == "scalar_media/files/stored.txt"
    assert specimen.spare_image.name == "scalar_media/images/spare.png"


class _CountingStorage(FileSystemStorage):
    """A consumer ``FileSystemStorage`` counting its ``size()`` reads and file opens.

    It keeps each file it opens: Django's ``ImageField.to_python`` reads a stored image
    through the instance's ``FieldFile`` and leaves it open, so the test closes them.
    """

    sizes: ClassVar[int] = 0
    opened: ClassVar[list[File[bytes]]] = []

    @override
    def size(self, name: str) -> int:
        type(self).sizes += 1
        return super().size(name)

    @override
    def open(self, name: str, mode: str = "rb") -> File[bytes]:
        opened = super().open(name, mode)
        type(self).opened.append(opened)
        return opened


def _one_pixel_png() -> bytes:
    """Return a valid one-pixel PNG, so Pillow's open and ``verify()`` accept it."""
    buffer = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.parametrize(
    (
        "disabled",
        "input_key",
        "stored_name",
        "content",
        "opens",
    ),
    [
        pytest.param(
            "optional_attachment",
            "optionalAttachment",
            "scalar_media/files/optional.txt",
            b"stored",
            0,
            id="file",
        ),
        pytest.param(
            "spare_image",
            "spareImage",
            "scalar_media/images/spare.png",
            None,
            1,
            id="image",
        ),
    ],
)
@pytest.mark.django_db
def test_update_keeps_a_disabled_file_fields_stored_file(
    tmp_path: Path,
    disabled: str,
    input_key: str,
    stored_name: str,
    content: bytes | None,
    opens: int,
) -> None:
    """A ``disabled`` file field keeps its stored file, cleaned by Django once per update.

    Django cleans the disabled field's initial, the stored ``FieldFile`` itself, and ignores
    the explicit ``null`` the input sends for it. Its ``FileField.to_python`` reads the
    file's ``size()`` (an ``ImageField`` also opens it for Pillow), so the file exists under
    the storage's location; no restore check cleans it a second time, so the update reads
    the storage once.
    """
    stored = tmp_path / stored_name
    stored.parent.mkdir(parents=True)
    _ = stored.write_bytes(_one_pixel_png() if content is None else content)
    backend = f"{_CountingStorage.__module__}.{_CountingStorage.__qualname__}"
    storages = {
        "default": {"BACKEND": backend, "OPTIONS": {"location": str(tmp_path)}},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    schema, media_type = _update_media_file_schema(disabled=disabled)
    specimen = _stored_media_specimen()
    _CountingStorage.sizes = 0
    _CountingStorage.opened = []
    with override_settings(STORAGES=storages):
        try:
            res = schema.execute_sync(
                _UPDATE_MEDIA,
                variable_values={
                    "id": global_id_for(media_type, saved_pk(specimen)),
                    "d": {"label": "Renamed", input_key: None},
                },
            )
        finally:
            for opened in _CountingStorage.opened:
                opened.close()
        counted = (_CountingStorage.sizes, len(_CountingStorage.opened))
    assert res.errors is None, res.errors
    assert json_at(res.data, "updateMedia", "errors") == []
    assert counted == (1, opens)
    specimen.refresh_from_db()
    assert specimen.label == "Renamed"
    assert str(read_attr(specimen, disabled)) == stored_name
    assert specimen.attachment.name == "scalar_media/files/stored.txt"


# ---------------------------------------------------------------------------
# save-time Django ValidationError keying: ModelForm (backing model) vs plain form (form)
# ---------------------------------------------------------------------------

_ITEM_SAVE_REFUSAL_DISPATCH_UID = "tests.forms.item_save_time_refusal"


@contextlib.contextmanager
def _item_save_refused(error_key: str) -> Generator[None, None, None]:
    """Refuse every ``Item`` save inside the block with a Django error keyed ``error_key``."""

    def _refuse(**_kwargs: object) -> None:
        raise ValidationError({error_key: ValidationError("Refused at save.", code="refused")})

    pre_save.connect(
        _refuse,
        sender=product_models.Item,
        weak=False,
        dispatch_uid=_ITEM_SAVE_REFUSAL_DISPATCH_UID,
    )
    try:
        yield
    finally:
        _ = pre_save.disconnect(
            sender=product_models.Item,
            dispatch_uid=_ITEM_SAVE_REFUSAL_DISPATCH_UID,
        )


class ItemSubmitForm(forms.Form):
    """A model-less form whose field names differ from the ``Item`` columns it writes."""

    item_name = forms.CharField()
    category = forms.ModelChoiceField(queryset=product_models.Category.objects.all())


def _save_refusal_schema(flavor: str) -> tuple[strawberry.Schema, str, str, str]:
    """Build the ``flavor`` mutation writing one ``Item``.

    Returns the schema, the create query, the input name of the ``Item`` name and a
    ``Category`` GlobalID.
    """
    if flavor == "modelform":
        (
            schema,
            (
                CategoryT,
                _ItemT,
                _C,
                _U,
            ),
        ) = _build_item_form_schema()
        query = (
            "mutation($d: ItemModelFormInput!){ createItem(data:$d){ "
            "node{ id } errors{ field messages codes path } } }"
        )
        name_input = "name"
    else:
        CategoryT = type(
            "CategoryT",
            (DjangoType, relay.Node),
            {
                "Meta": type(
                    "Meta",
                    (),
                    {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
                ),
            },
        )

        class SubmitItem(DjangoFormMutation):
            class Meta:
                form_class = ItemSubmitForm
                permission_classes = [AllowAll]

            @override
            def perform_mutate(
                self,
                form: forms.BaseForm,
                info: strawberry.Info[object, object],
            ) -> None:
                _ = product_models.Item.objects.create(
                    name=form.cleaned_data["item_name"],
                    category=form.cleaned_data["category"],
                )

        @strawberry.type
        class Mutation:
            create_item = DjangoMutationField(SubmitItem)

        finalize_django_types()
        schema = _schema(Mutation)
        query = (
            "mutation($d: ItemSubmitFormInput!){ createItem(data:$d){ "
            "ok errors{ field messages codes path } } }"
        )
        name_input = "itemName"
    (category,) = categories_from_seed((_uniq("Cat"), False))
    return schema, query, name_input, global_id_for(CategoryT, saved_pk(category))


#: The payload slot a refused write answers, per flavor: no ``node``, or ``ok: false``.
_FAILED_WRITE_SLOT: dict[str, dict[str, object]] = {
    "modelform": {"node": None},
    "plain": {"ok": False},
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "flavor",
        "error_key",
        "field",
        "path",
    ),
    [
        pytest.param("modelform", "name", "name", ["name"], id="modelform-model-field"),
        pytest.param(
            "modelform",
            "is_private",
            "isPrivate",
            ["isPrivate"],
            id="modelform-multi-word",
        ),
        pytest.param(
            "modelform",
            "category",
            "categoryId",
            ["categoryId"],
            id="modelform-relation",
        ),
        pytest.param(
            "modelform",
            "category_id",
            "categoryId",
            ["categoryId"],
            id="modelform-relation-attname",
        ),
        pytest.param("modelform", "code", "code", ["code"], id="modelform-no-such-model-field"),
        pytest.param(
            "modelform",
            "shelves.1.code",
            "shelves.1.code",
            ["shelves", "1", "code"],
            id="modelform-dotted-name-verbatim",
        ),
        pytest.param("plain", "item_name", "itemName", ["itemName"], id="plain-form-field"),
        pytest.param("plain", "category", "categoryId", ["categoryId"], id="plain-form-relation"),
        pytest.param("plain", "name", "name", ["name"], id="plain-model-field-is-no-form-field"),
        pytest.param(
            "plain",
            "category_id",
            "category_id",
            ["category_id"],
            id="plain-attname-is-no-form-field",
        ),
        pytest.param(
            "plain",
            "shelves.1.code",
            "shelves.1.code",
            ["shelves", "1", "code"],
            id="plain-dotted-name-verbatim",
        ),
    ],
)
def test_save_time_django_validation_error_keys_against_the_flavor_field_set(
    flavor: str,
    error_key: str,
    field: str,
    path: list[str],
) -> None:
    """A save-time Django error keys each name against the flavor's one field set.

    A ``pre_save`` receiver refuses the ``Item`` write with one name. The ``ModelForm``
    reads it as a field of the backing ``Item`` (``save_time_error_key_map``): the
    relation keys to ``categoryId`` under its name and its ``attname``, and a name
    ``Item`` lacks keeps it. The model-less ``DjangoFormMutation`` has no model and
    reads it as a field of its form: ``item_name`` lands on ``itemName``, while the
    ``Item`` columns ``name`` and ``category_id``, which name no form field, keep their
    names. On both, a dotted name is kept verbatim (its ``path`` split at the dots),
    never re-keyed. Nothing is written.
    """
    seed_data(0)
    schema, query, name_input, category_gid = _save_refusal_schema(flavor)
    with _item_save_refused(error_key):
        res = schema.execute_sync(
            query,
            variable_values={"d": {name_input: "Refused", "categoryId": category_gid}},
        )
    assert res.errors is None, res.errors
    assert res.data == {
        "createItem": {
            **_FAILED_WRITE_SLOT[flavor],
            "errors": [
                {
                    "field": field,
                    "messages": ["Refused at save."],
                    "codes": ["refused"],
                    "path": path,
                },
            ],
        },
    }
    assert not product_models.Item.objects.filter(name="Refused").exists()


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


def _table_reads(captured: CaptureQueriesContext, table: str) -> int:
    """Count the ``SELECT`` statements ``captured`` ran against ``table``."""
    return sum(
        1
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("SELECT") and f'FROM "{table}"' in query["sql"]
    )


def _update_through_schema(
    mutation_cls: type[DjangoModelFormMutation],
    located: models.Model,
    data: dict[str, object],
    *,
    fields: tuple[str, ...] = ("id",),
) -> object:
    """Run ``mutation_cls``'s update of ``located`` with the input ``data``; its ``errors``.

    The model's primary type publishes ``fields``.
    """
    type(
        f"{type(located).__name__}UpdatedT",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": type(located), "fields": fields, "primary": True})},
    )

    @strawberry.type
    class Mutation:
        update_row = DjangoMutationField(mutation_cls)

    finalize_django_types()
    schema = _schema(Mutation)
    input_name = require_instance(mutation_cls._input_class, type).__name__
    res = schema.execute_sync(
        f"mutation($id: ID!, $d: {input_name}!){{ updateRow(id:$id, data:$d){{ "
        "result{ __typename } errors{ field messages codes } } }",
        variable_values={"id": str(saved_pk(located)), "d": data},
    )
    assert res.errors is None, res.errors
    return json_at(res.data, "updateRow", "errors")


@pytest.mark.django_db
def test_partial_update_with_an_omitted_extra_model_choice_field() -> None:
    """An omitted column-less ``ModelChoiceField`` cleans its empty initial; the FK keeps its row."""
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("cat"),
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name=_uniq("item"),
        category=cat,
    )
    item.refresh_from_db()

    class CustomItemForm(forms.ModelForm[product_models.Item]):
        extra_choice = forms.ModelChoiceField(
            queryset=product_models.Category.objects.all(),
            to_field_name="name",
            required=False,
        )

        class Meta:
            model = product_models.Item
            fields = ("name", "category", "extra_choice")

    class CustomItemMutation(DjangoModelFormMutation):
        class Meta:
            form_class = CustomItemForm
            operation = "update"
            permission_classes = []

    assert _update_through_schema(CustomItemMutation, item, {"name": "updated"}) == []
    item.refresh_from_db()
    assert (item.name, item.category_id) == ("updated", cat.pk)


@functools.cache
def _pg_tagged_note_model() -> type[models.Model]:
    """Declare the Postgres-tier owner of a real choiceless and a choice ``ArrayField``."""
    from django.contrib.postgres.fields import ArrayField  # noqa: PLC0415 - needs the Postgres driver

    return type(
        "PgTaggedNote",
        (models.Model,),
        {
            "__module__": __name__,
            "title": models.TextField(),
            "tags": ArrayField(models.TextField()),
            "labels": ArrayField(models.TextField(choices=[("x", "X"), ("y", "Y")])),
            "Meta": type("Meta", (), {"managed": False, "app_label": "test_forms_pg_arrays"}),
        },
    )


def _pg_one_value_form() -> type[forms.ModelForm[models.Model]]:
    """A ``ModelForm`` reading one ``tags`` and one ``labels`` value, each wrapped into a list."""
    note_model = _pg_tagged_note_model()

    class OneValueForm(forms.ModelForm[models.Model]):
        tags = forms.ChoiceField(choices=[("x", "X"), ("y", "Y")])
        labels = forms.ChoiceField(choices=[("x", "X"), ("y", "Y")])

        class Meta:
            model = note_model
            fields = ("title", "tags", "labels")

        def clean_tags(self) -> list[object]:
            return [self.cleaned_data["tags"]]

        def clean_labels(self) -> list[object]:
            return [self.cleaned_data["labels"]]

    return OneValueForm


def _pg_one_value_schema(*, presents_initial: bool) -> strawberry.Schema:
    """Build ``createNote`` / ``updateNote`` over ``_pg_one_value_form``, rows by raw pk.

    With ``presents_initial`` the update hands the form an ``initial`` of each column's
    first stored element (``get_form_kwargs``), the one value the field presents.
    """
    note_form = _pg_one_value_form()
    note_model = _pg_tagged_note_model()

    class NoteT(DjangoType):
        class Meta:
            model = note_model
            fields = ("id", "title")
            primary = True

    assert registry.get(note_model) is NoteT

    class CreateNote(DjangoModelFormMutation):
        class Meta:
            form_class = note_form
            operation = "create"
            permission_classes = [AllowAll]

    class UpdateNote(DjangoModelFormMutation):
        class Meta:
            form_class = note_form
            operation = "update"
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
            if presents_initial and instance is not None:
                kwargs["initial"] = {
                    name: list_of(read_attr(instance, name))[0] for name in ("tags", "labels")
                }
            return kwargs

    @strawberry.type
    class Mutation:
        create_note = DjangoMutationField(CreateNote)
        update_note = DjangoMutationField(UpdateNote)

    finalize_django_types()
    return _schema(Mutation)


@contextlib.contextmanager
def _pg_tagged_note_table() -> Generator[type[models.Model], None, None]:
    """Give the unmanaged ``PgTaggedNote`` a real table for the test, then drop it."""
    model = _pg_tagged_note_model()
    with model_tables(model):
        yield model


_CREATE_NOTE = (
    "mutation($d: OneValueFormInput!){ createNote(data:$d){ "
    "result{ title } errors{ field messages } } }"
)
_UPDATE_NOTE = (
    "mutation($id: ID!, $d: OneValueFormPartialInput!){ updateNote(id:$id, data:$d){ "
    "result{ title } errors{ field messages } } }"
)


@pytest.mark.pg
@pytest.mark.django_db
def test_single_value_fields_over_array_columns_create_the_wrapped_list() -> None:
    """A create sends one value per field, which ``clean_<field>`` wraps into the stored list."""
    schema = _pg_one_value_schema(presents_initial=True)
    with _pg_tagged_note_table() as model:
        res = schema.execute_sync(
            _CREATE_NOTE,
            variable_values={"d": {"title": "New", "tags": "x", "labels": "y"}},
        )
        assert res.errors is None, res.errors
        assert json_at(res.data, "createNote") == {"result": {"title": "New"}, "errors": []}
        assert list(model._base_manager.values_list("tags", "labels")) == [(["x"], ["y"])]


@pytest.mark.pg
@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "presents_initial",
        "data",
        "stored",
        "errors",
    ),
    [
        pytest.param(
            True,
            {"tags": "y", "labels": "x"},
            (["y"], ["x"]),
            [],
            id="named",
        ),
        pytest.param(
            True,
            {"title": "Renamed"},
            (["x"], ["y"]),
            [],
            id="omitted",
        ),
        pytest.param(
            False,
            {"title": "Renamed"},
            (["x"], ["y"]),
            [
                {
                    "field": "tags",
                    "messages": [
                        "Select a valid choice. ['x'] is not one of the available choices.",
                    ],
                },
                {
                    "field": "labels",
                    "messages": [
                        "Select a valid choice. ['y'] is not one of the available choices.",
                    ],
                },
            ],
            id="omitted-without-initial",
        ),
    ],
)
def test_single_value_fields_over_array_columns_update(
    data: dict[str, object],
    stored: tuple[list[str], list[str]],
    errors: list[dict[str, object]],
    *,
    presents_initial: bool,
) -> None:
    """An update writes a named value wrapped, and an omitted one from the form's initial.

    An omitted field cleans the one value ``get_form_kwargs`` supplies as its initial,
    so the stored list is kept. Without a supplied initial, it cleans the stored list,
    which the choice field refuses. The mutation reports a field error and writes nothing.
    """
    schema = _pg_one_value_schema(presents_initial=presents_initial)
    with _pg_tagged_note_table() as model:
        note = model._base_manager.create(title="Old", tags=["x"], labels=["y"])
        res = schema.execute_sync(
            _UPDATE_NOTE,
            variable_values={"id": str(saved_pk(note)), "d": data},
        )
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateNote", "errors") == errors
        assert list(model._base_manager.values_list("tags", "labels")) == [stored]


@pytest.mark.django_db
def test_partial_update_with_an_omitted_field_named_after_a_reverse_relation() -> None:
    """An omitted field named after a reverse relation cleans its empty initial; the FK keeps its row."""
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("cat"),
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name=_uniq("item"),
        category=cat,
    )
    item.refresh_from_db()

    class CustomItemForm(forms.ModelForm[product_models.Item]):
        entries = forms.ModelChoiceField(
            queryset=product_models.Entry.objects.all(),
            required=False,
        )

        class Meta:
            model = product_models.Item
            fields = ("name", "category", "entries")

    class CustomItemMutation(DjangoModelFormMutation):
        class Meta:
            form_class = CustomItemForm
            operation = "update"
            permission_classes = []

    assert _update_through_schema(CustomItemMutation, item, {"name": "updated"}) == []
    item.refresh_from_db()
    assert (item.name, item.category_id) == ("updated", cat.pk)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("to_field_name", "reads"),
    [(None, 2), ("pk", 2)],
    ids=["pk_keyed_by_default", "pk_keyed_by_name_pk"],
)
def test_partial_update_cleans_an_omitted_fk_by_its_stored_key(
    to_field_name: str | None,
    reads: int,
) -> None:
    """An omitted FK whose field resolves its choice by the pk cleans the stored pk.

    ``Book.shelf`` stores the shelf pk. A declared ``ModelChoiceField`` resolving its
    choice by the pk (no ``to_field_name``, or ``"pk"``) cleans the stored value, its
    ``model_to_dict`` initial, so the shelf is kept, in two shelf reads either way. A field
    keyed by another column of the target than the stored one gets the related row's key
    as its initial, pinned by
    ``test_partial_update_reports_an_omitted_fks_unresolvable_stored_key``; a field keyed
    by the target's own name (every generated field) is pinned live by
    ``examples/fakeshop/test_query/test_products_api.py::test_update_item_via_form_non_colliding_partial_update``.
    """
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    shelf = library_models.Shelf.objects.create(code=_uniq("Sh"), branch=branch)
    book = library_models.Book.objects.create(title="Orig", shelf=shelf)

    class BookForm(forms.ModelForm[library_models.Book]):
        shelf = forms.ModelChoiceField(
            queryset=library_models.Shelf.objects.all(),
            to_field_name=to_field_name,
        )

        class Meta:
            model = library_models.Book
            fields = ("title", "shelf")

    class UpdateBook(DjangoModelFormMutation):
        class Meta:
            form_class = BookForm
            operation = "update"
            permission_classes = []

    with CaptureQueriesContext(connection) as captured:
        assert _update_through_schema(UpdateBook, book, {"title": "New"}) == []
    assert _table_reads(captured, "library_shelf") == reads
    book.refresh_from_db()
    assert (book.title, book.shelf_id) == ("New", saved_pk(shelf))


def _genre_by_id_profile_update() -> tuple[
    type[forms.ModelForm[library_models.PatronProfile]],
    type[DjangoModelFormMutation],
]:
    """An update over ``PatronProfile.favorite_genre`` (stored by name) declared by genre id."""

    class ProfileForm(forms.ModelForm[library_models.PatronProfile]):
        favorite_genre = forms.ModelChoiceField(
            queryset=library_models.Genre.objects.all(),
            required=False,
        )

        class Meta:
            model = library_models.PatronProfile
            fields = ("address_2", "favorite_genre")

    class UpdateProfile(DjangoModelFormMutation):
        class Meta:
            form_class = ProfileForm
            operation = "update"
            permission_classes = []

    return ProfileForm, UpdateProfile


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored", "reads"),
    [pytest.param("null", 0, id="null"), pytest.param("genre", 3, id="genre")],
)
def test_partial_update_keeps_an_omitted_fks_resolvable_stored_key(
    stored: str,
    reads: int,
) -> None:
    """An omitted FK whose stored key names a row, or is ``NULL``, keeps the relation.

    ``PatronProfile.favorite_genre`` stores the genre name; the declared field resolves a
    genre by id, so the omitted field's initial is the related row's id
    (``_disable_omitted``). A NULL column cleans to the form's empty value and a stored
    genre by its id, so the relation is kept as stored while the sent column is written.
    The update reads no genre over ``NULL`` and three over a stored genre. A stored name no
    genre carries is reported
    (``test_partial_update_reports_an_omitted_fks_unresolvable_stored_key``).
    """
    other = library_models.Genre.objects.create(name=_uniq("Other"))
    genre = library_models.Genre.objects.create(name=str(saved_pk(other)))
    patron = library_models.Patron.objects.create(name=_uniq("Patron"))
    library_models.PatronProfile.objects.create(
        patron=patron,
        favorite_genre=None if stored == "null" else genre,
    )
    _form, update_profile = _genre_by_id_profile_update()
    located = library_models.PatronProfile.objects.get(pk=saved_pk(patron))
    kept = read_attr(located, "favorite_genre_id")
    with CaptureQueriesContext(connection) as captured:
        errors = _update_through_schema(
            update_profile,
            located,
            {"address2": "Suite 9"},
            fields=("address_2",),
        )
    profile = library_models.PatronProfile.objects.get(pk=saved_pk(patron))
    assert errors == []
    assert (profile.address_2, read_attr(profile, "favorite_genre_id")) == ("Suite 9", kept)
    assert _table_reads(captured, "library_genre") == reads


@pytest.mark.django_db
def test_partial_update_reports_an_omitted_fks_unresolvable_stored_key() -> None:
    """An omitted FK whose stored key names no row is reported, never cleaned by that key.

    ``PatronProfile.favorite_genre`` stores the genre name; the declared field resolves a
    genre by id, so the omitted field's initial is the related row's id
    (``_disable_omitted``). A stored name no genre carries has no id: the field is reported
    with the form field's own ``invalid_choice`` error, so neither the stored name, read as
    an id (here the id of another genre), nor the empty value, which would clear the
    relation, is ever cleaned, and nothing is written: the column keeps the dangling name.
    The update reads one genre.
    """
    other = library_models.Genre.objects.create(name=_uniq("Other"))
    genre = library_models.Genre.objects.create(name=str(saved_pk(other)))
    patron = library_models.Patron.objects.create(name=_uniq("Patron"))
    library_models.PatronProfile.objects.create(patron=patron, favorite_genre=genre)
    profile_form, update_profile = _genre_by_id_profile_update()
    with connection.constraint_checks_disabled():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM library_genre WHERE id = %s", [saved_pk(genre)])
        try:
            located = library_models.PatronProfile.objects.get(pk=saved_pk(patron))
            before = (located.address_2, read_attr(located, "favorite_genre_id"))
            with CaptureQueriesContext(connection) as captured:
                errors = _update_through_schema(
                    update_profile,
                    located,
                    {"address2": "Suite 9"},
                    fields=("address_2",),
                )
            profile = library_models.PatronProfile.objects.get(pk=saved_pk(patron))
            written = (profile.address_2, read_attr(profile, "favorite_genre_id"))
        finally:
            library_models.PatronProfile.objects.filter(pk=saved_pk(patron)).update(
                favorite_genre=None,
            )
    message = profile_form.base_fields["favorite_genre"].error_messages["invalid_choice"]
    assert errors == [
        {"field": "favoriteGenreId", "messages": [str(message)], "codes": ["invalid_choice"]},
    ]
    assert written == before
    assert _table_reads(captured, "library_genre") == 1


def _scalar_over_relation_case(case: str) -> tuple[type[DjangoModelFormMutation], models.Model]:
    """Build an update whose form reads a relation column through a field that is no model-choice field.

    Each form's ``clean_<field>`` records the value it is handed (``_handed``) and resolves the
    row itself, as a form posted from HTML does.
    """
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    shelf = library_models.Shelf.objects.create(code=_uniq("Sh"), branch=branch)
    located: models.Model
    case_form: type[forms.BaseForm]
    if case == "integer-over-fk":

        class ShelfIdForm(forms.ModelForm[library_models.Book]):
            shelf = forms.IntegerField()

            class Meta:
                model = library_models.Book
                fields = ("title", "shelf")

            def clean_shelf(self) -> library_models.Shelf:
                _HANDED_KEYS.append(_handed(self, "shelf"))
                return library_models.Shelf.objects.get(pk=self.cleaned_data["shelf"])

        case_form = ShelfIdForm
        located = library_models.Book.objects.create(title="Orig", shelf=shelf)
    elif case == "text-over-to-field-fk":

        class GenreNameForm(forms.ModelForm[library_models.PatronProfile]):
            favorite_genre = forms.CharField()

            class Meta:
                model = library_models.PatronProfile
                fields = ("address_2", "favorite_genre")

            def clean_favorite_genre(self) -> library_models.Genre:
                _HANDED_KEYS.append(_handed(self, "favorite_genre"))
                return library_models.Genre.objects.get(name=self.cleaned_data["favorite_genre"])

        case_form = GenreNameForm
        patron = library_models.Patron.objects.create(name=_uniq("Patron"))
        located = library_models.PatronProfile.objects.create(patron=patron)
    else:

        class GenreChoicesForm(forms.ModelForm[library_models.Book]):
            genres = forms.MultipleChoiceField(
                choices=lambda: [(g.pk, g.name) for g in library_models.Genre.objects.all()],
            )

            class Meta:
                model = library_models.Book
                fields = ("title", "genres")

            def clean_genres(self) -> models.QuerySet[library_models.Genre]:
                _HANDED_KEYS.append(_handed(self, "genres"))
                return library_models.Genre.objects.filter(pk__in=self.cleaned_data["genres"])

        case_form = GenreChoicesForm
        located = library_models.Book.objects.create(title="Orig", shelf=shelf)

    for model in (library_models.Shelf, library_models.Genre):
        type(
            f"{model.__name__}KeyedT",
            (DjangoType,),
            {"Meta": type("Meta", (), {"model": model, "fields": ("id",), "primary": True})},
        )

    class UpdateRow(DjangoModelFormMutation):
        class Meta:
            form_class = case_form
            operation = "update"
            permission_classes = []

    return UpdateRow, located


_HANDED_KEYS: list[tuple[object, object]] = []


def _handed(form: forms.BaseForm, name: str) -> tuple[object, object]:
    """Return the value bound for ``name`` (``None`` when omitted) and the value it cleaned to."""
    data: Mapping[str, object] = form.data
    return mapping_get(data, form.add_prefix(name)), form.cleaned_data[name]


def _stored_shelf_key(row: models.Model) -> object:
    """``Book.shelf``'s stored key on ``row``."""
    return read_attr(row, "shelf_id")


def _stored_genre_name(row: models.Model) -> object:
    """``PatronProfile.favorite_genre``'s stored key (the genre name) on ``row``."""
    return read_attr(row, "favorite_genre_id")


def _stored_genre_keys(row: models.Model) -> object:
    """The pks of ``Book.genres`` on ``row``, ascending."""
    book = require_instance(row, library_models.Book)
    return sorted(book.genres.values_list("pk", flat=True))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("case", "published", "stored_key"),
    [
        pytest.param("integer-over-fk", ("id",), _stored_shelf_key, id="integer-over-fk"),
        pytest.param(
            "text-over-to-field-fk",
            ("address_2",),
            _stored_genre_name,
            id="text-over-to-field-fk",
        ),
        pytest.param(
            "multiple-choice-over-m2m",
            ("id",),
            _stored_genre_keys,
            id="multiple-choice-over-m2m",
        ),
    ],
)
def test_a_scalar_field_over_a_relation_column_is_handed_the_sent_rows_key(
    case: str,
    published: tuple[str, ...],
    stored_key: Callable[[models.Model], object],
) -> None:
    """A sent relation id reaches a field that is no model-choice field as its row's key.

    The field resolves the key itself (``forms/inputs.py::require_column_kind_agreement``
    admits it), so the decode hands it what an HTML form posts for the row: the key the
    relation stores, the pk for ``Book.shelf`` and ``Book.genres``, the genre name for the
    ``to_field="name"`` ``PatronProfile.favorite_genre``, never the row object. The row then
    stores the key it was handed.
    """
    _HANDED_KEYS.clear()
    target = library_models.Shelf.objects.create(
        code=_uniq("Sh"),
        branch=library_models.Branch.objects.create(name=_uniq("Br")),
    )
    genres = [library_models.Genre.objects.create(name=_uniq("Genre")) for _ in range(2)]
    mutation, located = _scalar_over_relation_case(case)
    cases: dict[str, tuple[dict[str, object], object]] = {
        "integer-over-fk": ({"shelfId": saved_pk(target)}, saved_pk(target)),
        "text-over-to-field-fk": ({"favoriteGenreId": saved_pk(genres[0])}, genres[0].name),
        "multiple-choice-over-m2m": (
            {"genres": [saved_pk(genre) for genre in genres]},
            [saved_pk(genre) for genre in genres],
        ),
    }
    data, handed = cases[case]
    assert _update_through_schema(mutation, located, data, fields=published) == []
    assert [bound for bound, _cleaned in _HANDED_KEYS] == [handed]
    located.refresh_from_db()
    assert stored_key(located) == handed


@pytest.mark.django_db
def test_an_omitted_multiple_choice_field_over_an_m2m_cleans_the_stored_rows_keys() -> None:
    """An update omitting a ``MultipleChoiceField`` over ``Book.genres`` keeps the stored genres.

    ``model_to_dict`` reads the M2M as its related rows; the field reads keys, so the omitted
    field's initial is each stored row's key, as a sent value decodes to, and it cleans.
    """
    _HANDED_KEYS.clear()
    mutation, located = _scalar_over_relation_case("multiple-choice-over-m2m")
    genre = library_models.Genre.objects.create(name=_uniq("Genre"))
    book = require_instance(located, library_models.Book)
    book.genres.set([genre])
    assert _update_through_schema(mutation, located, {"title": "New"}) == []
    assert [(None, [str(saved_pk(genre))])] == _HANDED_KEYS
    book.refresh_from_db()
    assert book.title == "New"
    assert list(book.genres.values_list("pk", flat=True)) == [saved_pk(genre)]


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
    *,
    type_fields: tuple[str, ...] | None = None,
) -> tuple[strawberry.Schema, str, str]:
    """A non-Relay primary + create / update ModelForm mutations over ``model_class``.

    The primary type selects ``type_fields`` (default ``fields``) beside ``id``, so a form
    may carry a relation whose target has no registered type. Returns the schema and the
    create / update input type names.
    """
    form_class = type(
        f"{model_class.__name__}Form",
        (forms.ModelForm,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": fields})},
    )
    type(
        f"{model_class.__name__}T",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": model_class, "fields": ("id", *(type_fields or fields))},
            ),
        },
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
    update = type(
        "UpdateRow",
        (DjangoModelFormMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {"form_class": form_class, "operation": "update", "permission_classes": []},
            ),
        },
    )

    @strawberry.type
    class Mutation:
        create_row = DjangoMutationField(create)
        update_row = DjangoMutationField(update)

    finalize_django_types()
    assert create._input_class is not None
    assert update._input_class is not None
    return _schema(Mutation), create._input_class.__name__, update._input_class.__name__


def _blank_choice_model(name: str, column: models.Field[object, object]) -> type[models.Model]:
    """A synthetic model: a ``blank=True, null=False`` choice column ``pick`` + a blank text ``note``.

    ``note`` holds ``""`` whenever it is omitted; a text column stores an empty string,
    so it is never the column the save failure is reported under.
    """
    return type(
        name,
        (models.Model,),
        {
            "__module__": __name__,
            "pick": column,
            "note": models.TextField(blank=True),
            "Meta": type("Meta", (), {"app_label": "products", "managed": False}),
        },
    )


_NULL_PICK_ERROR = {"field": "pick", "messages": ["This field cannot be null."], "codes": ["null"]}

# One unattached column per case below: ``_blank_choice_model`` binds each to its own model class.
_INTEGER_PICK_ON_CREATE: models.Field[object, object] = models.IntegerField(
    choices=[(1, "One"), (2, "Two")],
    blank=True,
)
_DECIMAL_PICK: models.Field[object, object] = models.DecimalField(
    max_digits=4,
    decimal_places=2,
    choices=[(decimal.Decimal("1.50"), "Low"), (decimal.Decimal("2.50"), "High")],
    blank=True,
)
_DATE_PICK: models.Field[object, object] = models.DateField(
    choices=[(datetime.date(2026, 1, 1), "New year")],
    blank=True,
)
_INTEGER_PICK_ON_UPDATE: models.Field[object, object] = models.IntegerField(
    choices=[(1, "One"), (2, "Two")],
    blank=True,
)


@pytest.mark.parametrize(
    (
        "column",
        "operation",
        "pick_input",
        "stored",
    ),
    [
        pytest.param(
            _INTEGER_PICK_ON_CREATE,
            "create",
            {},
            None,
            id="integer-create-omitted-no-default",
        ),
        pytest.param(
            _DECIMAL_PICK,
            "create",
            {"pick": None},
            None,
            id="decimal-create-null",
        ),
        pytest.param(
            _DATE_PICK,
            "create",
            {"pick": None},
            None,
            id="date-create-null",
        ),
        pytest.param(
            _INTEGER_PICK_ON_UPDATE,
            "update",
            {"pick": None},
            2,
            id="integer-update-null",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_modelform_blank_choice_save_failure_is_field_keyed_null_error(
    column: models.Field[object, object],
    operation: str,
    pick_input: dict[str, object],
    stored: object,
) -> None:
    """A ``blank=True, null=False`` non-text choice column cleaned to ``""`` is the ``null`` error.

    Django's form field keeps ``empty_value=""`` on the column, ``Model.clean_fields``
    skips the blank value, and ``form.save()`` refuses it: an integer column's
    ``get_prep_value`` raises ``ValueError``, a decimal / date column's ``to_python``
    raises ``ValidationError``. Each reaches the envelope keyed by the column with
    Django's ``null`` message and code, and the write does not happen (no row on
    create, the stored value unchanged on update). The omitted ``note`` holds ``""``
    too, on a text column that stores it, so it is never reported.
    """
    model_class = _blank_choice_model("BlankPickRow", column)
    with model_tables(model_class):
        schema, create_input, update_input = _blank_choice_schema(model_class, ("pick", "note"))
        if operation == "create":
            res = schema.execute_sync(
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"d": pick_input},
            )
            payload = res.data and res.data["createRow"]
        else:
            row = model_class.objects.create(pick=stored)
            res = schema.execute_sync(
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"id": str(saved_pk(row)), "d": pick_input},
            )
            payload = res.data and res.data["updateRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [_NULL_PICK_ERROR]}
        assert list(model_class.objects.values_list("pick", flat=True)) == (
            [] if stored is None else [stored]
        )


@pytest.mark.django_db(transaction=True)
def test_modelform_blank_choice_filled_in_by_model_save_writes() -> None:
    """A model ``save()`` that fills the blank column in writes; nothing guards it beforehand.

    Django keeps ``blank=True, null=False`` so ``save()`` can supply the value
    (django-trac 13776), so the mapping runs only after a failed save: an omitted
    ``pick`` reaches ``save()`` as ``""``, the override stores ``2`` and the row is
    written.
    """

    class FilledPickRow(models.Model):
        pick: _Int = models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            # Django keeps an assigned value unconverted in the instance dict the column's
            # descriptor reads, so the form's cleaned "" is still "" there.
            if vars(self)["pick"] == "":
                self.pick = 2
            call_forwarded(super().save, args, kwargs)

    with model_tables(FilledPickRow):
        schema, create_input, _ = _blank_choice_schema(FilledPickRow, ("pick",))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {}},
        )
        assert res.errors is None, res.errors
        assert res.data is not None
        assert res.data["createRow"]["errors"] == []
        assert list(FilledPickRow.objects.values_list("pick", flat=True)) == [2]


#: The one exception instance the consumer ``save()`` raises, so the test can prove the
#: pipeline re-raised it rather than a replacement carrying the same message.
_CONSUMER_SAVE_ERROR = ValueError("consumer save refused the row")


@pytest.mark.django_db(transaction=True)
def test_modelform_unrelated_save_value_error_propagates() -> None:
    """A consumer ``save()`` ``ValueError`` with no unstorable blank column is not mapped.

    The exception class is the trigger, never the diagnosis: ``pick`` holds a member
    and ``note`` holds ``""`` on a text column (which stores an empty string), so no
    column explains the failure and the consumer's error propagates unchanged: the
    very instance ``save()`` raised reaches the response as the error's original.
    """

    class FailingPickRow(models.Model):
        pick: _Int = models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True)
        note: _Text = models.TextField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            raise _CONSUMER_SAVE_ERROR

    with model_tables(FailingPickRow):
        schema, create_input, _ = _blank_choice_schema(FailingPickRow, ("pick", "note"))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {"pick": "MEMBER_1"}},
        )
        assert res.errors is not None
        assert [error.message for error in res.errors] == ["consumer save refused the row"]
        assert res.errors[0].original_error is _CONSUMER_SAVE_ERROR
        assert not FailingPickRow.objects.exists()


def _optional_pick_form(model_class: type[models.Model], kind: str) -> type[forms.BaseForm]:
    """A ``ModelForm`` declaring an optional ``pick`` field of ``kind`` beside ``note``.

    Django's ``_get_validation_exclusions`` leaves a column out of ``full_clean`` when its
    form field is optional and the cleaned value is empty, whatever the column's
    ``blank``, so the field's ``empty_value`` ``""`` reaches the instance unchecked.
    """
    form_fields: dict[str, Callable[[], forms.Field]] = {
        "typed-choice": lambda: forms.TypedChoiceField(
            choices=[(1, "One"), (2, "Two")],
            coerce=int,
            required=False,
        ),
        "char": lambda: forms.CharField(required=False),
    }
    return type(
        "OptionalPickForm",
        (forms.ModelForm,),
        {
            "pick": form_fields[kind](),
            "Meta": type("Meta", (), {"model": model_class, "fields": ("pick", "note")}),
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("kind", "operation", "pick_input"),
    [
        pytest.param("typed-choice", "create", {}, id="typed-choice-create-omitted"),
        pytest.param("typed-choice", "create", {"pick": None}, id="typed-choice-create-null"),
        pytest.param("typed-choice", "update", {"pick": None}, id="typed-choice-update-null"),
        pytest.param("char", "create", {}, id="char-create-omitted"),
        pytest.param("char", "create", {"pick": None}, id="char-create-null"),
        pytest.param("char", "update", {"pick": None}, id="char-update-null"),
    ],
)
def test_modelform_optional_field_over_required_column_cleaned_to_empty_string_is_null_error(
    kind: str,
    operation: str,
    pick_input: dict[str, object],
    mode: str,
) -> None:
    """An optional form field cleaning ``""`` onto a ``blank=False`` integer column is ``null``.

    The consumer form declares ``pick`` optional over a column Django would make required:
    the field cleans an omitted value or an explicit ``null`` to its ``empty_value``
    ``""``, ``_get_validation_exclusions`` keeps the column out of
    ``Model.clean_fields`` and the integer column's ``get_prep_value`` refuses the save
    with a ``ValueError``. The envelope is keyed by the column with Django's ``null``
    message and code, the shape a ``blank=True`` column answers, on a create and an
    update, sync and async; nothing is written. The omitted ``note`` holds ``""`` on a
    text column that stores it, so it is never reported.
    """
    model_class = _blank_choice_model(
        "RequiredPickRow",
        models.IntegerField(),
    )
    with model_tables(model_class):
        schema, create_input, update_input = _form_class_schema(
            _optional_pick_form(model_class, kind),
            model_class,
            type_fields=("id", "note"),
        )
        stored: list[object] = []
        if operation == "update":
            row = model_class.objects.create(pick=2)
            stored = [2]
            query = (
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ id } errors{ field messages codes } } }"
            )
            res = _execute_in_mode(
                schema,
                query,
                {"id": str(saved_pk(row)), "d": pick_input},
                mode=mode,
            )
            payload = res.data and res.data["updateRow"]
        else:
            query = (
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ id } errors{ field messages codes } } }"
            )
            res = _execute_in_mode(schema, query, {"d": pick_input}, mode=mode)
            payload = res.data and res.data["createRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [_NULL_PICK_ERROR]}
        assert list(model_class.objects.values_list("pick", flat=True)) == stored


class _TypeErrorPrepIntegerField(models.IntegerField[object, object]):
    """An integer column whose ``get_db_prep_save`` refuses ``""`` with a ``TypeError``."""

    @override
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> object:
        if value == "":
            raise TypeError("no integer in an empty string")
        return object_result(super().get_db_prep_save, value, connection)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("pick_refusal", ["value-error", "type-error"])
def test_modelform_another_columns_same_type_refusal_never_names_an_empty_column(
    pick_refusal: str,
    mode: str,
) -> None:
    """Another column's ``ValueError`` before ``pick``'s own ``""`` refusal names no column.

    The model's ``save()`` sets ``count``, prepared before ``pick``, to text its integer
    column refuses with a ``ValueError``, while the consumer form's optional ``pick``
    cleaned to ``""``, which its column would refuse with a ``ValueError`` of other
    arguments, or a ``TypeError``. The save raised ``count``'s, so ``pick`` is not named:
    that ``ValueError`` propagates as raised, never ``pick``'s own verdict, and nothing is
    written.
    """

    class CountedPickRow(models.Model):
        count: _Int = models.IntegerField(default=0)
        pick: models.IntegerField[object, object] = (
            _TypeErrorPrepIntegerField() if pick_refusal == "type-error" else models.IntegerField()
        )
        note: _Text = models.TextField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            vars(self)["count"] = "not-a-count"
            call_forwarded(super().save, args, kwargs)

    model_class = CountedPickRow
    with model_tables(model_class):
        schema, create_input, _ = _form_class_schema(
            _optional_pick_form(model_class, "typed-choice"),
            model_class,
            type_fields=("id", "note"),
        )
        query = (
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }"
        )
        res = _execute_in_mode(schema, query, {"d": {"pick": None}}, mode=mode)
        assert res.errors is not None
        assert [type(error.original_error) for error in res.errors] == [ValueError]
        assert [error.message for error in res.errors] == [
            "Field 'count' expected a number but got 'not-a-count'.",
        ]
        assert not model_class._base_manager.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "pick_input",
    [pytest.param({}, id="omitted"), pytest.param({"pick": None}, id="null")],
)
def test_modelform_optional_field_over_required_column_filled_in_by_model_save_writes(
    pick_input: dict[str, object],
) -> None:
    """A model ``save()`` that fills a ``blank=False`` column in writes, whatever the input.

    The optional form field cleans an omitted value or an explicit ``null`` to ``""``,
    which only ``save()`` could refuse; the mapping runs after a failed save and the
    pre-save guard leaves the ``""`` to it, so an override that stores ``2`` writes the
    row.
    """

    class FilledRequiredPickRow(models.Model):
        pick: _Int = models.IntegerField()
        note: _Text = models.TextField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            if vars(self)["pick"] == "":
                self.pick = 2
            call_forwarded(super().save, args, kwargs)

    with model_tables(FilledRequiredPickRow):
        schema, create_input, _ = _form_class_schema(
            _optional_pick_form(FilledRequiredPickRow, "typed-choice"),
            FilledRequiredPickRow,
            type_fields=("id", "note"),
        )
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": pick_input},
        )
        assert res.errors is None, res.errors
        assert res.data is not None
        assert res.data["createRow"]["errors"] == []
        assert list(FilledRequiredPickRow.objects.values_list("pick", flat=True)) == [2]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "not-blank"])
@pytest.mark.parametrize(
    ("operation", "stored"),
    [
        pytest.param("create", [], id="create-null"),
        pytest.param("update", [{"a": 1}], id="update-null"),
    ],
)
def test_modelform_optional_char_field_over_json_column_explicit_null_is_null_error(
    *,
    blank: bool,
    operation: str,
    stored: list[object],
) -> None:
    """An explicit ``null`` a ``CharField`` cleans to ``""`` over a ``JSONField`` is refused.

    A ``JSONField`` stores ``""`` as the JSON string although Django marks it
    ``empty_strings_allowed = False``, so the column is no unstorable blank: the
    pre-save check names the explicit ``null`` the form field read as ``""`` (the answer
    a text column gets), on a create and an update, and nothing is written. Two guards hold
    it in series: the pre-save refusal of a coerced ``null`` (``_modelform_write_step``'s
    ``refused_fields``) and, were the save reached, the save-time diagnosis naming the
    ``NOT NULL`` column (``_unstorable_cleaned_fields``). An omitted create is the form's own
    resolution of the field, so its ``""`` is stored
    (``test_modelform_optional_char_field_over_json_column_omitted_on_create_stores_its_blank``).
    """
    pick_input = {"pick": None}
    model_class = _blank_choice_model("JsonPickRow", models.JSONField(blank=blank))
    with model_tables(model_class):
        schema, create_input, update_input = _form_class_schema(
            _optional_pick_form(model_class, "char"),
            model_class,
            type_fields=("id", "note"),
        )
        if operation == "update":
            row = model_class.objects.create(pick={"a": 1})
            res = schema.execute_sync(
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"id": str(saved_pk(row)), "d": pick_input},
            )
            payload = res.data and res.data["updateRow"]
        else:
            res = schema.execute_sync(
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"d": pick_input},
            )
            payload = res.data and res.data["createRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [_NULL_PICK_ERROR]}
        assert list(model_class.objects.values_list("pick", flat=True)) == stored


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "not-blank"])
def test_modelform_optional_char_field_over_json_column_omitted_on_create_stores_its_blank(
    *,
    blank: bool,
) -> None:
    """A create omitting a ``CharField`` over a ``JSONField`` stores the ``""`` it cleans to.

    The omission is the form's own resolution of the field, so the pre-save check that
    refuses an explicit ``null`` leaves it, and the ``JSONField`` stores ``""``.
    """
    model_class = _blank_choice_model("JsonPickRow", models.JSONField(blank=blank))
    with model_tables(model_class):
        schema, create_input, _update_input = _form_class_schema(
            _optional_pick_form(model_class, "char"),
            model_class,
            type_fields=("id", "note"),
        )
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {}},
        )
        assert res.errors is None, res.errors
        assert json_at(res.data, "createRow", "errors") == []
        [row] = model_class.objects.all()
        assert json_at(res.data, "createRow", "result") == {"id": saved_pk(row)}
        assert list(model_class.objects.values_list("pick", flat=True)) == [""]


_UNSTORABLE_BLANK_COLUMNS: list[tuple[models.Field[object, object], bool]] = [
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
    column: models.Field[object, object],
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

    array: models.Field[object, object] = postgres_fields.ArrayField(models.TextField())
    hstore: models.Field[object, object] = postgres_fields.HStoreField()
    assert form_resolvers._is_unstorable_blank(array, "") is True
    assert form_resolvers._is_unstorable_blank(hstore, "") is False


# ---------------------------------------------------------------------------
# Save-time ``""`` consumer code sets on a ``null=True`` column (``_blank_type_errors``)
# ---------------------------------------------------------------------------


def _blank_integer_column(*, null: bool) -> models.Field[object, object]:
    """A fresh ``blank=True`` integer column."""
    return models.IntegerField(null=null, blank=True)


def _blank_decimal_column(*, null: bool) -> models.Field[object, object]:
    """A fresh ``blank=True`` decimal column."""
    return models.DecimalField(max_digits=4, decimal_places=2, null=null, blank=True)


def _blank_date_column(*, null: bool) -> models.Field[object, object]:
    """A fresh ``blank=True`` date column."""
    return models.DateField(null=null, blank=True)


def _blank_uuid_column(*, null: bool) -> models.Field[object, object]:
    """A fresh ``blank=True`` UUID column."""
    return models.UUIDField(null=null, blank=True)


class _NullableColumnFactory(Protocol):
    """Build a fresh ``blank=True`` column, ``null`` as asked."""

    def __call__(self, *, null: bool) -> models.Field[object, object]: ...


#: ``kind -> (column factory, value sent, value stored)``: a column a consumer ``CharField``
#: writes, the input a write sends and the value an update starts from.
_BLANK_REFUSING_COLUMNS: dict[str, tuple[_NullableColumnFactory, object, object]] = {
    "integer": (_blank_integer_column, 5, 3),
    "decimal": (_blank_decimal_column, "1.50", decimal.Decimal("2.50")),
    "date": (_blank_date_column, "2026-01-01", datetime.date(2025, 6, 1)),
    "uuid": (_blank_uuid_column, "12345678-1234-5678-1234-567812345678", uuid.UUID(int=7)),
}


def _clean_value_to_blank(_form: forms.BaseForm) -> str:
    """A ``clean_value`` resolving the field to ``""`` whatever was sent."""
    return ""


#: ``shape -> (operation, sends the value, get_form_kwargs bind, form attrs)``: how consumer
#: code sets ``""`` on the column: a ``clean_value`` (create and update) and a
#: ``get_form_kwargs`` binding ``""``.
_BLANK_SETTING_SHAPES: dict[str, tuple[str, bool, str, dict[str, object]]] = {
    "clean-value": (
        "create",
        True,
        "dict",
        {"clean_value": _clean_value_to_blank},
    ),
    "update-clean-value": (
        "update",
        True,
        "dict",
        {"clean_value": _clean_value_to_blank},
    ),
    "hook-binds-blank": (
        "create",
        True,
        "blank-value",
        {},
    ),
}


def _blank_setting_write(
    model_class: type[models.Model],
    shape: str,
    *,
    sent: object,
    stored: object,
) -> ExecutionResult:
    """Write ``model_class`` through a consumer ``CharField`` over ``value`` set to ``""`` by ``shape``.

    An update starts from a row holding ``stored``; ``sent`` is the ``value`` input when the
    shape sends one.
    """
    operation, sends, bind, attrs = _BLANK_SETTING_SHAPES[shape]
    form_class = _keyed_row_form(
        model_class,
        "value",
        forms.CharField(required=False),
        attrs=attrs,
    )
    schema, create_input, update_input = _keyed_row_schema(form_class, model_class, bind=bind)
    data: dict[str, object] = {"title": "New", **({"value": sent} if sends else {})}
    selection = "{ result{ title } errors{ field messages codes path } }"
    if operation == "create":
        query = f"mutation($d: {create_input}!){{ createRow(data:$d){selection} }}"
        return schema.execute_sync(query, variable_values={"d": data})
    row = model_class._base_manager.create(title="Old", value=stored)
    query = f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){selection} }}"
    return schema.execute_sync(query, variable_values={"id": str(saved_pk(row)), "d": data})


def _assert_blank_set_refused(
    column: models.Field[object, object],
    shape: str,
    *,
    sent: object,
    stored: object,
    message: str,
    code: str,
) -> None:
    """Write ``column`` through ``shape``'s ``""`` and assert its one refusal, nothing written."""
    operation = _BLANK_SETTING_SHAPES[shape][0]
    model_class = _keyed_row_model("BlankSetRow", value=column)
    with model_tables(model_class):
        res = _blank_setting_write(model_class, shape, sent=sent, stored=stored)
        assert res.errors is None, res.errors
        root = "createRow" if operation == "create" else "updateRow"
        assert json_at(res.data, root) == {
            "result": None,
            "errors": [
                {
                    "field": "value",
                    "messages": [message],
                    "codes": [code],
                    "path": ["value"],
                },
            ],
        }
        rows = list(model_class._base_manager.values_list("title", "value"))
        assert rows == ([] if operation == "create" else [("Old", stored)])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", list(_BLANK_SETTING_SHAPES))
@pytest.mark.parametrize("kind", list(_BLANK_REFUSING_COLUMNS))
def test_modelform_blank_consumer_code_sets_is_the_columns_own_refusal(
    *,
    kind: str,
    shape: str,
) -> None:
    """A ``""`` consumer code sets on a ``null=True`` column is that column's own refusal.

    A ``clean_value`` answering ``""`` and a ``get_form_kwargs`` binding ``""`` each leave
    ``""`` on an integer, decimal, date or UUID column, which ``save()`` refuses. On a
    ``null=True`` column the envelope carries the column's own ``to_python("")`` refusal, keyed
    and pathed like the ``null`` error: code ``invalid`` and Django's message with its
    ``value`` applied, never "This field cannot be null." for a column that stores ``NULL``.
    Nothing is written. A ``null=False`` twin keeps its ``null`` error
    (``test_modelform_blank_consumer_code_sets_on_a_not_null_column_is_its_null_error``).
    """
    factory, sent, stored = _BLANK_REFUSING_COLUMNS[kind]
    column = factory(null=True)
    _assert_blank_set_refused(
        column,
        shape,
        sent=sent,
        stored=stored,
        message=str(column.error_messages["invalid"]) % {"value": ""},
        code="invalid",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", list(_BLANK_SETTING_SHAPES))
@pytest.mark.parametrize("kind", list(_BLANK_REFUSING_COLUMNS))
def test_modelform_blank_consumer_code_sets_on_a_not_null_column_is_its_null_error(
    *,
    kind: str,
    shape: str,
) -> None:
    """A ``""`` consumer code sets on a ``null=False`` column is that column's ``null`` error.

    The column cannot store ``NULL`` either, so the envelope carries Django's ``null`` message
    and code, keyed and pathed by the column. Nothing is written.
    """
    factory, sent, stored = _BLANK_REFUSING_COLUMNS[kind]
    column = factory(null=False)
    _assert_blank_set_refused(
        column,
        shape,
        sent=sent,
        stored=stored,
        message=str(column.error_messages["null"]),
        code="null",
    )


@pytest.mark.django_db(transaction=True)
def test_update_hook_dropping_an_omitted_fields_key_keeps_the_stored_value() -> None:
    """A ``get_form_kwargs`` binding a copy without an omitted field's key changes nothing.

    The update binds no key for a field its input omits: the field is disabled and cleans
    its initial, the stored value (``_disable_omitted``), so a hook leaving its key out of
    the data it binds writes the stored value back, never ``""``.
    """
    model_class = _keyed_row_model(
        "DroppedKeyRow",
        value=models.IntegerField(null=True, blank=True),
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.CharField(required=False)),
            operation="update",
            data={"title": "New"},
            stored={"value": 3},
            mode="sync",
            bind="drop-value",
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 3)]


class _TypeRefusingIntegerField(models.IntegerField[object, object]):
    """An integer column whose ``to_python`` refuses ``""`` with a ``TypeError``.

    Neither ``ValidationError`` nor ``ValueError``: the save-time diagnosis must not let it
    replace the save's own exception.
    """

    @override
    def to_python(self, value: object) -> object:
        if value == "":
            raise TypeError("no integer in an empty string")
        return object_result(super().to_python, value)


class _BlankAcceptingIntegerField(models.IntegerField[object, object]):
    """An integer column whose ``to_python`` reads ``""`` as ``None``, as a nullable boolean's does.

    Its ``get_prep_value`` still refuses ``""`` (``int("")``), so the save fails.
    """

    @override
    def to_python(self, value: object) -> object:
        if value == "":
            return None
        return object_result(super().to_python, value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "column_class",
    [
        pytest.param(_TypeRefusingIntegerField, id="to-python-type-error"),
        pytest.param(_BlankAcceptingIntegerField, id="to-python-accepts"),
    ],
)
def test_modelform_blank_a_nullable_column_to_python_refuses_otherwise_is_not_named(
    column_class: type[models.IntegerField[object, object]],
) -> None:
    """A ``""`` whose column ``to_python`` raises no ``ValidationError`` names no column.

    A ``get_form_kwargs`` binds ``""`` on a ``null=True`` column whose ``to_python``
    raises a ``TypeError`` for it, or accepts it, while its ``get_prep_value`` refuses the
    save with a ``ValueError``. No column explains the failure: the save's own
    ``ValueError`` reaches the response unchanged, never the ``TypeError``, and nothing is
    written.
    """
    model_class = _keyed_row_model(
        "UnnamedBlankRow",
        value=column_class(null=True, blank=True),
    )
    with model_tables(model_class):
        res = _blank_setting_write(model_class, "hook-binds-blank", sent=None, stored=None)
        assert res.errors is not None
        assert [type(error.original_error) for error in res.errors] == [ValueError]
        assert [error.message for error in res.errors] == [
            "Field 'value' expected a number but got ''.",
        ]
        assert not model_class._base_manager.exists()


# ---------------------------------------------------------------------------
# Save-time ``""`` on a ``null=False`` ``ArrayField`` (PostgreSQL ``DataError``)
# ---------------------------------------------------------------------------

_TAG_CHOICES = [("x", "X"), ("y", "Y")]

_NULL_TAGS_ERROR = {
    "field": "tags",
    "messages": ["This field cannot be null."],
    "codes": ["null"],
    "path": ["tags"],
}


def _blank_tags_model(*, client_key: bool, blank: bool = True) -> type[models.Model]:
    """A synthetic model: a ``title`` and a ``null=False`` text ``ArrayField`` ``tags`` of ``blank``.

    With ``client_key`` the row is keyed by a client-assigned text ``code``, so a create
    saves through ``save(commit=False)`` and ``save_new_row``'s INSERT.
    """
    from django.contrib.postgres import fields as postgres_fields  # noqa: PLC0415 - needs the Postgres driver

    tags: ArrayField[list[str], list[str]] = postgres_fields.ArrayField(
        models.TextField(),
        blank=blank,
    )
    key: dict[str, models.Field[object, object]] = (
        {"code": models.TextField(primary_key=True)} if client_key else {}
    )
    return type(
        "BlankTagsRow",
        (models.Model,),
        {
            "__module__": __name__,
            "title": models.TextField(),
            "tags": tags,
            "Meta": type("Meta", (), {"app_label": "products", "managed": False}),
            **key,
        },
    )


def _wrap_a_present_tag(form: forms.BaseForm) -> object:
    """Wrap a non-empty cleaned ``tags`` value into the stored list; leave an empty one as is."""
    value = dict_of(form.cleaned_data)["tags"]
    return [value] if value else value


def _blank_tags_form(
    model_class: type[models.Model],
    kind: str,
    *,
    client_key: bool,
) -> type[forms.BaseForm]:
    """A ``ModelForm`` declaring an optional single-value ``tags`` field of ``kind``.

    ``char-wrapping`` carries a ``clean_tags`` that wraps only a non-empty value, so an
    empty value reaches the instance unwrapped as the field's ``empty_value`` ``""``.
    """
    form_fields: dict[str, Callable[[], forms.Field]] = {
        "choice": lambda: forms.ChoiceField(choices=_TAG_CHOICES, required=False),
        "typed-choice": lambda: forms.TypedChoiceField(choices=_TAG_CHOICES, required=False),
        "char": lambda: forms.CharField(required=False),
        "char-wrapping": lambda: forms.CharField(required=False),
    }
    fields = ("code", "title", "tags") if client_key else ("title", "tags")
    attrs: dict[str, object] = {
        "tags": form_fields[kind](),
        "Meta": type("Meta", (), {"model": model_class, "fields": fields}),
    }
    if kind == "char-wrapping":
        attrs["clean_tags"] = _wrap_a_present_tag
    return type("BlankTagsForm", (forms.ModelForm,), attrs)


def _form_class_schema(
    form_class: type[forms.BaseForm],
    model_class: type[models.Model],
    *,
    type_fields: tuple[str, ...],
) -> tuple[strawberry.Schema, str, str]:
    """A non-Relay primary + create / update mutations over ``form_class``, with the input names.

    The primary type over ``model_class`` selects ``type_fields``.
    """
    type(
        f"{model_class.__name__}T",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": model_class, "fields": type_fields},
            ),
        },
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
    update = type(
        "UpdateRow",
        (DjangoModelFormMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {"form_class": form_class, "operation": "update", "permission_classes": []},
            ),
        },
    )

    @strawberry.type
    class Mutation:
        create_row = DjangoMutationField(create)
        update_row = DjangoMutationField(update)

    finalize_django_types()
    assert create._input_class is not None
    assert update._input_class is not None
    return _schema(Mutation), create._input_class.__name__, update._input_class.__name__


def _execute_in_mode(
    schema: strawberry.Schema,
    query: str,
    variables: dict[str, object],
    *,
    mode: str,
) -> ExecutionResult:
    """Run ``query`` through the sync pipeline, or the async one under ``async_to_sync``.

    ``async_to_sync`` sends the async pipeline's thread-sensitive body back to this thread,
    so both modes write on the test's own connection.
    """
    if mode == "sync":
        return schema.execute_sync(query, variable_values=variables)
    return async_to_sync(schema.execute)(query, variable_values=variables)


_BLANK_TAGS_INPUTS = [
    pytest.param("create", {"title": "New", "tags": ""}, id="create-empty"),
    pytest.param("create", {"title": "New", "tags": None}, id="create-null"),
    pytest.param("create", {"title": "New"}, id="create-omitted"),
    pytest.param(
        "keyed-create",
        {"code": "K1", "title": "New", "tags": ""},
        id="keyed-create-empty",
    ),
    pytest.param(
        "keyed-create",
        {"code": "K1", "title": "New", "tags": None},
        id="keyed-create-null",
    ),
    pytest.param("keyed-create", {"code": "K1", "title": "New"}, id="keyed-create-omitted"),
    pytest.param("update", {"tags": ""}, id="update-empty"),
    pytest.param("update", {"tags": None}, id="update-null"),
]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "kind",
    [
        "choice",
        "typed-choice",
        "char",
        "char-wrapping",
    ],
)
@pytest.mark.parametrize(("operation", "data"), _BLANK_TAGS_INPUTS)
@pytest.mark.parametrize("column", ["blank", "not-blank"])
def test_modelform_blank_array_cleaned_to_empty_string_is_field_keyed_null_error(
    operation: str,
    data: dict[str, object],
    kind: str,
    mode: str,
    column: str,
) -> None:
    """An optional single-value field cleaning ``""`` onto a ``null=False`` array is ``null``.

    The form field cleans ``""``, an explicit ``null`` or an omitted create value to its
    ``empty_value`` ``""``; ``ModelForm._post_clean`` writes it onto the instance and no
    model validation reads it (``Model.clean_fields`` skips a ``blank=True`` column's
    empty value, and ``_get_validation_exclusions`` leaves a ``blank=False`` column whose
    optional form field cleaned empty out of ``full_clean``), so PostgreSQL refuses the
    save with a ``DataError`` (malformed array literal). The ``ModelForm`` save diagnoses the column
    from the instance it attempted: the envelope is keyed by ``tags`` with Django's
    ``null`` message and code, on a create, a client-assigned-key create and an update,
    sync and async. Nothing is written, and the connection still answers the query that
    reads the table afterwards.
    """
    client_key = operation == "keyed-create"
    model_class = _blank_tags_model(client_key=client_key, blank=column == "blank")
    with model_tables(model_class):
        schema, create_input, update_input = _form_class_schema(
            _blank_tags_form(model_class, kind, client_key=client_key),
            model_class,
            type_fields=("code" if client_key else "id", "title"),
        )
        stored: list[tuple[object, object]] = []
        if operation == "update":
            row = model_class._base_manager.create(title="Old", tags=["x"])
            stored = [("Old", ["x"])]
            query = (
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ title } errors{ field messages codes path } } }"
            )
            res = _execute_in_mode(schema, query, {"id": str(saved_pk(row)), "d": data}, mode=mode)
            payload = res.data and res.data["updateRow"]
        else:
            query = (
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ title } errors{ field messages codes path } } }"
            )
            res = _execute_in_mode(schema, query, {"d": data}, mode=mode)
            payload = res.data and res.data["createRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [_NULL_TAGS_ERROR]}
        assert list(model_class._base_manager.values_list("title", "tags")) == stored


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_modelform_unrelated_save_data_error_propagates(operation: str, mode: str) -> None:
    """A ``DataError`` no column explains propagates unchanged; nothing is written.

    The consumer's ``save()`` runs a cast PostgreSQL refuses (a ``DataError`` the
    database raised) while ``tags`` holds a wrapped list the column stores and
    ``title`` a text value, so no column explains the failure: the exception is the
    trigger, never the diagnosis, and the response carries the ``DataError`` itself.
    """
    from django.contrib.postgres import fields as postgres_fields  # noqa: PLC0415 - needs the Postgres driver

    class CastingTagsRow(models.Model):
        title: _Text = models.TextField(blank=True)
        tags: ArrayField[list[str], list[str]] = postgres_fields.ArrayField(
            models.TextField(),
            blank=True,
        )

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT %s::integer", ["not a number"])
            call_forwarded(super().save, args, kwargs)

    class WrappingTagsForm(forms.ModelForm[CastingTagsRow]):
        tags = forms.CharField(required=False)

        class Meta:
            model = CastingTagsRow
            fields = ("title", "tags")

        def clean_tags(self) -> object:
            return _wrap_a_present_tag(self)

    with model_tables(CastingTagsRow):
        schema, create_input, update_input = _form_class_schema(
            WrappingTagsForm,
            CastingTagsRow,
            type_fields=("id", "title"),
        )
        if operation == "update":
            [row] = CastingTagsRow._base_manager.bulk_create(
                [CastingTagsRow(title="", tags=["y"])],
            )
            stored: list[tuple[object, object]] = [("", ["y"])]
            query = (
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ title } errors{ field messages codes } } }"
            )
            variables: dict[str, object] = {"id": str(saved_pk(row)), "d": {"tags": "x"}}
        else:
            stored = []
            query = (
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ title } errors{ field messages codes } } }"
            )
            variables = {"d": {"title": "", "tags": "x"}}
        res = _execute_in_mode(schema, query, variables, mode=mode)
        assert res.errors is not None
        assert [type(error.original_error) for error in res.errors] == [DataError]
        assert list(CastingTagsRow._base_manager.values_list("title", "tags")) == stored


# ---------------------------------------------------------------------------
# Save-time ``None`` on a ``null=False`` column (``_unstorable_cleaned_fields``)
# ---------------------------------------------------------------------------


def _blank_amount_model(name: str) -> type[models.Model]:
    """A synthetic model: a ``blank=True, null=False`` plain integer column ``amount``.

    The optional ``forms.IntegerField`` Django builds for it cleans an omitted or
    explicit ``null`` to ``None``, which ``Model.clean_fields`` skips.
    """
    return type(
        name,
        (models.Model,),
        {
            "__module__": __name__,
            "amount": models.IntegerField(blank=True),
            "Meta": type("Meta", (), {"app_label": "products", "managed": False}),
        },
    )


@pytest.mark.parametrize(
    ("operation", "amount_input", "stored"),
    [
        pytest.param("create", {"amount": None}, None, id="create-null"),
        pytest.param("create", {}, None, id="create-omitted"),
        pytest.param("update", {"amount": None}, 7, id="update-null"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_modelform_none_on_not_null_scalar_is_field_keyed_null_error(
    operation: str,
    amount_input: dict[str, object],
    stored: object,
) -> None:
    """``None`` on a ``blank=True, null=False`` scalar is the column's ``null`` error.

    The save reaches the database's ``NOT NULL`` ``IntegrityError``, which the
    ``ModelForm`` save diagnoses from the instance it attempted: the envelope is keyed
    by the column with Django's ``null`` message and code, never the ``"__all__"``
    ``constraint`` error, and the write does not happen (no row on create, the stored
    value unchanged on update).
    """
    model_class = _blank_amount_model("BlankAmountRow")
    with model_tables(model_class):
        schema, create_input, update_input = _blank_choice_schema(model_class, ("amount",))
        if operation == "create":
            res = schema.execute_sync(
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"d": amount_input},
            )
            payload = res.data and res.data["createRow"]
        else:
            row = model_class.objects.create(amount=stored)
            res = schema.execute_sync(
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"id": str(saved_pk(row)), "d": amount_input},
            )
            payload = res.data and res.data["updateRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [NULL_AMOUNT_ERROR]}
        assert list(model_class.objects.values_list("amount", flat=True)) == (
            [] if stored is None else [stored]
        )


@pytest.mark.django_db(transaction=True)
def test_modelform_none_filled_in_by_model_save_writes() -> None:
    """A model ``save()`` that fills a ``None`` ``null=False`` column in writes.

    The diagnosis runs only after a failed save (django-trac 13776): an explicit
    ``null`` reaches ``save()`` as ``None``, the override stores ``5`` and the row is
    written with no error.
    """

    class FilledAmountRow(models.Model):
        amount: _Int = models.IntegerField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            if vars(self)["amount"] is None:
                self.amount = 5
            call_forwarded(super().save, args, kwargs)

    with model_tables(FilledAmountRow):
        schema, create_input, _ = _blank_choice_schema(FilledAmountRow, ("amount",))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {"amount": None}},
        )
        assert res.errors is None, res.errors
        assert res.data is not None
        assert res.data["createRow"]["errors"] == []
        assert list(FilledAmountRow.objects.values_list("amount", flat=True)) == [5]


@pytest.mark.django_db(transaction=True)
def test_modelform_update_null_on_not_null_foreign_key_is_field_keyed_null_error() -> None:
    """An update sending ``itemId: null`` on ``ItemHold.item`` is the ``itemId`` ``null`` error.

    ``item`` is ``blank=True, null=False``: the form's optional ``ModelChoiceField``
    cleans the ``null`` to ``None`` and the forced UPDATE hits ``NOT NULL`` inside
    ``forced_save_or_field_errors``'s savepoint. The error is keyed through the
    backing model's ``item`` to the input's ``itemId``, as the model flavor keys the
    same input, and the stored reference is unchanged. (Fakeshop's live
    ``createItemHoldViaForm`` pins the create; it has no ``ItemHold`` update form.)
    """
    seed_data(1)
    item = product_models.Item.objects.earliest("pk")
    hold = product_models.ItemHold.objects.create(reason="reserved", item=item)
    schema, _, update_input = _blank_choice_schema(
        product_models.ItemHold,
        ("reason", "item"),
        type_fields=("reason",),
    )
    res = schema.execute_sync(
        f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
        "result{ id } errors{ field messages codes } } }",
        variable_values={"id": str(saved_pk(hold)), "d": {"itemId": None}},
    )
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["updateRow"] == {
        "result": None,
        "errors": [
            {"field": "itemId", "messages": ["A hold needs an item."], "codes": ["null"]},
        ],
    }
    assert list(product_models.ItemHold.objects.values_list("item", flat=True)) == [item.pk]


def _narrowed_save_model(name: str, update_field: str) -> type[models.Model]:
    """A synthetic model whose ``save()`` narrows every update to ``update_fields=[update_field]``.

    ``amount`` is a ``blank=True, null=False`` integer, ``label`` a unique text column,
    ``category`` a ``blank=True, null=False`` foreign key; a create saves every column.
    """

    def save(self: models.Model, *args: object, **kwargs: object) -> None:
        if not self._state.adding:
            kwargs["update_fields"] = [update_field]
        call_forwarded(models.Model.save, (self, *args), kwargs)

    return type(
        name,
        (models.Model,),
        {
            "__module__": __name__,
            "amount": models.IntegerField(blank=True),
            "label": models.TextField(unique=True),
            "category": models.ForeignKey(
                product_models.Category,
                blank=True,
                on_delete=models.CASCADE,
            ),
            "save": save,
            "Meta": type("Meta", (), {"app_label": "products", "managed": False}),
        },
    )


@pytest.mark.django_db(transaction=True)
def test_modelform_save_time_null_skips_a_column_outside_update_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``None`` column the refused save leaves out of ``update_fields`` is never the diagnosis.

    The model ``save()`` narrows every update to ``update_fields=["label"]``, so the
    client's ``null`` on ``amount`` never reaches the ``UPDATE``; the form's ``label``
    uniqueness check is turned off, so the database refuses the duplicate ``label``
    instead. The diagnosis reads only the columns that save writes, so the failure is the
    ``"__all__"`` ``constraint`` envelope, not ``amount``'s ``null`` error. Nothing is
    written.
    """
    seed_data(1)
    category = product_models.Category.objects.earliest("pk")
    model_class = _narrowed_save_model("NarrowedLabelRow", "label")
    with model_tables(model_class):
        schema, _, update_input = _blank_choice_schema(
            model_class,
            ("amount", "label"),
            type_fields=("amount", "label"),
        )
        _ = model_class.objects.create(amount=7, label="taken", category=category)
        row = model_class.objects.create(amount=8, label="mine", category=category)

        def validate_unique(self: models.Model, exclude: object = None) -> None:
            del self, exclude

        monkeypatch.setattr(model_class, "validate_unique", validate_unique)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"amount": None, "label": "taken"}},
        )
        assert res.errors is None, res.errors
        assert res.data == {"updateRow": {"result": None, "errors": CONSTRAINT_ENVELOPE}}
        stored = model_class.objects.order_by("pk").values_list("amount", "label")
        assert list(stored) == [(7, "taken"), (8, "mine")]


@pytest.mark.parametrize("update_field", ["category", "category_id"])
@pytest.mark.django_db(transaction=True)
def test_modelform_save_time_null_inside_update_fields_by_name_or_attname_is_field_keyed(
    update_field: str,
) -> None:
    """A ``None`` column the refused save names in ``update_fields`` keeps its ``null`` error.

    Django accepts an ``update_fields`` entry by field name or by ``attname``; a model
    ``save()`` that narrows the update to the cleared foreign key under either spelling
    writes the column, so the database's ``NOT NULL`` refusal is that column's
    field-keyed ``null`` error under ``categoryId``, and the stored key is unchanged.
    """
    seed_data(1)
    category = product_models.Category.objects.earliest("pk")
    model_class = _narrowed_save_model("NarrowedCategoryRow", update_field)
    with model_tables(model_class):
        schema, _, update_input = _blank_choice_schema(
            model_class,
            ("label", "category"),
            type_fields=("label",),
        )
        row = model_class.objects.create(amount=1, label="mine", category=category)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"categoryId": None}},
        )
        assert res.errors is None, res.errors
        assert res.data == {
            "updateRow": {
                "result": None,
                "errors": [
                    {
                        "field": "categoryId",
                        "messages": ["This field cannot be null."],
                        "codes": ["null"],
                    },
                ],
            },
        }
        assert list(model_class.objects.values_list("category", flat=True)) == [category.pk]


@pytest.mark.django_db(transaction=True)
def test_modelform_save_refused_before_the_row_saves_is_the_consumers_own_error() -> None:
    """A model ``save()`` raising before its row saves is never diagnosed from the row.

    The row's save never started, so no column was written and none can be what the
    failure refused: the consumer's ``ValidationError`` maps as raised under ``label``,
    though the client's ``null`` left ``amount`` holding ``None``. Nothing is written.
    """

    class RefusingRow(models.Model):
        amount: _Int = models.IntegerField(blank=True)
        label: _Text = models.TextField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            raise ValidationError({"label": ValidationError("Not this label.", code="taken")})

    with model_tables(RefusingRow):
        schema, create_input, _ = _blank_choice_schema(RefusingRow, ("amount", "label"))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {"amount": None, "label": "x"}},
        )
        assert res.errors is None, res.errors
        assert res.data == {
            "createRow": {
                "result": None,
                "errors": [
                    {"field": "label", "messages": ["Not this label."], "codes": ["taken"]},
                ],
            },
        }
        assert not RefusingRow.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_modelform_save_time_null_is_read_from_the_refused_row_only() -> None:
    """A refused save of another row never names the form's own ``None`` column.

    The model ``save()`` first saves a sibling row of its class that holds ``None`` on
    ``amount``: the database refuses the sibling, so the form's instance never starts its
    save. The diagnosis reads only the refused saves of ``form.instance``, so the failure
    is the ``"__all__"`` ``constraint`` envelope, not ``amount``'s ``null`` error read from
    the form's row. Nothing is written.
    """

    class SiblingFirstRow(models.Model):
        amount: _Int = models.IntegerField(blank=True)
        label: _Text = models.TextField(blank=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            if self.label != "sibling":
                type(self)(amount=None, label="sibling").save()
            call_forwarded(super().save, args, kwargs)

    with model_tables(SiblingFirstRow):
        schema, create_input, _ = _blank_choice_schema(SiblingFirstRow, ("amount", "label"))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {"amount": None, "label": "x"}},
        )
        assert res.errors is None, res.errors
        assert res.data == {"createRow": {"result": None, "errors": CONSTRAINT_ENVELOPE}}
        assert not SiblingFirstRow.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_modelform_save_time_null_reads_the_latest_attempt_of_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refused save the diagnosis reads is the row's attempt that raised, not a swallowed one.

    The model ``save()`` first tries an update narrowed to ``update_fields=["label"]``
    that the database refuses (a duplicate ``label``; the form's uniqueness check is turned
    off) and swallows, then retries the whole row with a free ``label``, which the database
    refuses for the client's ``null`` ``amount``. Both attempts are recorded and only the
    retry, the attempt that raised, writes ``amount``, so the failure is ``amount``'s
    field-keyed ``null`` error.
    """

    class RetryingRow(models.Model):
        amount: _Int = models.IntegerField(blank=True)
        label: _Text = models.TextField(unique=True)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            if not self._state.adding:
                try:
                    with transaction.atomic():
                        call_forwarded(
                            models.Model.save,
                            (self, *args),
                            {**kwargs, "update_fields": ["label"]},
                        )
                except IntegrityError:
                    self.label = "free"
            call_forwarded(models.Model.save, (self, *args), kwargs)

    with model_tables(RetryingRow):
        schema, _, update_input = _blank_choice_schema(RetryingRow, ("amount", "label"))
        _ = RetryingRow.objects.create(amount=7, label="taken")
        row = RetryingRow.objects.create(amount=8, label="mine")

        def validate_unique(self: models.Model, exclude: object = None) -> None:
            del self, exclude

        monkeypatch.setattr(RetryingRow, "validate_unique", validate_unique)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"amount": None, "label": "taken"}},
        )
        assert res.errors is None, res.errors
        assert res.data == {
            "updateRow": {
                "result": None,
                "errors": [
                    {
                        "field": "amount",
                        "messages": ["This field cannot be null."],
                        "codes": ["null"],
                    },
                ],
            },
        }
        stored = RetryingRow.objects.order_by("pk").values_list("amount", "label")
        assert list(stored) == [(7, "taken"), (8, "mine")]


@pytest.mark.django_db(transaction=True)
def test_modelform_failure_after_the_row_saved_names_no_column() -> None:
    """A failure after the row's save completed never names a column read from the instance.

    The model ``save()`` narrows the update to ``update_fields=["label"]`` and completes
    while the client's ``null`` leaves ``amount`` holding ``None``; ``form.save_m2m()`` then
    raises an ``IntegrityError``. The completed save is no longer an attempt, so no column is
    named: the failure is the ``"__all__"`` ``constraint`` envelope and the update rolls back.
    """
    seed_data(1)
    category = product_models.Category.objects.earliest("pk")
    model_class = _narrowed_save_model("NarrowedThenM2MRow", "label")

    class RefusingM2MForm(forms.ModelForm[models.Model]):
        class Meta:
            model = model_class
            fields = ("amount", "label")

        def _save_m2m(self) -> None:
            raise IntegrityError("the m2m rows were refused")

    with model_tables(model_class):
        schema, _, update_input = _form_class_schema(
            RefusingM2MForm,
            model_class,
            type_fields=("id", "amount", "label"),
        )
        row = model_class.objects.create(amount=8, label="mine", category=category)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"amount": None, "label": "other"}},
        )
        assert res.errors is None, res.errors
        assert res.data == {"updateRow": {"result": None, "errors": CONSTRAINT_ENVELOPE}}
        stored = model_class.objects.values_list("amount", "label")
        assert list(stored) == [(8, "mine")]


def _dotted_prefix_item_form() -> type[forms.ModelForm[product_models.Item]]:
    """An item form under the prefix ``item`` whose ``add_prefix`` joins with a dot."""

    class DottedPrefixItemForm(_item_model_form()):
        prefix = "item"

        @override
        def add_prefix(self, field_name: str) -> str:
            return f"{self.prefix}.{field_name}" if self.prefix else field_name

    return DottedPrefixItemForm


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("is_private", "errors", "stored"),
    [(None, [NULL_IS_PRIVATE_ERROR], []), (True, [], [True])],
    ids=["explicit-null", "value"],
)
def test_modelform_create_binds_and_reads_through_the_form_add_prefix(
    is_private: object,
    errors: list[dict[str, object]],
    stored: list[bool],
) -> None:
    """A consumer ``add_prefix`` override names the key the package binds and reads.

    The data is re-keyed through the form's own ``add_prefix`` (``item.<name>``, never a
    hand-built ``item-<name>``), so the form reads every value, and the explicit-``null``
    check reads the bound ``None`` under the same key: ``isPrivate: null`` is the ``null``
    error, nothing written; a value is stored.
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
    ) = _build_item_form_schema(form_class=_dotted_prefix_item_form())
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("Cat"),
    )
    cat.refresh_from_db()
    res = schema.execute_sync(
        "mutation($d: DottedPrefixItemFormInput!){ createItem(data:$d){ "
        "node{ id } errors{ field messages codes } } }",
        variable_values={
            "d": {
                "name": "DottedPrefix",
                "categoryId": global_id_for(CategoryT, saved_pk(cat)),
                "isPrivate": is_private,
            },
        },
    )
    assert res.errors is None, res.errors
    assert json_at(res.data, "createItem", "errors") == errors
    written = product_models.Item.objects.filter(name="DottedPrefix")
    assert list(written.values_list("is_private", flat=True)) == stored


def _update_prefixed_media_schema(
    *,
    own: str,
    seen: list[dict[str, object]] | None = None,
) -> tuple[strawberry.Schema, type[DjangoType]]:
    """Build ``updateMedia`` over a ``MediaSpecimen`` form under the prefix ``m``.

    The mutation's ``get_form_kwargs`` binds its own ``m-<name>`` keyed copy of the
    mapping ``own`` names (``"data"`` or ``"files"``) and passes the package's other
    mapping through, so the package re-keys only that one. ``"multivalue"`` binds the
    bare data as the immutable ``QueryDict`` a form post arrives as and the bare files as
    a ``MultiValueDict``, both of which the package re-keys into copies. ``"partial"``
    binds the data keyed ``m-<name>`` beside a bare ``label`` the form never reads, a
    mapping its builder keyed, which the package leaves as bound. ``"source"`` adds a
    bare ``source`` key the form's ``clean()`` reads, which is no form field and so stays
    as bound. ``"kept-files"`` binds its own bare copy of the files and appends it to
    ``seen``, so a test can read it after the write.
    """

    class MediaForm(forms.ModelForm[scalars_models.MediaSpecimen]):
        prefix = "m"

        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("label", "attachment")

        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if own == "source" and self.data.get("source") != "api":
                raise ValidationError("The source key was not bound as sent.")
            return cleaned

    class MediaT(DjangoType, relay.Node):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("id", "label")
            primary = True

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = MediaForm
            operation = "update"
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
            if own == "multivalue":
                kwargs["data"] = QueryDict(urlencode(data))
                kwargs["files"] = MultiValueDict({name: [value] for name, value in files.items()})
                return kwargs
            if own == "source":
                kwargs["data"] = {**data, "source": "api"}
                return kwargs
            if own == "kept-files":
                kept = dict(files)
                if seen is not None:
                    seen.append(kept)
                kwargs["files"] = kept
                return kwargs
            if own == "partial":
                prefixed = {f"m-{name}": value for name, value in data.items()}
                kwargs["data"] = {"label": "unprefixed", **prefixed}
                return kwargs
            bound = data if own == "data" else files
            kwargs[own] = {f"m-{name}": value for name, value in bound.items()}
            return kwargs

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    finalize_django_types()
    return _schema(Mutation), MediaT


_STORED_ATTACHMENT = "scalar_media/files/stored.txt"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "own",
    [
        "data",
        "files",
        "multivalue",
        "partial",
        "source",
    ],
    ids=[
        "consumer-data",
        "consumer-files",
        "multivalue",
        "partial",
        "non-field-key",
    ],
)
@pytest.mark.parametrize(
    ("change", "errors", "new_label"),
    [
        (
            {"label": "renamed", "attachment": None},
            [{"field": "attachment", "codes": ["required"]}],
            None,
        ),
        ({"label": "renamed"}, [], "renamed"),
    ],
    ids=["explicit-null", "file-omitted"],
)
def test_update_under_a_half_rekeyed_prefix_binds_both_mappings(
    own: str,
    change: dict[str, object],
    errors: list[dict[str, object]],
    new_label: str | None,
) -> None:
    """Each of ``data`` / ``files`` is re-keyed on its own, only while it holds no prefixed key.

    A ``get_form_kwargs`` that binds its own prefixed copy of one mapping keeps it as
    bound, and the package re-keys the other; a bare-keyed immutable ``QueryDict`` and
    ``MultiValueDict`` are re-keyed into copies, data holding a prefixed key beside a
    bare one is left as bound, and a key no form field names stays bare beside the
    re-keyed fields. The form reads both: the explicit
    ``attachment: null`` on the required file is its ``required`` error, nothing written,
    and an update omitting the file writes the label and keeps the file.
    """
    schema, media_type = _update_prefixed_media_schema(own=own)
    specimen = _stored_media_specimen()
    label = specimen.label
    res = schema.execute_sync(
        _UPDATE_MEDIA,
        variable_values={"id": global_id_for(media_type, saved_pk(specimen)), "d": change},
    )
    assert res.errors is None, res.errors
    assert json_at(res.data, "updateMedia", "errors") == errors
    specimen.refresh_from_db()
    assert specimen.label == (new_label or label)
    assert specimen.attachment.name == _STORED_ATTACHMENT


@pytest.mark.django_db
def test_update_under_a_prefix_never_mutates_the_bound_files_mapping() -> None:
    """A files ``dict`` the hook binds and keeps a reference to reads unchanged after the write.

    The package re-keys it into a new mapping it binds in its place, so the hook's dict
    keeps its bare key while the form reads the explicit ``attachment: null`` under the
    prefix and answers the required file's ``required`` error.
    """
    seen: list[dict[str, object]] = []
    schema, media_type = _update_prefixed_media_schema(own="kept-files", seen=seen)
    specimen = _stored_media_specimen()
    res = schema.execute_sync(
        _UPDATE_MEDIA,
        variable_values={
            "id": global_id_for(media_type, saved_pk(specimen)),
            "d": {"attachment": None},
        },
    )
    assert res.errors is None, res.errors
    assert json_at(res.data, "updateMedia", "errors") == [
        {"field": "attachment", "codes": ["required"]},
    ]
    assert seen == [{"attachment": False}]


# One unattached column per case below: ``_blank_choice_model`` binds each to its own model class.
_TEXT_PICK_ON_CREATE: models.Field[object, object] = models.TextField(
    choices=[("a", "A"), ("b", "B")],
    blank=True,
)
_TEXT_PICK_ON_UPDATE: models.Field[object, object] = models.TextField(
    choices=[("a", "A"), ("b", "B")],
    blank=True,
)


@pytest.mark.parametrize(
    ("column", "operation", "stored"),
    [
        pytest.param(_TEXT_PICK_ON_CREATE, "create", None, id="create"),
        pytest.param(_TEXT_PICK_ON_UPDATE, "update", "a", id="update"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_modelform_null_on_blank_text_choice_is_field_keyed_null_error(
    column: models.Field[object, object],
    operation: str,
    stored: object,
) -> None:
    """``pick: null`` on a ``blank=True, null=False`` text choice column is the ``null`` error.

    The column's ``TypedChoiceField`` cleans the ``null`` to its ``empty_value`` ``""``,
    which a text column stores, so the save would clear the column the client sent
    ``null`` for. The error is keyed by the column with Django's ``null`` message and
    code and nothing is written. The omitted (create) or disabled (update) ``note``
    is not an explicit ``null``, so it is never named.
    """
    model_class = _blank_choice_model("TextPickRow", column)
    with model_tables(model_class):
        schema, create_input, update_input = _blank_choice_schema(model_class, ("pick", "note"))
        if operation == "create":
            res = schema.execute_sync(
                f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"d": {"pick": None}},
            )
            payload = res.data and res.data["createRow"]
        else:
            row = model_class.objects.create(pick=stored)
            res = schema.execute_sync(
                f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
                "result{ id } errors{ field messages codes } } }",
                variable_values={"id": str(saved_pk(row)), "d": {"pick": None}},
            )
            payload = res.data and res.data["updateRow"]
        assert res.errors is None, res.errors
        assert payload == {"result": None, "errors": [_NULL_PICK_ERROR]}
        assert list(model_class.objects.values_list("pick", flat=True)) == (
            [] if stored is None else [stored]
        )


@pytest.mark.django_db(transaction=True)
def test_modelform_update_null_on_nullable_column_clears_it() -> None:
    """``pick: null`` on a ``null=True`` integer column stores ``NULL`` with no error.

    The column stores the clear the client sent, so the coerced-``null`` check never
    names it.
    """
    model_class = _blank_choice_model(
        "NullablePickRow",
        models.IntegerField(blank=True, null=True),
    )
    with model_tables(model_class):
        schema, _, update_input = _blank_choice_schema(model_class, ("pick",))
        row = model_class.objects.create(pick=3)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"pick": None}},
        )
        assert res.errors is None, res.errors
        assert res.data is not None
        assert res.data["updateRow"]["errors"] == []
        assert list(model_class.objects.values_list("pick", flat=True)) == [None]


def _nullable_value_form(
    model_class: type[models.Model],
    form_field: forms.Field | None,
    attrs: Mapping[str, object] | None = None,
) -> type[forms.BaseForm]:
    """A ``ModelForm`` over ``title`` and ``value``, declaring ``form_field`` when one is given."""
    if form_field is not None:
        return _keyed_row_form(model_class, "value", form_field, attrs=attrs)
    return type(
        "NullableValueForm",
        (forms.ModelForm,),
        {
            "Meta": type("Meta", (), {"model": model_class, "fields": ("title", "value")}),
            **(attrs or {}),
        },
    )


def _assert_nullable_write(
    column: models.Field[object, object],
    form_field: forms.Field | None,
    *,
    operation: str,
    data: dict[str, object],
    stored: object,
    mode: str,
    expected: object,
    attrs: Mapping[str, object] | None = None,
) -> None:
    """Write ``data`` through a form over the ``null=True`` column ``value``, then read it back.

    ``stored`` is the update's row value (``None`` for a stored ``NULL``); a create ignores it.
    """
    model_class = _keyed_row_model("NullableValueRow", value=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _nullable_value_form(model_class, form_field, attrs),
            operation=operation,
            data={"title": "New", **data},
            stored=None if operation == "create" else {"value": stored},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", expected)]


#: ``(operation, data, stored)``: the inputs binding ``None`` under the field, over a row
#: holding a value (``"value"``) or ``NULL`` (``"null"``).
_NULL_BINDING_WRITES = [
    pytest.param("create", {"value": None}, "value", id="create-null"),
    pytest.param("update", {"value": None}, "value", id="update-null"),
    pytest.param("update", {"value": None}, "null", id="update-null-over-null"),
    pytest.param("update", {}, "null", id="update-omitted-over-null"),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "operation",
        "data",
        "stored",
        "expected",
    ),
    [
        *(pytest.param(*row.values, None, id=row.id) for row in _NULL_BINDING_WRITES),
        pytest.param("update", {"value": "sent"}, "null", "sent", id="update-value"),
        pytest.param("update", {}, "value", "kept", id="update-omitted-over-value"),
    ],
)
def test_modelform_null_a_text_column_form_field_cleans_to_a_non_empty_value_stores_null(
    operation: str,
    data: dict[str, object],
    stored: str,
    expected: str | None,
) -> None:
    """A text column's form field cleaning ``null`` to a value other than ``""`` stores ``NULL``.

    A ``CharField(empty_value="n/a")`` over a ``null=True`` ``TextField`` cleans the bound
    ``None`` to ``"n/a"``. Only Django's own empty value for a text column, ``""``, is
    kept, so an explicit ``null``, or an update omitting the field over ``NULL``, stores
    ``NULL``. A value sent is written and an update omitting the field over a stored value
    keeps it.
    """
    _assert_nullable_write(
        models.TextField(null=True, blank=True),
        forms.CharField(required=False, empty_value="n/a"),
        operation=operation,
        data=data,
        stored=None if stored == "null" else "kept",
        mode="sync",
        expected=expected,
    )


def _clean_value_to_true(_form: forms.BaseForm) -> bool:
    """A ``clean_value`` resolving the field to ``True`` whatever was sent."""
    return True


def _clean_value_to_false(_form: forms.BaseForm) -> bool:
    """A ``clean_value`` resolving the field to ``False``, the checkbox's cleaning of ``None``."""
    return False


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "data",
        "stored",
        "clean_value",
        "expected",
    ),
    [
        pytest.param({"value": None}, False, _clean_value_to_true, True, id="null"),
        pytest.param({}, None, _clean_value_to_true, True, id="omitted-over-null"),
        pytest.param({"value": None}, True, _clean_value_to_false, None, id="own-cleaning"),
    ],
)
def test_modelform_null_a_consumer_form_resolves_on_a_nullable_column(
    data: dict[str, object],
    stored: object,
    clean_value: Callable[[forms.BaseForm], bool],
    expected: object,
) -> None:
    """A ``clean_<field>`` value other than the field's own cleaning of ``None`` is written.

    A checkbox over a ``null=True`` boolean: ``True`` from ``clean_value`` is written for an
    explicit ``null`` and for an update omitting the field over ``NULL``. A hook answering
    ``False``, exactly what the checkbox cleans ``None`` to, cannot be told from the field's
    own cleaning, so the column stores ``NULL``.
    """
    _assert_nullable_write(
        models.BooleanField(null=True, blank=True),
        forms.BooleanField(required=False),
        operation="update",
        data=data,
        stored=stored,
        mode="sync",
        expected=expected,
        attrs={"clean_value": clean_value},
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["create", "update"])
def test_modelform_null_coerced_on_a_not_null_column_is_refused_before_a_filling_save(
    operation: str,
) -> None:
    """A checkbox's ``False`` for ``null`` on a ``null=False`` column is refused before ``save()``.

    The refusal runs before the save, so a model ``save()`` that would fill the column never
    runs: the column's ``null`` error, nothing created, the stored row (``title`` ``Old``)
    unchanged. Only a ``null=True`` column stores ``NULL`` in place of the checkbox's
    cleaning.
    """

    class NotNullFlagRow(models.Model):
        title: _Text = models.TextField()
        value: _Bool = models.BooleanField(default=False)

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            self.value = True
            call_forwarded(super().save, args, kwargs)

    model_class = NotNullFlagRow
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.BooleanField(required=False)),
            operation=operation,
            data={"title": "New", "value": None},
            stored=None if operation == "create" else {"value": True},
            mode="sync",
        )
        assert payload == {
            "result": None,
            "errors": [
                {
                    "field": "value",
                    "messages": ["This field cannot be null."],
                    "codes": ["null"],
                    "path": ["value"],
                },
            ],
        }
        rows = list(model_class._base_manager.values_list("title", "value"))
        assert rows == ([] if operation == "create" else [("Old", True)])


#: ``(column, form field, expected)``: a create omitting ``value`` over a ``null=True``
#: column: one with a ``default`` keeps Django's default handling (``construct_instance``
#: skips the column, a checkbox excepted, which writes its ``False``), one with only a
#: ``db_default`` stores the ``NULL`` Django's own form field cleans to.
_DEFAULT_SEVEN: models.Field[object, object] = models.IntegerField(
    null=True,
    blank=True,
    default=7,
)
_DEFAULT_TRUE: models.Field[object, object] = models.BooleanField(
    null=True,
    blank=True,
    default=True,
)
_DEFAULT_FALSE: models.Field[object, object] = models.BooleanField(
    null=True,
    blank=True,
    default=False,
)
_DB_DEFAULT_SEVEN: models.Field[object, object] = models.IntegerField(
    null=True,
    blank=True,
    db_default=7,
)
_CREATE_OMISSION_WRITES = [
    pytest.param(
        _DEFAULT_SEVEN,
        forms.CharField(required=False),
        7,
        id="default",
    ),
    pytest.param(
        _DEFAULT_TRUE,
        forms.BooleanField(required=False),
        False,
        id="checkbox-over-default",
    ),
    pytest.param(
        _DEFAULT_FALSE,
        forms.BooleanField(required=False),
        False,
        id="checkbox-over-default-false",
    ),
    pytest.param(
        _DB_DEFAULT_SEVEN,
        forms.CharField(required=False),
        None,
        id="db-default",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(("column", "form_field", "expected"), _CREATE_OMISSION_WRITES)
def test_modelform_create_omitting_a_nullable_column_with_a_default_keeps_djangos_answer(
    column: models.Field[object, object],
    form_field: forms.Field,
    expected: object,
    mode: str,
) -> None:
    """A create omitting a ``null=True`` column that has a default writes Django's answer.

    Only a column with no ``default`` reads the omission as the ``None`` it stores as
    ``NULL``: a ``default=7`` column keeps ``7`` (``construct_instance`` skips it), a
    checkbox over a ``default=True`` or ``default=False`` column writes the ``False``
    Django's checkbox exception writes, and a ``db_default`` column, which has no
    ``default``, stores ``NULL``, as Django's own form field does; sync and async.
    """
    _assert_nullable_write(
        column,
        form_field,
        operation="create",
        data={},
        stored=None,
        mode=mode,
        expected=expected,
    )


#: ``kind -> (column, form field, get_form_kwargs bind, value written)``: a multi-key
#: widget's field over a ``null=True`` column with no default, its parts bound by a hook.
_HOOK_BOUND_PARTS: dict[
    str,
    Callable[[], tuple[models.Field[object, object], forms.Field, str, object]],
] = {
    "split-datetime": lambda: (
        models.DateTimeField(null=True, blank=True),
        forms.SplitDateTimeField(required=False),
        "split-parts",
        forms.SplitDateTimeField().clean(["2026-01-02", "03:04:05"]),
    ),
    "select-date": lambda: (
        models.DateField(null=True, blank=True),
        forms.DateField(required=False, widget=forms.SelectDateWidget),
        "select-date-parts",
        datetime.date(2026, 1, 2),
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("kind", list(_HOOK_BOUND_PARTS))
def test_modelform_create_omitting_a_field_a_hook_binds_under_its_widget_parts_writes_it(
    kind: str,
    mode: str,
) -> None:
    """A value a hook binds under a multi-key widget's own keys is no omission.

    The input omits ``value`` and a ``get_form_kwargs`` binds only the part keys its widget
    reads (a ``SplitDateTimeWidget``'s ``value_0`` / ``value_1``, a ``SelectDateWidget``'s
    ``value_year`` / ``value_month`` / ``value_day``), nothing under ``value`` itself: the
    field cleans the parts to a value, which is written over the ``null=True`` column with
    no default, never replaced by ``NULL``; sync and async.
    """
    column, form_field, bind, written = _HOOK_BOUND_PARTS[kind]()
    model_class = _keyed_row_model("HookPartsRow", value=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", form_field),
            operation="create",
            data={"title": "New"},
            stored=None,
            mode=mode,
            bind=bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("bind", ["dict", "multivalue"])
@pytest.mark.parametrize("prefix", [None, "pfx"])
def test_modelform_null_under_a_select_date_widget_clears_a_column_with_a_default(
    operation: str,
    mode: str,
    bind: str,
    prefix: str | None,
) -> None:
    """A ``null`` sent to a ``SelectDateWidget`` field stores ``NULL``, never the default.

    The widget reads its date under ``value`` but looks for ``value_year``, ``value_month``
    and ``value_day`` alone to tell whether one was posted, and Django keeps a defaulted
    column whose field cleaned empty with nothing posted. The form also declares
    ``value_year``, the key of one of those parts, over a column of its own: the omitted
    sibling keeps its default on a create and its stored value on an update.
    """
    model_class = _keyed_row_model(
        "SelectDateRow",
        value=models.DateField(null=True, blank=True, default=datetime.date(2001, 1, 1)),
        value_year=models.IntegerField(null=True, blank=True, default=7),
    )
    columns = ("title", "value", "value_year")
    form_class = _keyed_row_form(
        model_class,
        "value",
        forms.DateField(required=False, widget=forms.SelectDateWidget),
        prefix=prefix,
        attrs={"Meta": type("Meta", (), {"model": model_class, "fields": columns})},
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation=operation,
            data={"title": "New", "value": None},
            stored={"value": datetime.date(2020, 2, 3), "value_year": 9},
            mode=mode,
            bind=bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        kept = 7 if operation == "create" else 9
        assert list(model_class._base_manager.values_list(*columns)) == [("New", None, kept)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("operation", "data"),
    [
        pytest.param("create", {}, id="create-omitted"),
        pytest.param("create", {"value": None}, id="create-null"),
        pytest.param("update", {}, id="update-omitted"),
        pytest.param("update", {"value": None}, id="update-null"),
    ],
)
@pytest.mark.parametrize("column_class", [models.IntegerField, models.DateField])
def test_modelform_empty_text_over_a_unique_column_never_reaches_its_uniqueness_query(
    column_class: type[models.Field[object, object]],
    operation: str,
    data: dict[str, object],
    mode: str,
) -> None:
    """A ``""`` a ``CharField`` cleans for no value is stored as ``NULL``, unique or not.

    The column stores no ``""``, so its uniqueness query would raise ``ValueError`` (an
    integer) or refuse the row with a form-wide error (a date).
    """
    model_class = _keyed_row_model(
        "UniqueBlankRow",
        value=column_class(null=True, blank=True, unique=True),
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.CharField(required=False)),
            operation=operation,
            data={"title": "New", **data},
            stored=None if operation == "create" else {"value": None},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", None)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_modelform_null_under_a_widget_two_fields_share_leaves_the_omitted_one_its_default(
    mode: str,
) -> None:
    """A ``null`` sent to one of two fields over one widget object clears that column alone.

    The form's ``__init__`` gives both fields one ``SelectDateWidget``: the create sends
    ``value`` a ``null`` and omits ``other``, whose column takes its default.
    """
    default = datetime.date(2001, 1, 1)
    model_class = _keyed_row_model(
        "SharedWidgetRow",
        value=models.DateField(null=True, blank=True, default=default),
        other=models.DateField(null=True, blank=True, default=default),
    )
    widget = forms.SelectDateWidget()

    def share_widget(self: forms.BaseForm, *args: object, **kwargs: object) -> None:
        _ = call_forwarded(forms.ModelForm[models.Model].__init__, (self, *args), kwargs)
        self.fields["value"].widget = self.fields["other"].widget = widget

    columns = ("title", "value", "other")
    form_class = _keyed_row_form(
        model_class,
        "value",
        forms.DateField(required=False),
        attrs={
            "__init__": share_widget,
            "Meta": type("Meta", (), {"model": model_class, "fields": columns}),
        },
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation="create",
            data={"title": "New", "value": None},
            stored=None,
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = list(model_class._base_manager.values_list(*columns))
        assert rows == [("New", None, default)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("sent", [None, "2022-03-04"])
@pytest.mark.parametrize("null", [True, False])
def test_modelform_create_sending_a_disabled_select_date_field_keeps_the_default(
    sent: str | None,
    mode: str,
    *,
    null: bool,
) -> None:
    """A create's ``disabled`` field reads nothing sent, so its column takes the default."""
    default = datetime.date(2001, 1, 1)
    model_class = _keyed_row_model(
        "DisabledDateRow",
        value=models.DateField(null=null, blank=True, default=default),
    )
    form_field = forms.DateField(required=False, disabled=True, widget=forms.SelectDateWidget)

    def no_initial(_self: forms.BaseForm, _field: forms.Field, _name: str) -> None:
        """An initial of the form's own: the model's default never reaches the disabled field."""

    form_class = _keyed_row_form(
        model_class,
        "value",
        form_field,
        attrs={"get_initial_for_field": no_initial},
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation="create",
            data={"title": "New", "value": sent},
            stored=None,
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("value", flat=True)) == [default]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_modelform_update_checks_an_omitted_column_with_a_default_as_stored(mode: str) -> None:
    """Uniqueness reads the ``NULL`` an omitted column stores, never the ``""`` its field cleans.

    Another row holds the ``""``: the update changes ``title`` alone, so the two rows never
    collide.
    """
    model_class = _keyed_row_model(
        "UniqueTextRow",
        value=models.TextField(null=True, blank=True, unique=True, default="default"),
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="Other", value="")
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.CharField(required=False)),
            operation="update",
            data={"title": "New"},
            stored={"value": None},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = model_class._base_manager.order_by("pk").values_list("title", "value")
        assert list(rows) == [("Other", ""), ("New", None)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("shape", "written"),
    [
        pytest.param("not-null-number", False, id="not-null-number"),
        pytest.param("nullable-date-as-text", False, id="nullable-date-as-text"),
        pytest.param("foreign-key-as-text", False, id="foreign-key-as-text"),
        pytest.param("nullable-date", True, id="nullable-date"),
        pytest.param("text", True, id="text"),
    ],
)
def test_modelform_empty_initial_over_a_default_is_written_only_where_the_column_holds_it(
    shape: str,
    mode: str,
    *,
    written: bool,
) -> None:
    """An omitted column whose form initial is empty keeps a value the empty one cannot replace.

    The update changes ``title`` alone. A ``None`` over a ``NOT NULL`` number, or the ``""`` a
    ``CharField`` cleans over a date or a foreign key, leaves the stored value; a ``None`` over
    a nullable date and a ``""`` over a text column are the consumer's and are written.
    """
    first, second = (library_models.Branch.objects.create(name=_uniq("Branch")) for _ in "ab")
    day, default_day = datetime.date(2020, 5, 5), datetime.date(2001, 1, 1)
    nullable_date: models.Field[object, object] = models.DateField(
        null=True,
        blank=True,
        default=default_day,
    )
    shapes: dict[str, tuple[models.Field[object, object], forms.Field, object, object]] = {
        "not-null-number": (
            models.IntegerField(blank=True, default=7),
            forms.IntegerField(required=False),
            5,
            None,
        ),
        "nullable-date-as-text": (
            nullable_date,
            forms.CharField(required=False),
            day,
            None,
        ),
        "foreign-key-as-text": (
            models.ForeignKey(
                library_models.Branch,
                on_delete=models.CASCADE,
                null=True,
                blank=True,
                default=saved_pk(first),
                related_name="+",
            ),
            forms.CharField(required=False),
            saved_pk(second),
            None,
        ),
        "nullable-date": (
            nullable_date,
            forms.DateField(required=False),
            day,
            None,
        ),
        "text": (
            models.TextField(blank=True, default="default"),
            forms.CharField(required=False),
            "held",
            "",
        ),
    }
    column, form_field, held, empty = shapes[shape]
    model_class = _keyed_row_model("EmptyInitialRow", value=column)

    def no_initial(_self: forms.BaseForm, _field: forms.Field, _name: str) -> None:
        """The consumer's own initial for every field: none."""

    form_class = _keyed_row_form(
        model_class,
        "value",
        form_field,
        attrs={"get_initial_for_field": no_initial},
    )
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation="update",
            data={"title": "New"},
            stored={column.attname: held},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = list(model_class._base_manager.values_list("title", column.attname))
        assert rows == [("New", empty if written else held)]


_FILLED_DATE = datetime.date(1992, 1, 1)


class _FilledDateRow(models.Model):
    title: _Text = models.TextField()
    value: _NullDate = models.DateField(
        null=True,
        blank=True,
        default=datetime.date(2001, 1, 1),
    )

    class Meta:
        managed = False
        app_label = "products"

    @override
    def clean(self) -> None:
        if self.value is None:
            self.value = _FILLED_DATE
        self.clean_fields()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("widget", [forms.DateInput, forms.SelectDateWidget])
def test_modelform_value_a_model_clean_sets_outlasts_its_own_clean_fields_call(
    widget: type[forms.Widget],
    mode: str,
) -> None:
    """A model ``clean()`` filling a sent ``null`` keeps its value when it runs ``clean_fields()``."""
    model_class = _FilledDateRow
    form_field = forms.DateField(required=False, widget=widget)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", form_field),
            operation="create",
            data={"title": "New", "value": None},
            stored=None,
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("value", flat=True)) == [_FILLED_DATE]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(("operation", "kept"), [("create", "default"), ("update", "held")])
def test_modelform_null_a_widget_reads_as_omitted_keeps_the_column(
    operation: str,
    kept: str,
    mode: str,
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

    model_class = _keyed_row_model(
        "BlankOmittedRow",
        value=models.TextField(null=True, blank=True, default="default"),
    )
    form_field = forms.CharField(required=False, widget=BlankIsOmitted)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", form_field),
            operation=operation,
            data={"title": "New", "value": None},
            stored=None if operation == "create" else {"value": "held"},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("value", flat=True)) == [kept]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("rule", "error"),
    [
        pytest.param(
            "unique-for-date",
            ("value", "Value must be unique for Day date.", "unique_for_date"),
            id="unique-for-date",
        ),
        pytest.param(
            "conditional-unique",
            ("__all__", "One untyped row per title.", "one_untyped"),
            id="conditional-unique",
        ),
        pytest.param("check", ("__all__", "A value is needed.", "needs_value"), id="check"),
    ],
)
def test_modelform_empty_text_is_checked_as_the_null_it_is_stored_as(
    rule: str,
    error: tuple[str, str, str],
    mode: str,
) -> None:
    """A ``""`` a ``CharField`` cleans over an integer column fails the checks ``NULL`` fails.

    Another row holds the same title and day and a ``NULL``. Each rule refuses a second one
    with its own message, and nothing is written.
    """
    day = datetime.date(2020, 5, 5)
    empty = models.Q(value__isnull=True)
    constraints: dict[str, list[models.BaseConstraint]] = {
        "unique-for-date": [],
        "conditional-unique": [
            models.UniqueConstraint(
                fields=["title"],
                condition=empty,
                name="one_untyped",
                violation_error_code="one_untyped",
                violation_error_message="One untyped row per title.",
            ),
        ],
        "check": [
            models.CheckConstraint(
                condition=~empty | models.Q(day__lt=day),
                name="needs_value",
                violation_error_code="needs_value",
                violation_error_message="A value is needed.",
            ),
        ],
    }
    model_class = _keyed_row_model(
        "CheckedBlankRow",
        constraints[rule],
        value=models.IntegerField(
            null=True,
            blank=True,
            unique_for_date="day" if rule == "unique-for-date" else None,
        ),
        day=models.DateField(default=day),
    )
    with model_tables(model_class):
        others = [] if rule == "check" else [model_class(title="New", value=None)]
        _ = model_class._base_manager.bulk_create(others)
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(
                model_class,
                "value",
                forms.CharField(required=False),
                attrs={
                    "Meta": type(
                        "Meta",
                        (),
                        {"model": model_class, "fields": ("title", "value", "day")},
                    ),
                },
            ),
            operation="create",
            data={"title": "New", "value": None, "day": day.isoformat()},
            stored=None,
            mode=mode,
        )
        assert json_at(payload, "result") is None
        (refusal,) = list_of(json_at(payload, "errors"))
        found = (
            json_at(refusal, "field"),
            json_at(refusal, "messages"),
            json_at(refusal, "codes"),
        )
        assert found == (error[0], [error[1]], [error[2]])
        assert model_class._base_manager.count() == len(others)


def _fill_empty_value(row: models.Model) -> None:
    # A model ``clean()`` that fills an empty ``value`` in.
    if read_attr(row, "value") in {None, ""}:
        vars(row)["value"] = 3


class _FilledValueRow(models.Model):
    title: _Text = models.TextField()
    value: _NullInt = models.IntegerField(null=True, blank=True)

    class Meta:
        managed = False
        app_label = "products"

    @override
    def clean(self) -> None:
        _fill_empty_value(self)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("operation", "data"),
    [
        pytest.param("create", {}, id="create-omitted"),
        pytest.param("create", {"value": None}, id="create-null"),
        pytest.param("update", {"value": None}, id="update-null"),
    ],
)
def test_modelform_null_a_model_clean_fills_on_a_nullable_column_writes_the_models_value(
    operation: str,
    data: dict[str, object],
    mode: str,
) -> None:
    """A model ``clean()`` filling a ``null=True`` column the form cleaned empty is written.

    A consumer ``CharField`` over the integer column cleans an explicit ``null`` or a
    create's omission to ``""``; the model ``clean()`` sets ``3``, which the instance holds
    in place of the form field's own cleaning, so it is the consumer's and is written, as
    the model flavor writes it, never replaced by ``NULL``.
    """
    model_class = _FilledValueRow
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.CharField(required=False)),
            operation=operation,
            data={"title": "New", **data},
            stored=None if operation == "create" else {"value": 5},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 3)]


def _nullable_array_column(
    shape: str,
) -> tuple[models.Field[object, object], forms.Field | None]:
    """The ``null=True`` ``ArrayField`` of ``shape`` and the form field declared over it.

    A ``SplitArrayField``, or a consumer ``CharField`` (``"char"``); ``None`` keeps the
    column's own ``SimpleArrayField``.
    """
    from django.contrib.postgres import fields as postgres_fields  # noqa: PLC0415 - needs the Postgres driver
    from django.contrib.postgres import forms as postgres_forms  # noqa: PLC0415 - needs the Postgres driver

    shapes: dict[str, Callable[[], tuple[models.Field[object, object], forms.Field | None]]] = {
        "simple": lambda: (
            postgres_fields.ArrayField(models.IntegerField(), null=True, blank=True),
            None,
        ),
        "split-drop-nulls": lambda: (
            postgres_fields.ArrayField(models.IntegerField(), null=True, blank=True),
            postgres_forms.SplitArrayField(
                forms.IntegerField(required=False),
                size=3,
                required=False,
                remove_trailing_nulls=True,
            ),
        ),
        "split-keep-nulls": lambda: (
            postgres_fields.ArrayField(
                models.IntegerField(null=True, blank=True),
                null=True,
                blank=True,
            ),
            postgres_forms.SplitArrayField(
                forms.IntegerField(required=False),
                size=3,
                required=False,
            ),
        ),
        "simple-default-none": lambda: (
            postgres_fields.ArrayField(
                models.IntegerField(),
                null=True,
                blank=True,
                default=None,
            ),
            None,
        ),
        "char": lambda: (
            postgres_fields.ArrayField(models.IntegerField(), null=True, blank=True),
            forms.CharField(required=False),
        ),
    }
    return shapes[shape]()


#: ``(case, operation, data, stored)``: the inputs binding ``None`` under an array column.
_NULL_ARRAY_BINDINGS: list[tuple[str, str, dict[str, object], list[int] | None]] = [
    (
        "create-null",
        "create",
        {"value": None},
        None,
    ),
    (
        "update-null",
        "update",
        {"value": None},
        [5, 6],
    ),
    (
        "update-null-over-null",
        "update",
        {"value": None},
        None,
    ),
    (
        "update-omitted-over-null",
        "update",
        {},
        None,
    ),
]

#: ``(shape, operation, data, stored, expected)`` over a ``null=True`` ``ArrayField``.
_NULLABLE_ARRAY_WRITES = [
    *(
        pytest.param(shape, operation, data, stored, None, id=f"{shape}-{case}")
        for shape in (
            "simple",
            "split-drop-nulls",
            "split-keep-nulls",
            "simple-default-none",
        )
        for case, operation, data, stored in _NULL_ARRAY_BINDINGS
    ),
    *(
        pytest.param(shape, "create", {}, None, None, id=f"{shape}-create-omitted")
        for shape in (
            "simple",
            "split-drop-nulls",
            "split-keep-nulls",
            "char",
        )
    ),
    pytest.param("simple", "update", {}, [5, 6], [5, 6], id="simple-omitted-over-list"),
    pytest.param("simple", "update", {"value": []}, None, [], id="simple-empty-list"),
    pytest.param(
        "split-drop-nulls",
        "update",
        {},
        [5, 6],
        [5, 6],
        id="split-drop-nulls-omitted-over-list",
    ),
    pytest.param(
        "split-drop-nulls",
        "update",
        {"value": []},
        None,
        [],
        id="split-drop-nulls-empty-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {"value": []},
        None,
        [None, None, None],
        id="split-keep-nulls-empty-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {},
        [5],
        [5],
        id="split-keep-nulls-omitted-over-short-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {},
        [],
        [],
        id="split-keep-nulls-omitted-over-empty-list",
    ),
]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "shape",
        "operation",
        "data",
        "stored",
        "expected",
    ),
    _NULLABLE_ARRAY_WRITES,
)
def test_modelform_null_on_a_nullable_array_column_stores_null(
    shape: str,
    operation: str,
    data: dict[str, object],
    stored: list[object] | None,
    expected: list[object] | None,
    mode: str,
) -> None:
    """A ``null=True`` ``ArrayField`` sent ``null``, or omitted, stores ``NULL``.

    ``SimpleArrayField`` cleans the bound ``None`` to ``[]``, ``SplitArrayField`` to ``[]``
    (``remove_trailing_nulls``) or ``size`` nulls, and a consumer ``CharField`` a create's
    omission to ``""``; the column keeps the ``NULL`` for an explicit ``null``, an update
    omitting the field over ``NULL`` and a create omitting it.
    An empty list sent is a value (``SplitArrayField`` keeping trailing nulls cleans it to
    ``size`` nulls, Django's own answer), and an update omitting the field over a list
    keeps the list, one shorter than ``size`` or empty included, even where the field keeps
    trailing nulls.
    """
    column, form_field = _nullable_array_column(shape)
    _assert_nullable_write(
        column,
        form_field,
        operation=operation,
        data=data,
        stored=stored,
        mode=mode,
        expected=expected,
    )


class _CleanedPrivateForm(forms.ModelForm[product_models.Item]):
    """``clean_is_private`` supplies ``True`` whatever the client sent."""

    class Meta:
        model = product_models.Item
        fields = ("name", "category", "is_private")

    def clean_is_private(self) -> bool:
        return True


class _DisabledPrivateForm(forms.ModelForm[product_models.Item]):
    """A ``disabled`` ``is_private``: the bound value is ignored for the field's initial."""

    is_private = forms.BooleanField(required=False, disabled=True)

    class Meta:
        model = product_models.Item
        fields = ("name", "category", "is_private")


class _UnwrittenPrivateForm(forms.ModelForm[product_models.Item]):
    """A declared ``is_private`` that ``Meta.fields`` leaves out of ``construct_instance``."""

    is_private = forms.BooleanField(required=False)

    class Meta:
        model = product_models.Item
        fields = ("name", "category")


class _ExcludedPrivateForm(forms.ModelForm[product_models.Item]):
    """A declared ``is_private`` that ``Meta.exclude`` leaves out of ``construct_instance``."""

    is_private = forms.BooleanField(required=False)

    class Meta:
        model = product_models.Item
        # ``Meta.exclude`` is the shape under test.
        exclude = ("is_private", "attachment")  # noqa: DJ006 - Meta.exclude is the shape under test


@pytest.mark.parametrize(
    ("shape", "stored", "written"),
    [
        pytest.param("clean_field", False, True, id="clean-field"),
        pytest.param("get_form_kwargs", False, True, id="get-form-kwargs"),
        pytest.param("disabled", False, False, id="disabled"),
        pytest.param("unwritten", True, True, id="unwritten"),
        pytest.param("excluded", True, True, id="excluded"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_modelform_null_the_consumer_form_resolves_is_written(
    shape: str,
    stored: object,
    written: object,
) -> None:
    """An explicit ``isPrivate: null`` the consumer's form resolves is no ``null`` error.

    Only the form field's own cleaning of the bound ``None`` is refused. A ``clean_is_private``
    supplying ``True``, a ``get_form_kwargs`` override binding ``True`` in place of the
    ``null``, a ``disabled`` field (the bound value ignored for the stored ``False``, the
    value its own cleaning of the ``null`` would give) and a declared field ``Meta.fields``
    or ``Meta.exclude`` leaves out of ``construct_instance`` each succeed, the row holding
    the value the form resolved.
    """
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    chosen_form = {
        "clean_field": _CleanedPrivateForm,
        "get_form_kwargs": _item_model_form(),
        "disabled": _DisabledPrivateForm,
        "unwritten": _UnwrittenPrivateForm,
        "excluded": _ExcludedPrivateForm,
    }[shape]

    # The ``category`` relation input needs the target's registered primary type.
    type(
        "CategoryT",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
            ),
        },
    )

    class ItemT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    class UpdateItem(DjangoModelFormMutation):
        class Meta:
            form_class = chosen_form
            operation = "update"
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
            bound = {**data, "is_private": True} if shape == "get_form_kwargs" else data
            return super().get_form_kwargs(info, data=bound, files=files, instance=instance)

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)

    finalize_django_types()
    assert UpdateItem._input_class is not None
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("Cat"),
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=stored,
        attachment="",
        name="Private",
        category=cat,
    )
    item.refresh_from_db()
    res = _schema(Mutation).execute_sync(
        f"mutation($id: ID!, $d: {UpdateItem._input_class.__name__}!){{ "
        "updateItem(id:$id, data:$d){ node{ id } errors{ field codes } } }",
        variable_values={"id": global_id_for(ItemT, saved_pk(item)), "d": {"isPrivate": None}},
    )
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["updateItem"]["errors"] == []
    item.refresh_from_db()
    assert item.is_private is written


class CommitNoteRow(models.Model):
    """A row Django keys, written through ``CommitOnlyNoteForm``."""

    note: _Text = models.TextField(blank=True, default="")

    class Meta:
        app_label = "products"
        managed = False
        db_table = "tests_forms_commit_note_row"


class KeyedCommitNoteRow(models.Model):
    """``CommitNoteRow`` keyed by the client's ``code`` instead."""

    code: _Text = models.TextField(primary_key=True)
    note: _Text = models.TextField(blank=True, default="")

    class Meta:
        app_label = "products"
        managed = False
        db_table = "tests_forms_keyed_commit_note_row"


#: The notes every ``commit=True`` save of a commit-only form recorded.
_COMMITTED_NOTES: list[str] = []


class CommitOnlyNoteForm(forms.ModelForm[CommitNoteRow]):
    """A ``ModelForm`` whose ``save()`` records the note only when it commits."""

    class Meta:
        model = CommitNoteRow
        fields = ("note",)

    @override
    def save(self, commit: bool = True) -> CommitNoteRow:
        row = super().save(commit=commit)
        if commit:
            _COMMITTED_NOTES.append(row.note)
        return row


class KeyedCommitOnlyNoteForm(forms.ModelForm[KeyedCommitNoteRow]):
    """``CommitOnlyNoteForm`` over the client-keyed ``KeyedCommitNoteRow``."""

    class Meta:
        model = KeyedCommitNoteRow
        fields = ("code", "note")

    @override
    def save(self, commit: bool = True) -> KeyedCommitNoteRow:
        row = super().save(commit=commit)
        if commit:
            _COMMITTED_NOTES.append(row.note)
        return row


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "form_class",
        "model_class",
        "data",
        "committed",
    ),
    [
        (
            CommitOnlyNoteForm,
            CommitNoteRow,
            {"note": "assigned"},
            ["assigned"],
        ),
        (
            KeyedCommitOnlyNoteForm,
            KeyedCommitNoteRow,
            {"code": "K1", "note": "keyed"},
            [],
        ),
    ],
    ids=["assigned_key", "client_key"],
)
def test_modelform_create_over_a_client_key_saves_through_commit_false(
    form_class: type[forms.ModelForm[models.Model]],
    model_class: type[models.Model],
    data: dict[str, object],
    committed: list[str],
) -> None:
    """A client-key create calls the form's ``save(commit=False)`` and saves the row itself.

    On a key Django assigns the create is one ``form.save()``, so an override's
    commit-only work runs. On a client-assigned key the package calls the form's
    ``save()`` with ``commit=False``, INSERTs the returned row and calls
    ``save_m2m()``, as Django's admin does, so that work does not run while the row
    is still written.
    """
    _COMMITTED_NOTES.clear()
    type(
        f"{model_class.__name__}T",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": "__all__", "primary": True})},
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
    with model_tables(model_class):
        res = _schema(Mutation).execute_sync(
            f"mutation($d: {create._input_class.__name__}!){{ createRow(data: $d){{ "
            "errors{ field messages codes } } }",
            variable_values={"d": data},
        )
        notes = list(model_class._base_manager.values_list("note", flat=True))

    assert res.errors is None, res.errors
    assert res.data == {"createRow": {"errors": []}}
    assert notes == [data["note"]]
    assert committed == _COMMITTED_NOTES


# ---------------------------------------------------------------------------
# The bound form's model-choice fields agree with the decode basis
# ---------------------------------------------------------------------------

#: The email that hides a patron from ``_register_hiding_patron_type``'s ``get_queryset``.
_HIDDEN_EMAIL = "hidden@example.test"

#: ``ModelChoiceField`` with its model parameter solved, for a typed ``require_instance``.
_MODEL_CHOICE_FIELD: type[forms.ModelChoiceField[models.Model]] = forms.ModelChoiceField

#: Applied to the bound form at the end of its ``__init__`` (or by a ``get_form`` override).
_Retune: TypeAlias = "Callable[[forms.BaseForm], None]"


def _register_hiding_patron_type() -> None:
    """Register a raw-pk ``Patron`` primary whose ``get_queryset`` hides ``_HIDDEN_EMAIL``."""

    class PatronT(DjangoType):
        class Meta:
            model = library_models.Patron
            fields = ("id", "name")
            primary = True

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: models.QuerySet[library_models.Patron],
            info: object,
        ) -> models.QuerySet[library_models.Patron]:
            return queryset.exclude(email=_HIDDEN_EMAIL)

    assert registry.get(library_models.Patron) is PatronT


def _model_choice(form: forms.BaseForm, name: str) -> forms.ModelChoiceField[models.Model]:
    """The bound form's model-choice field ``name``."""
    return require_instance(form.fields[name], _MODEL_CHOICE_FIELD)


def _set_key(name: str, key: str | None) -> _Retune:
    """A retune that sets the bound field ``name``'s ``to_field_name`` to ``key``."""

    def retune(form: forms.BaseForm) -> None:
        _model_choice(form, name).to_field_name = key

    return retune


def _set_queryset(name: str, queryset: models.QuerySet[models.Model]) -> _Retune:
    """A retune that assigns the bound field ``name`` the queryset ``queryset``."""

    def retune(form: forms.BaseForm) -> None:
        _model_choice(form, name).queryset = queryset

    return retune


def _loan_patron_form(
    *,
    class_key: str | None,
    retune: _Retune | None,
) -> type[forms.ModelForm[library_models.Loan]]:
    """A ``Loan`` ``ModelForm`` whose ``patron`` keys by ``class_key``, retuned in ``__init__``."""

    class LoanPatronForm(forms.ModelForm[library_models.Loan]):
        patron = forms.ModelChoiceField(
            queryset=library_models.Patron.objects.all(),
            to_field_name=class_key,
        )

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
            instance: library_models.Loan | None = None,
        ) -> None:
            super().__init__(data=data, files=files, instance=instance)
            if retune is not None:
                retune(self)

        class Meta:
            model = library_models.Loan
            fields = ("patron", "note")

    return LoanPatronForm


def _update_loan_schema(
    loan_form: type[forms.ModelForm[library_models.Loan]],
    *,
    get_form_retune: _Retune | None = None,
) -> tuple[strawberry.Schema, type[DjangoType]]:
    """An ``updateLoan`` schema over ``loan_form``; ``get_form_retune`` runs in ``get_form``."""
    _register_hiding_patron_type()

    class LoanT(DjangoType, relay.Node):
        class Meta:
            model = library_models.Loan
            fields = ("id", "note")
            primary = True

    class UpdateLoan(DjangoModelFormMutation):
        class Meta:
            form_class = loan_form
            operation = "update"
            permission_classes = [AllowAll]

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[library_models.Loan]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            if get_form_retune is not None:
                get_form_retune(form)
            return form

    @strawberry.type
    class Mutation:
        update_loan = DjangoMutationField(UpdateLoan)

    finalize_django_types()
    return _schema(Mutation), LoanT


def _loan_rows() -> tuple[library_models.Loan, library_models.Patron, library_models.Patron]:
    """A loan of a visible patron, and a patron ``_register_hiding_patron_type`` hides."""
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    shelf = library_models.Shelf.objects.create(code=_uniq("Sh"), branch=branch)
    book = library_models.Book.objects.create(title="Orig", shelf=shelf)
    visible = library_models.Patron.objects.create(name=_uniq("Pa"))
    hidden = library_models.Patron.objects.create(name=_uniq("Pa"), email=_HIDDEN_EMAIL)
    loan = library_models.Loan.objects.create(book=book, patron=visible, note="Orig")
    return loan, visible, hidden


#: A refusal probe: the schema, its document and variables, the expected message, and a
#: check that nothing was written.
_Probe: TypeAlias = "tuple[strawberry.Schema, str, dict[str, object], str, Callable[[], None]]"

_UPDATE_LOAN = (
    "mutation($id: ID!, $d: LoanPatronFormPartialInput!){ updateLoan(id:$id, data:$d){ "
    "node{ note } errors{ field } } }"
)
_KEY_ADVICE = (
    "The to_field_name get_form or the form's __init__ sets must name the column "
    "get_form_fields() declares."
)


def _loan_probe(
    *,
    class_key: str | None,
    init_retune: _Retune | None = None,
    get_form_retune: _Retune | None = None,
    send_patron: bool,
    bound_label: str,
    class_label: str,
) -> _Probe:
    """A ``Loan`` update whose bound ``patron`` would resolve the hidden patron.

    ``class_key`` names the key the decode binds (the class-level field's); the hidden
    patron carries the visible one's key under the column the bound field reads instead.
    """
    schema, loan_type = _update_loan_schema(
        _loan_patron_form(class_key=class_key, retune=init_retune),
        get_form_retune=get_form_retune,
    )
    loan, visible, hidden = _loan_rows()
    if class_key is None:
        hidden.name = str(saved_pk(visible))
        hidden.save(update_fields=["name"])
    else:
        visible.name = str(saved_pk(hidden))
        visible.save(update_fields=["name"])
    data: dict[str, object] = {"note": "Changed"}
    if send_patron:
        data["patronId"] = saved_pk(visible)

    def unchanged() -> None:
        loan.refresh_from_db()
        assert (saved_pk(loan.patron), loan.note) == (saved_pk(visible), "Orig")

    message = (
        f"UpdateLoan: the bound form's field 'patron' resolves its choice by {bound_label}, "
        f"but the input binds Patron rows by {class_label}. {_KEY_ADVICE}"
    )
    variables: dict[str, object] = {"id": global_id_for(loan_type, saved_pk(loan)), "d": data}
    return schema, _UPDATE_LOAN, variables, message, unchanged


def _init_sets_key() -> _Probe:
    return _loan_probe(
        class_key=None,
        init_retune=_set_key("patron", "name"),
        send_patron=True,
        bound_label="'name'",
        class_label="its primary key",
    )


def _init_clears_key() -> _Probe:
    return _loan_probe(
        class_key="name",
        init_retune=_set_key("patron", None),
        send_patron=True,
        bound_label="its primary key",
        class_label="'name'",
    )


def _get_form_sets_key() -> _Probe:
    return _loan_probe(
        class_key=None,
        get_form_retune=_set_key("patron", "name"),
        send_patron=True,
        bound_label="'name'",
        class_label="its primary key",
    )


def _omitted_relation_init_sets_key() -> _Probe:
    return _loan_probe(
        class_key=None,
        init_retune=_set_key("patron", "name"),
        send_patron=False,
        bound_label="'name'",
        class_label="its primary key",
    )


def _init_sets_unknown_key() -> _Probe:
    return _loan_probe(
        class_key=None,
        init_retune=_set_key("patron", "nickname"),
        send_patron=True,
        bound_label="a name that is no field of its model",
        class_label="its primary key",
    )


_UPDATE_BOOK_GENRES = (
    "mutation($id: ID!, $d: BookGenresFormPartialInput!){ updateBook(id:$id, data:$d){ "
    "node{ title } errors{ field } } }"
)


def _m2m_init_sets_key() -> _Probe:
    """A ``Book`` update whose bound ``genres`` would link a genre the type hides."""

    class GenreT(DjangoType):
        class Meta:
            model = library_models.Genre
            fields = ("id", "name")
            primary = True

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: models.QuerySet[library_models.Genre],
            info: object,
        ) -> models.QuerySet[library_models.Genre]:
            return queryset.exclude(name__regex=r"^\d+$")

    class BookT(DjangoType, relay.Node):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")
            primary = True

    retune = _set_key("genres", "name")

    class BookGenresForm(forms.ModelForm[library_models.Book]):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
            instance: library_models.Book | None = None,
        ) -> None:
            super().__init__(data=data, files=files, instance=instance)
            retune(self)

        class Meta:
            model = library_models.Book
            fields = ("title", "genres")

    class UpdateBook(DjangoModelFormMutation):
        class Meta:
            form_class = BookGenresForm
            operation = "update"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        update_book = DjangoMutationField(UpdateBook)

    finalize_django_types()
    assert registry.get(library_models.Genre) is GenreT
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    shelf = library_models.Shelf.objects.create(code=_uniq("Sh"), branch=branch)
    book = library_models.Book.objects.create(title="Orig", shelf=shelf)
    visible = library_models.Genre.objects.create(name=_uniq("G"))
    library_models.Genre.objects.create(name=str(saved_pk(visible)))

    def unchanged() -> None:
        book.refresh_from_db()
        assert (book.title, list(book.genres.all())) == ("Orig", [])

    message = (
        "UpdateBook: the bound form's field 'genres' resolves its choice by 'name', but the "
        f"input binds Genre rows by its primary key. {_KEY_ADVICE}"
    )
    return (
        _schema(Mutation),
        _UPDATE_BOOK_GENRES,
        {
            "id": global_id_for(BookT, saved_pk(book)),
            "d": {"title": "Changed", "genres": [saved_pk(visible)]},
        },
        message,
        unchanged,
    )


def _plain_init_swaps_model() -> _Probe:
    """A plain form whose bound ``patron`` would hand ``perform_mutate`` a ``Branch``."""
    _register_hiding_patron_type()
    picked: list[object] = []
    retune = _set_queryset("patron", library_models.Branch.objects.all())

    class PickPatronForm(forms.Form):
        patron = forms.ModelChoiceField(queryset=library_models.Patron.objects.all())

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
        ) -> None:
            super().__init__(data=data, files=files)
            retune(self)

    class PickPatron(DjangoFormMutation):
        class Meta:
            form_class = PickPatronForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            picked.append(dict_of(form.cleaned_data)["patron"])

    @strawberry.type
    class Mutation:
        pick_patron = DjangoMutationField(PickPatron)

    finalize_django_types()
    visible = library_models.Patron.objects.create(name=_uniq("Pa"))
    library_models.Branch.objects.create(pk=saved_pk(visible), name=_uniq("Br"))

    def unchanged() -> None:
        assert picked == []

    message = (
        "PickPatron: the bound form's field 'patron' looks its choice up among Branch rows, "
        "but the input decodes 'patron' ids against Patron. The queryset get_form or the "
        "form's __init__ assigns must be over the model get_form_fields() declares."
    )
    return (
        _schema(Mutation),
        "mutation($d: PickPatronFormInput!){ pickPatron(data:$d){ ok } }",
        {"d": {"patronId": saved_pk(visible)}},
        message,
        unchanged,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "probe",
    [
        _init_sets_key,
        _init_clears_key,
        _get_form_sets_key,
        _omitted_relation_init_sets_key,
        _init_sets_unknown_key,
        _m2m_init_sets_key,
        _plain_init_swaps_model,
    ],
    ids=[
        "init-sets-key",
        "init-clears-key",
        "get-form-sets-key",
        "omitted-relation",
        "unknown-key",
        "many-to-many",
        "plain-form-other-model",
    ],
)
def test_bound_choice_disagreeing_with_the_decode_is_refused_before_validation(
    probe: Callable[[], _Probe],
) -> None:
    """A bound model-choice field over another model or key column refuses the request.

    The decode resolves the visible row and binds the key the class-level field reads off
    it; a bound field rebuilt by ``__init__`` or ``get_form`` would look that key up under
    another column (the hidden patron or genre carries it there) or in another model's
    rows. The request is the fail-closed ``ConfigurationError`` and nothing is written,
    whether the relation is provided, omitted from an update (cleaned from the stored
    key), single or many-to-many.
    """
    schema, document, variables, message, unchanged = probe()
    res = schema.execute_sync(document, variable_values=variables)
    assert res.errors is not None
    assert [error.message for error in res.errors] == [message]
    unchanged()


def _plain_pick_schema(
    field: forms.ModelChoiceField[models.Model],
    retune: _Retune,
) -> tuple[strawberry.Schema, list[object]]:
    """A plain form declaring ``field`` as ``pick``, retuned in ``__init__``, and its picks."""
    picked: list[object] = []

    class PickForm(forms.Form):
        pick = field

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
        ) -> None:
            super().__init__(data=data, files=files)
            retune(self)

    class Pick(DjangoFormMutation):
        class Meta:
            form_class = PickForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            picked.append(dict_of(form.cleaned_data)["pick"])

    @strawberry.type
    class Mutation:
        pick = DjangoMutationField(Pick)

    finalize_django_types()
    return _schema(Mutation), picked


#: An admitted pick: the schema, the rows its ``perform_mutate`` picked, the id to send,
#: and the row that id names.
_PickBuild: TypeAlias = "tuple[strawberry.Schema, list[object], object, models.Model]"


def _pick_patron_queried_again() -> _PickBuild:
    """``__init__`` reassigns the queryset over the same model: the request-scoped idiom."""
    _register_hiding_patron_type()
    schema, picked = _plain_pick_schema(
        forms.ModelChoiceField(queryset=library_models.Patron.objects.all()),
        _set_queryset("pick", library_models.Patron.objects.exclude(email=_HIDDEN_EMAIL)),
    )
    patron = library_models.Patron.objects.create(name=_uniq("Pa"))
    return schema, picked, saved_pk(patron), patron


def _pick_patron_by_pk_spelling(
    key: str,
) -> Callable[[], _PickBuild]:
    """``__init__`` respells the pk key of a pk-keyed field as ``key``."""

    def build() -> _PickBuild:
        _register_hiding_patron_type()
        schema, picked = _plain_pick_schema(
            forms.ModelChoiceField(queryset=library_models.Patron.objects.all()),
            _set_key("pick", key),
        )
        patron = library_models.Patron.objects.create(name=_uniq("Pa"))
        return schema, picked, saved_pk(patron), patron

    return build


def _pick_card_by_attname() -> _PickBuild:
    """``__init__`` respells a ``patron`` key as its attname ``patron_id``: one column."""

    class CardT(DjangoType):
        class Meta:
            model = library_models.MembershipCard
            fields = ("id", "barcode")
            primary = True

    schema, picked = _plain_pick_schema(
        forms.ModelChoiceField(
            queryset=library_models.MembershipCard.objects.all(),
            to_field_name="patron",
        ),
        _set_key("pick", "patron_id"),
    )
    assert registry.get(library_models.MembershipCard) is CardT
    patron = library_models.Patron.objects.create(name=_uniq("Pa"))
    card = library_models.MembershipCard.objects.create(patron=patron, barcode=_uniq("Bc"))
    return schema, picked, saved_pk(card), card


def _pick_branch_from_a_proxy() -> _PickBuild:
    """``__init__`` looks the name-keyed branch up among ``ProxyBranch`` rows, a subclass."""

    class BranchT(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")
            primary = True

    schema, picked = _plain_pick_schema(
        forms.ModelChoiceField(queryset=library_models.Branch.objects.all(), to_field_name="name"),
        _set_queryset("pick", library_models.ProxyBranch.objects.all()),
    )
    assert registry.get(library_models.Branch) is BranchT
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    return schema, picked, saved_pk(branch), branch


def _pick_venue_from_a_child_table() -> _PickBuild:
    """``__init__`` looks a pk-keyed venue up among ``LendingDesk`` rows, a multi-table child.

    The child's primary key is its parent link, a different field from the venue's ``id``
    holding the same value, so both read as the one primary key.
    """

    class VenueT(DjangoType):
        class Meta:
            model = library_models.Venue
            fields = ("id", "name")
            primary = True

    schema, picked = _plain_pick_schema(
        forms.ModelChoiceField(queryset=library_models.Venue.objects.all()),
        _set_queryset("pick", library_models.LendingDesk.objects.all()),
    )
    assert registry.get(library_models.Venue) is VenueT
    desk = library_models.LendingDesk.objects.create(name=_uniq("Desk"))
    return schema, picked, saved_pk(desk), desk


@pytest.mark.django_db
@pytest.mark.parametrize(
    "build",
    [
        _pick_patron_queried_again,
        _pick_patron_by_pk_spelling("pk"),
        _pick_patron_by_pk_spelling("id"),
        _pick_card_by_attname,
        _pick_branch_from_a_proxy,
        _pick_venue_from_a_child_table,
    ],
    ids=[
        "same-model-queryset",
        "pk-as-pk",
        "pk-as-id",
        "attname",
        "proxy-queryset",
        "multi-table-child-queryset",
    ],
)
def test_bound_choice_agreeing_with_the_decode_links_the_decoded_row(
    build: Callable[[], _PickBuild],
) -> None:
    """A bound field over the target (or a subclass) and the same key column binds as decoded.

    A reassigned queryset over the same model, any spelling of the primary key, a column's
    name or attname, and a subclass of the target (a proxy, or a multi-table child whose
    primary key is its parent link) all resolve the row the decode admitted.
    """
    schema, picked, pk, row = build()
    res = schema.execute_sync(
        "mutation($d: PickFormInput!){ pick(data:$d){ ok errors{ field } } }",
        variable_values={"d": {"pickId": pk}},
    )
    assert res.errors is None, res.errors
    assert res.data == {"pick": {"ok": True, "errors": []}}
    assert [pk_of(require_instance(choice, models.Model)) for choice in picked] == [pk_of(row)]


@pytest.mark.django_db
def test_queryset_less_bound_choice_is_left_to_the_form() -> None:
    """A bound model-choice field with no queryset looks nothing up, so the form decides.

    ``get_form`` clears the bound ``patron`` field's queryset: the agreement check has no
    model to compare, and the form's own validation refuses the cleared relation as
    required, with nothing written.
    """

    def clear_queryset(form: forms.BaseForm) -> None:
        patron = form.fields["patron"]
        assert isinstance(patron, forms.ModelChoiceField)
        patron.queryset = None

    schema, loan_type = _update_loan_schema(
        _loan_patron_form(class_key=None, retune=None),
        get_form_retune=clear_queryset,
    )
    loan, visible, _hidden = _loan_rows()
    res = schema.execute_sync(
        _UPDATE_LOAN,
        variable_values={"id": global_id_for(loan_type, saved_pk(loan)), "d": {"patronId": None}},
    )
    assert res.errors is None, res.errors
    assert res.data == {"updateLoan": {"node": None, "errors": [{"field": "patronId"}]}}
    loan.refresh_from_db()
    assert saved_pk(loan.patron) == saved_pk(visible)


# ---------------------------------------------------------------------------
# A class-level model-choice field over a model its relation column never names
# ---------------------------------------------------------------------------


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
    A model-choice field over a scalar column is left to the kind refusal.
    """
    message = declare()
    with pytest.raises(ConfigurationError) as raised:
        finalize_django_types()
    assert str(raised.value) == message


#: An admitted write: the schema, the ``write`` mutation's inline ``data`` literal, and a
#: check that the row it wrote links the decoded target.
_AdmittedWrite: TypeAlias = "tuple[strawberry.Schema, str, Callable[[], None]]"


def _write_schema(mutation: type[DjangoModelFormMutation]) -> strawberry.Schema:
    """A probe schema exposing ``mutation`` as ``write``, after ``finalize_django_types()``."""

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    finalize_django_types()
    return _schema(Mutation)


def _ticket_write(write: type[DjangoModelFormMutation], target: models.Model) -> _AdmittedWrite:
    """A ``RepairTicket`` create linking ``target``, the venue the decode admits."""
    code = _uniq("Rt")

    def linked() -> None:
        ticket = library_models.RepairTicket.objects.get(code=code)
        assert pk_of(ticket.venue) == pk_of(target)

    return _write_schema(write), f'{{code: "{code}", venueId: {pk_of(target)}}}', linked


def _admit_same_model() -> _AdmittedWrite:
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    field = forms.ModelChoiceField(queryset=library_models.Venue.objects.all())
    write = _declare_write(_relation_form(library_models.RepairTicket, "venue", field, "code"))
    return _ticket_write(write, library_models.Venue.objects.create(name=_uniq("Ve")))


def _admit_multi_table_child() -> _AdmittedWrite:
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    field = forms.ModelChoiceField(queryset=library_models.LendingDesk.objects.all())
    write = _declare_write(_relation_form(library_models.RepairTicket, "venue", field, "code"))
    return _ticket_write(write, library_models.LendingDesk.objects.create(name=_uniq("Desk")))


def _admit_proxy() -> _AdmittedWrite:
    _register_primaries(library_models.Shelf, library_models.Branch)
    field = forms.ModelChoiceField(queryset=library_models.ProxyBranch.objects.all())
    write = _declare_write(_relation_form(library_models.Shelf, "branch", field, "code"))
    branch = library_models.Branch.objects.create(name=_uniq("Br"))
    code = _uniq("Sh")

    def linked() -> None:
        assert pk_of(library_models.Shelf.objects.get(code=code).branch) == pk_of(branch)

    return _write_schema(write), f'{{code: "{code}", branchId: {pk_of(branch)}}}', linked


def _admit_init_assigned_queryset() -> _AdmittedWrite:
    """The class-level queryset is over ``Patron``; ``__init__`` assigns one over ``Venue``."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)

    class RepairTicketForm(forms.ModelForm[models.Model]):
        venue = _venue_choice()

        class Meta:
            model = library_models.RepairTicket
            fields = ("code", "venue")

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            files: _FilesT | None = None,
            instance: models.Model | None = None,
        ) -> None:
            super().__init__(data=data, files=files, instance=instance)
            _set_queryset("venue", library_models.Venue.objects.all())(self)

    write = _declare_write(RepairTicketForm)
    return _ticket_write(write, library_models.Venue.objects.create(name=_uniq("Ve")))


def _admit_order_fields_assigned_queryset() -> _AdmittedWrite:
    """``order_fields``, which Django's ``__init__`` calls, assigns the ``Venue`` queryset."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)

    class RepairTicketForm(forms.ModelForm[models.Model]):
        venue = _venue_choice()

        class Meta:
            model = library_models.RepairTicket
            fields = ("code", "venue")

        @override
        def order_fields(self, field_order: Iterable[str] | None) -> None:
            super().order_fields(field_order)
            _set_queryset("venue", library_models.Venue.objects.all())(self)

    write = _declare_write(RepairTicketForm)
    return _ticket_write(write, library_models.Venue.objects.create(name=_uniq("Ve")))


def _admit_get_form_assigned_queryset() -> _AdmittedWrite:
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    ticket_form = _relation_form(library_models.RepairTicket, "venue", _venue_choice(), "code")
    write = _declare_rebuilding_write(ticket_form)
    return _ticket_write(write, library_models.Venue.objects.create(name=_uniq("Ve")))


def _admit_hook_basis_over_another_model() -> _AdmittedWrite:
    """``get_form_fields`` returns a ``Patron`` field; the form binds its own ``Venue`` field."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    venue_field = forms.ModelChoiceField(queryset=library_models.Venue.objects.all())
    ticket_form = _relation_form(library_models.RepairTicket, "venue", venue_field, "code")

    class Write(DjangoModelFormMutation):
        class Meta:
            form_class = ticket_form
            operation = "create"
            permission_classes = [AllowAll]

        @classmethod
        @override
        def get_form_fields(cls) -> dict[str, forms.Field]:
            return {"code": forms.CharField(), "venue": _venue_choice()}

    return _ticket_write(Write, library_models.Venue.objects.create(name=_uniq("Ve")))


def _admit_create_narrowing_out_the_field() -> _AdmittedWrite:
    """A create whose ``Meta.fields`` leaves the optional field out never binds it."""
    _register_primaries(library_models.Venue, library_models.RepairTicket)
    write = _declare_write(_lead_ticket_form(), fields=("name",))
    name = _uniq("Ve")

    def linked() -> None:
        assert library_models.Venue.objects.get(name=name).lead_ticket is None

    return _write_schema(write), f'{{name: "{name}"}}', linked


def _admit_create_omitting_an_optional_field() -> _AdmittedWrite:
    """A create may omit an optional field, and then never binds it."""
    _register_primaries(library_models.Venue, library_models.RepairTicket)
    write = _declare_write(_lead_ticket_form())
    name = _uniq("Ve")

    def linked() -> None:
        assert library_models.Venue.objects.get(name=name).lead_ticket is None

    return _write_schema(write), f'{{name: "{name}"}}', linked


def _admit_create_omitting_an_optional_many_to_many() -> _AdmittedWrite:
    """An optional many-to-many field a create omits is never bound either."""
    _register_primaries(library_models.VenueSponsor, library_models.Venue)
    field = forms.ModelMultipleChoiceField(
        queryset=library_models.Patron.objects.all(),
        required=False,
    )
    write = _declare_write(_relation_form(library_models.VenueSponsor, "venues", field, "name"))
    name = _uniq("Sp")

    def linked() -> None:
        assert not library_models.VenueSponsor.objects.get(name=name).venues.exists()

    return _write_schema(write), f'{{name: "{name}"}}', linked


@pytest.mark.django_db
@pytest.mark.parametrize(
    "build",
    [
        _admit_same_model,
        _admit_multi_table_child,
        _admit_proxy,
        _admit_init_assigned_queryset,
        _admit_order_fields_assigned_queryset,
        _admit_get_form_assigned_queryset,
        _admit_hook_basis_over_another_model,
        _admit_create_narrowing_out_the_field,
        _admit_create_omitting_an_optional_field,
        _admit_create_omitting_an_optional_many_to_many,
    ],
    ids=[
        "same-model",
        "multi-table-child",
        "proxy",
        "init-assigns-the-target-queryset",
        "order-fields-assigns-the-target-queryset",
        "get-form-assigns-the-target-queryset",
        "get-form-fields-basis-over-another-model",
        "create-narrows-the-field-out",
        "create-omits-an-optional-field",
        "create-omits-an-optional-many-to-many",
    ],
)
def test_class_choice_the_bound_form_agrees_with_builds_and_writes(
    build: Callable[[], _AdmittedWrite],
) -> None:
    """A field the bound form looks up among the target's rows builds, and the write links it.

    The class-level queryset over the target, a multi-table child or a proxy of it; one over
    another model that the form's ``__init__``, its ``order_fields`` or the mutation's
    ``get_form`` replaces before the request reads it; a ``get_form_fields`` basis over
    another model while the form binds its own class-level field; and a create that never
    binds the field, because its ``Meta.fields`` leaves it out or because the field is
    optional and the create omits it.
    """
    schema, data, linked = build()
    res = schema.execute_sync(f"mutation {{ write(data: {data}) {{ errors {{ field }} }} }}")
    assert res.errors is None, res.errors
    assert res.data == {"write": {"errors": []}}
    linked()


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


@pytest.mark.django_db
def test_optional_class_choice_sent_by_a_create_is_refused_at_request() -> None:
    """An optional create field over another model builds, and a create sending it is refused.

    The build cannot know a create will send the optional field, so the request-time check
    refuses the create that does, before ``is_valid()`` and with nothing written.
    """
    _register_primaries(library_models.Venue, library_models.RepairTicket)
    schema = _write_schema(_declare_write(_lead_ticket_form()))
    venue = library_models.Venue.objects.create(name=_uniq("Ve"))
    ticket = library_models.RepairTicket.objects.create(code=_uniq("Rt"), venue=venue)
    name = _uniq("Ve")
    res = schema.execute_sync(
        f'mutation {{ write(data: {{name: "{name}", leadTicketId: {pk_of(ticket)}}}) '
        "{ errors { field } } }",
    )
    assert res.errors is not None
    message = (
        "Write: the bound form's field 'lead_ticket' looks its choice up among Patron rows, "
        "but the input decodes 'lead_ticket' ids against RepairTicket. The queryset get_form "
        "or the form's __init__ assigns must be over the model get_form_fields() declares."
    )
    assert [error.message for error in res.errors] == [message]
    assert not library_models.Venue.objects.filter(name=name).exists()


# ---------------------------------------------------------------------------
# A form field whose widget reads other keys than its name (``_bind_under_form_keys``)
# ---------------------------------------------------------------------------


def _keyed_row_model(
    name: str,
    constraints: Sequence[models.BaseConstraint] = (),
    **columns: models.Field[object, object],
) -> type[models.Model]:
    """A synthetic unmanaged model: a ``title`` beside ``columns``, under ``constraints``."""
    meta = {"app_label": "products", "managed": False, "constraints": list(constraints)}
    return type(
        name,
        (models.Model,),
        {
            "__module__": __name__,
            "title": models.TextField(),
            "Meta": type("Meta", (), meta),
            **columns,
        },
    )


def _keyed_row_form(
    model_class: type[models.Model],
    name: str,
    form_field: forms.Field,
    *,
    prefix: str | None = None,
    attrs: Mapping[str, object] | None = None,
) -> type[forms.BaseForm]:
    """A ``ModelForm`` over ``title`` and the column ``name``, declaring ``form_field`` for it."""
    return type(
        "KeyedRowForm",
        (forms.ModelForm,),
        {
            name: form_field,
            "prefix": prefix,
            "Meta": type("Meta", (), {"model": model_class, "fields": ("title", name)}),
            **(attrs or {}),
        },
    )


def _prefixed_copy(data: dict[str, object]) -> dict[str, object]:
    """Key ``data`` as the form prefix ``pfx`` reads a one-key field: ``pfx-<name>``."""
    return {f"pfx-{name}": value for name, value in data.items()}


#: The data a ``get_form_kwargs`` hook binds, by the name ``_keyed_row_schema`` takes:
#: ``multivalue`` a ``MultiValueDict`` holding each value as its one entry; ``doseq`` the
#: ``QueryDict`` a query string spelling each list as repeated keys parses to (a list per
#: key, as text); ``prefixed-copy`` the hook's own ``pfx-<name>`` copy (a form prefixed
#: ``pfx`` keeps it as bound), as a ``dict`` or a ``MultiValueDict``; ``blank-value`` a copy
#: binding ``""`` under ``value``; ``drop-value`` a copy without the ``value`` key;
#: ``split-parts`` / ``select-date-parts`` a copy binding only the part keys a
#: ``SplitDateTimeWidget`` / ``SelectDateWidget`` reads for ``value``.
_BOUND_DATA: dict[str, Callable[[dict[str, object]], Mapping[str, object]]] = {
    "multivalue": lambda data: MultiValueDict({name: [value] for name, value in data.items()}),
    "doseq": lambda data: QueryDict(urlencode(data, doseq=True)),
    "prefixed-copy": _prefixed_copy,
    "prefixed-copy-multivalue": lambda data: MultiValueDict(
        {name: [value] for name, value in _prefixed_copy(data).items()},
    ),
    "blank-value": lambda data: {**data, "value": ""},
    "split-parts": lambda data: {**data, "value_0": "2026-01-02", "value_1": "03:04:05"},
    "select-date-parts": lambda data: {
        **data,
        "value_year": "2026",
        "value_month": "1",
        "value_day": "2",
    },
    "drop-value": lambda data: {name: value for name, value in data.items() if name != "value"},
}


def _keyed_row_schema(
    form_class: type[forms.BaseForm],
    model_class: type[models.Model],
    *,
    bind: str = "dict",
) -> tuple[strawberry.Schema, str, str]:
    """A non-Relay primary + create / update mutations over ``form_class``, with the input names.

    ``bind`` names the data each mutation's ``get_form_kwargs`` binds (``_BOUND_DATA``):
    ``"dict"`` the package's own mapping, any other a shape a consumer hook binds.
    """
    type(
        "KeyedRowT",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": ("id", "title")})},
    )

    def get_form_kwargs(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> dict[str, object]:
        kwargs = DjangoModelFormMutation.get_form_kwargs(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        kwargs["data"] = _BOUND_DATA[bind](data)
        return kwargs

    hooks: dict[str, object] = {"get_form_kwargs": get_form_kwargs} if bind != "dict" else {}

    def meta(operation: str) -> type:
        attrs: dict[str, object] = {
            "form_class": form_class,
            "operation": operation,
            "permission_classes": [],
        }
        return type("Meta", (), attrs)

    create = type("CreateRow", (DjangoModelFormMutation,), {"Meta": meta("create"), **hooks})
    update = type("UpdateRow", (DjangoModelFormMutation,), {"Meta": meta("update"), **hooks})

    @strawberry.type
    class Mutation:
        create_row = DjangoMutationField(create)
        update_row = DjangoMutationField(update)

    finalize_django_types()
    names = [
        require_instance(mutation._input_class, type).__name__ for mutation in (create, update)
    ]
    return _schema(Mutation), names[0], names[1]


def _write_keyed_row(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    *,
    operation: str,
    data: dict[str, object],
    stored: Mapping[str, object] | None,
    mode: str,
    bind: str = "dict",
) -> object:
    """Run ``operation`` (``create`` or ``update`` over a row holding ``stored``); its payload."""
    schema, create_input, update_input = _keyed_row_schema(form_class, model_class, bind=bind)
    selection = "{ result{ title } errors{ field messages codes path } }"
    if operation == "create":
        query = f"mutation($d: {create_input}!){{ createRow(data:$d){selection} }}"
        res = _execute_in_mode(schema, query, {"d": data}, mode=mode)
        root = "createRow"
    else:
        row = model_class._base_manager.create(title="Old", **dict(stored or {}))
        query = (
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){selection} }}"
        )
        res = _execute_in_mode(schema, query, {"id": str(saved_pk(row)), "d": data}, mode=mode)
        root = "updateRow"
    assert res.errors is None, res.errors
    return json_at(res.data, root)


def _array_column_and_field(shape: str) -> tuple[models.Field[object, object], forms.Field]:
    """The ``ArrayField`` column and the ``SplitArrayField`` (``size`` 3) of ``shape``."""
    from django.contrib.postgres import fields as postgres_fields  # noqa: PLC0415 - needs the Postgres driver
    from django.contrib.postgres import forms as postgres_forms  # noqa: PLC0415 - needs the Postgres driver

    shapes: dict[str, Callable[[], tuple[models.Field[object, object], forms.Field]]] = {
        "text-required-keep-nulls": lambda: (
            postgres_fields.ArrayField(models.TextField()),
            postgres_forms.SplitArrayField(forms.CharField(), size=3),
        ),
        "text-optional-drop-nulls": lambda: (
            postgres_fields.ArrayField(models.TextField(), blank=True),
            postgres_forms.SplitArrayField(
                forms.CharField(),
                size=3,
                required=False,
                remove_trailing_nulls=True,
            ),
        ),
        "integer-required-drop-nulls": lambda: (
            postgres_fields.ArrayField(models.IntegerField()),
            postgres_forms.SplitArrayField(
                forms.IntegerField(),
                size=3,
                remove_trailing_nulls=True,
            ),
        ),
        "integer-nullable-elements": lambda: (
            postgres_fields.ArrayField(models.IntegerField(null=True, blank=True)),
            postgres_forms.SplitArrayField(forms.IntegerField(required=False), size=3),
        ),
        "text-column-default": lambda: (
            postgres_fields.ArrayField(models.TextField(), blank=True, default=_default_tags),
            postgres_forms.SplitArrayField(
                forms.CharField(),
                size=3,
                required=False,
                remove_trailing_nulls=True,
            ),
        ),
    }
    return shapes[shape]()


def _default_tags() -> list[str]:
    """The ``text-column-default`` column's default list."""
    return ["d"]


_SPLIT_ARRAY_WRITES = [
    pytest.param(
        "text-required-keep-nulls",
        "create",
        ["a", "b", "c"],
        None,
        id="text-req-create",
    ),
    pytest.param(
        "text-required-keep-nulls",
        "update",
        ["d", "e", "f"],
        ["x", "y", "z"],
        id="text-req-update",
    ),
    pytest.param("text-optional-drop-nulls", "create", ["a", "b"], None, id="text-opt-create"),
    pytest.param("text-optional-drop-nulls", "create", [], None, id="text-opt-create-empty"),
    pytest.param("text-optional-drop-nulls", "update", ["a"], ["x", "y"], id="text-opt-update"),
    pytest.param(
        "text-optional-drop-nulls",
        "update",
        [],
        ["x", "y"],
        id="text-opt-update-empty",
    ),
    pytest.param("integer-required-drop-nulls", "create", [1, 2], None, id="int-req-create"),
    pytest.param("integer-required-drop-nulls", "update", [3], [1, 2], id="int-req-update"),
    pytest.param("integer-nullable-elements", "create", [1, None, 3], None, id="int-null-create"),
    pytest.param(
        "integer-nullable-elements",
        "update",
        [1, 2, 3],
        [4, 5, 6],
        id="int-null-update",
    ),
    pytest.param("text-column-default", "create", ["a"], None, id="default-create"),
    pytest.param("text-column-default", "create", [], None, id="default-create-empty"),
    pytest.param("text-column-default", "update", ["a"], ["x"], id="default-update"),
]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
@pytest.mark.parametrize(
    (
        "shape",
        "operation",
        "sent",
        "stored",
    ),
    _SPLIT_ARRAY_WRITES,
)
def test_modelform_split_array_field_writes_the_list_sent(
    shape: str,
    operation: str,
    sent: list[object],
    stored: list[object] | None,
    prefix: str | None,
    mode: str,
) -> None:
    """A ``SplitArrayField`` reads the list from ``<name>_0`` .. ``<name>_2``, the keys it is bound under.

    Each element is bound under its own key, padded to ``size`` with ``None``, so the
    field cleans exactly the list sent (Django's ``remove_trailing_nulls`` drops the
    padding; a required field still answers Django's own ``required`` for a list with no
    truthy element, which no row here sends) and an empty list is a value, never an
    omission the column default would fill: the row stores the list sent, created or
    updated, required or optional, text or integer elements, nullable elements kept, under
    a form prefix too.
    """
    column, form_field = _array_column_and_field(shape)
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field, prefix=prefix),
            operation=operation,
            data={"title": "New", "tags": sent},
            stored=None if stored is None else {"tags": stored},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("New", sent)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
@pytest.mark.parametrize(
    ("shape", "stored"),
    [
        pytest.param("text-required-keep-nulls", ["x", "y", "z"], id="text-req"),
        pytest.param("text-optional-drop-nulls", ["x"], id="text-opt"),
        pytest.param("integer-required-drop-nulls", [1, 2, 3], id="int-req"),
        pytest.param("integer-nullable-elements", [1, None, 3], id="int-null"),
        pytest.param("integer-nullable-elements", [1], id="int-null-short"),
        pytest.param("text-column-default", ["x", "y"], id="default"),
    ],
)
def test_modelform_split_array_field_omitted_keeps_the_stored_list(
    shape: str,
    stored: list[object],
    prefix: str | None,
    mode: str,
) -> None:
    """An update omitting a ``SplitArrayField`` keeps the stored list.

    The update binds the located row's list under the widget's keys, so the unchanged
    field validates and is written back as stored.
    """
    column, form_field = _array_column_and_field(shape)
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        form_class = _keyed_row_form(model_class, "tags", form_field, prefix=prefix)
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation="update",
            data={"title": "New"},
            stored={"tags": stored},
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("New", stored)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
def test_modelform_split_array_field_create_omitting_it_writes_the_column_default(
    prefix: str | None,
    mode: str,
) -> None:
    """A create omitting a ``SplitArrayField`` writes the column default.

    A create binds no key for the omitted field, so the widget reports it omitted and the
    column's ``default`` (``["d"]``) fills it. The prefixed rows are held by the package
    binding the form under its prefixed keys alone; the unprefixed rows hold the same payload
    through Django's own ``SplitArrayWidget.value_omitted_from_data``, which reads the part
    keys ``tags_0`` to ``tags_2`` a create binds nothing under.
    """
    column, form_field = _array_column_and_field("text-column-default")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field, prefix=prefix),
            operation="create",
            data={"title": "Made"},
            stored=None,
            mode=mode,
        )
        assert payload == {"result": {"title": "Made"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("Made", ["d"])]


def _array_too_long_messages(items: int, limit: int) -> list[str]:
    """Django's own ``ArrayMaxLengthValidator`` messages for ``items`` elements past ``limit``."""
    try:
        ArrayMaxLengthValidator(limit)(list(range(items)))
    except ValidationError as refused:
        return refused.messages
    raise AssertionError((items, limit))


_TAGS_TOO_LONG_ERROR = {
    "field": "tags",
    "messages": _array_too_long_messages(4, 3),
    "codes": ["max_length"],
    "path": ["tags"],
}


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("operation", "data", "stored"),
    [
        pytest.param(
            "create",
            {
                "title": "New",
                "tags": [
                    "a",
                    "b",
                    "c",
                    "d",
                ],
            },
            None,
            id="create",
        ),
        pytest.param(
            "update",
            {
                "title": "New",
                "tags": [
                    "a",
                    "b",
                    "c",
                    "d",
                ],
            },
            ["x"],
            id="update-sent",
        ),
        pytest.param(
            "update",
            {"title": "New"},
            [
                "w",
                "x",
                "y",
                "z",
            ],
            id="update-omitted",
        ),
    ],
)
def test_modelform_split_array_field_longer_than_size_is_refused(
    operation: str,
    data: dict[str, object],
    stored: list[str] | None,
    mode: str,
) -> None:
    """A list longer than ``size`` is the field's ``max_length`` error; nothing is written.

    The widget reads no key past ``size``, so binding the list would drop its tail and
    write a shorter one. It is refused before validation with Django's own
    ``ArrayMaxLengthValidator`` message and code, keyed like every field error, whether
    the client sent it or an update cleaned it from the located row.
    """
    column, form_field = _array_column_and_field("text-optional-drop-nulls")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field),
            operation=operation,
            data=data,
            stored=None if stored is None else {"tags": stored},
            mode=mode,
        )
        assert payload == {"result": None, "errors": [_TAGS_TOO_LONG_ERROR]}
        kept = [] if stored is None else [("Old", stored)]
        assert list(model_class._base_manager.values_list("title", "tags")) == kept


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_modelform_split_array_field_explicit_null_is_the_column_null_error(
    operation: str,
    mode: str,
) -> None:
    """An explicit ``null`` on a ``null=False`` array column is its ``null`` error, nothing written.

    The optional field cleans the padded ``None`` elements to ``[]``, a value the column
    stores, so the whole ``None`` bound under the field's prefixed name names the
    explicit ``null`` (``_coerced_null_fields``).
    """
    column, form_field = _array_column_and_field("text-optional-drop-nulls")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field),
            operation=operation,
            data={"title": "New", "tags": None},
            stored={"tags": ["x"]},
            mode=mode,
        )
        assert payload == {"result": None, "errors": [_NULL_TAGS_ERROR]}
        kept = [] if operation == "create" else [("Old", ["x"])]
        assert list(model_class._base_manager.values_list("title", "tags")) == kept


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "bind",
    ["doseq", "prefixed-copy", "prefixed-copy-multivalue"],
)
@pytest.mark.parametrize(
    (
        "operation",
        "data",
        "stored",
        "written",
    ),
    [
        pytest.param(
            "create",
            {"title": "New", "tags": ["a", "b", "c"]},
            None,
            ["a", "b", "c"],
            id="create",
        ),
        pytest.param("update", {"title": "New"}, ["x", "y"], ["x", "y"], id="update-omitted"),
    ],
)
def test_modelform_split_array_field_reads_a_hook_bound_mapping(
    operation: str,
    data: dict[str, object],
    stored: list[str] | None,
    written: list[str],
    bind: str,
    mode: str,
) -> None:
    """A ``SplitArrayField`` reads the whole list a ``get_form_kwargs`` hook binds.

    A ``QueryDict`` spelling the list as repeated keys holds it as its value list, read
    whole, never as its last element; a hook's own ``pfx-<name>`` copy under a form
    prefixed ``pfx`` is kept as bound, and the list it holds under ``pfx-tags`` gets its
    elements beside it under the widget's keys. Each writes the list sent and keeps the
    stored list on an omitted update; a list longer than ``size`` is refused
    (``test_modelform_split_array_field_refuses_a_hook_bound_list_past_size``).
    """
    column, form_field = _array_column_and_field("text-optional-drop-nulls")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        prefix = "pfx" if bind.startswith("prefixed") else None
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field, prefix=prefix),
            operation=operation,
            data=data,
            stored=None if stored is None else {"tags": stored},
            mode=mode,
            bind=bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("New", written)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "bind",
    ["doseq", "prefixed-copy", "prefixed-copy-multivalue"],
)
def test_modelform_split_array_field_refuses_a_hook_bound_list_past_size(
    bind: str,
    mode: str,
) -> None:
    """A list a ``get_form_kwargs`` hook binds past the widget's ``size`` is refused whole.

    The ``SplitArrayField`` reads the whole bound list (repeated ``QueryDict`` keys, a hook's
    own ``pfx-tags`` copy), so four elements meet its three-element ``max_length`` error and
    nothing is written; its twin under ``size`` writes the list
    (``test_modelform_split_array_field_reads_a_hook_bound_mapping``).
    """
    column, form_field = _array_column_and_field("text-optional-drop-nulls")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        prefix = "pfx" if bind.startswith("prefixed") else None
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field, prefix=prefix),
            operation="create",
            data={
                "title": "New",
                "tags": [
                    "a",
                    "b",
                    "c",
                    "d",
                ],
            },
            stored=None,
            mode=mode,
            bind=bind,
        )
        assert payload == {"result": None, "errors": [_TAGS_TOO_LONG_ERROR]}
        assert list(model_class._base_manager.values_list("title", "tags")) == []


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("prefix", [None, "pfx"], ids=["unprefixed", "prefixed"])
def test_modelform_disabled_split_array_field_keeps_a_stored_list_past_size(
    prefix: str | None,
    mode: str,
) -> None:
    """A ``disabled`` ``SplitArrayField`` reads its initial: an omitted update keeps a longer stored list.

    Django cleans a disabled field's initial and never its data, so the stored list is
    bound whole, neither split nor refused, and the update writes it back unchanged.
    """
    from django.contrib.postgres import forms as postgres_forms  # noqa: PLC0415 - needs the Postgres driver

    column, _ = _array_column_and_field("text-optional-drop-nulls")
    form_field = postgres_forms.SplitArrayField(
        forms.CharField(),
        size=3,
        required=False,
        remove_trailing_nulls=True,
        disabled=True,
    )
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "tags", form_field, prefix=prefix),
            operation="update",
            data={"title": "New"},
            stored={
                "tags": [
                    "w",
                    "x",
                    "y",
                    "z",
                ],
            },
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = list(model_class._base_manager.values_list("title", "tags"))
        assert rows == [
            (
                "New",
                [
                    "w",
                    "x",
                    "y",
                    "z",
                ],
            ),
        ]


def _full_size_initial(form: forms.BaseForm, field: forms.Field, field_name: str) -> object:
    """A ``get_initial_for_field`` override answering ``["a", "b", "c"]`` for ``tags``."""
    if field_name == "tags":
        return ["a", "b", "c"]
    return object_result(forms.BaseForm.get_initial_for_field, form, field, field_name)


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_modelform_split_array_initial_override_over_a_stored_list_past_size_is_written(
    mode: str,
) -> None:
    """A ``get_initial_for_field`` initial is written over a stored list longer than ``size``.

    The omitted field cleans the override's full-size list; the stored list, which the
    widget cannot present, is never taken for that list's presentation, so the override's
    cleaning is written and nothing raises.
    """
    column, form_field = _array_column_and_field("text-optional-drop-nulls")
    model_class = _keyed_row_model("SplitTagsRow", tags=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(
                model_class,
                "tags",
                form_field,
                attrs={"get_initial_for_field": _full_size_initial},
            ),
            operation="update",
            data={"title": "New"},
            stored={
                "tags": [
                    "w",
                    "x",
                    "y",
                    "z",
                ],
            },
            mode=mode,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = list(model_class._base_manager.values_list("title", "tags"))
        assert rows == [("New", ["a", "b", "c"])]


class _PairField(forms.MultiValueField):
    """A ``MultiValueField`` over two required text parts, compressed to ``"<left>:<right>"``."""

    widget = PairWidget

    def __init__(self) -> None:
        super().__init__((forms.CharField(), forms.CharField()))

    @override
    def compress(self, data_list: list[object]) -> str:
        return ":".join(str(part) for part in data_list)


def _text_column() -> models.Field[object, object]:
    """A fresh ``TextField`` column."""
    return models.TextField()


_MULTI_WIDGET_KINDS: dict[
    str,
    tuple[
        Callable[[], models.Field[object, object]],
        Callable[[], forms.Field],
        str,
        object,
        object,
    ],
] = {
    "pair": (
        _text_column,
        _PairField,
        "left:right",
        "left:right",
        "old:pair",
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "bind",
    [
        "dict",
        "prefixed",
        "multivalue",
        "prefixed-copy",
    ],
)
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("kind", list(_MULTI_WIDGET_KINDS))
def test_modelform_multi_widget_field_writes_the_compressed_value(
    kind: str,
    operation: str,
    bind: str,
    mode: str,
) -> None:
    """A consumer ``MultiValueField`` over a column reads its parts from the ``MultiWidget``'s keys.

    The value is split by the widget's own ``decompress`` (the pair's two halves) and bound
    under ``<name>_0`` / ``<name>_1``, so the field compresses exactly the value sent. Under
    a form prefix, from a ``MultiValueDict`` a ``get_form_kwargs`` override binds, and beside
    the whole value a hook's own prefixed copy holds, the parts land on the keys the form
    reads. Django's ``SplitDateTimeField`` runs the same rule live
    (``test_scalars_mutation_api.py::test_split_datetime_form_field_writes_the_datetime_sent``).
    """
    column_class, field_class, sent, written, stored = _MULTI_WIDGET_KINDS[kind]
    model_class = _keyed_row_model("MultiKeyRow", value=column_class())
    with model_tables(model_class):
        form_class = _keyed_row_form(
            model_class,
            "value",
            field_class(),
            prefix="pfx" if bind.startswith("prefixed") else None,
        )
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation=operation,
            data={"title": "New", "value": sent},
            stored={"value": stored},
            mode=mode,
            bind="dict" if bind == "prefixed" else bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "bind",
    [
        "dict",
        "prefixed",
        "multivalue",
        "prefixed-copy",
    ],
)
@pytest.mark.parametrize("kind", list(_MULTI_WIDGET_KINDS))
def test_modelform_multi_widget_field_omitted_keeps_the_stored_value(
    kind: str,
    bind: str,
    mode: str,
) -> None:
    """An update omitting a consumer ``MultiValueField`` binds its stored value and keeps it.

    The stored value is split by the widget's own ``decompress`` and bound under the keys the
    form reads, as a sent value is
    (``test_modelform_multi_widget_field_writes_the_compressed_value``), so the field
    compresses it back unchanged.
    """
    column_class, field_class, _sent, _written, stored = _MULTI_WIDGET_KINDS[kind]
    model_class = _keyed_row_model("MultiKeyRow", value=column_class())
    with model_tables(model_class):
        form_class = _keyed_row_form(
            model_class,
            "value",
            field_class(),
            prefix="pfx" if bind.startswith("prefixed") else None,
        )
        payload = _write_keyed_row(
            model_class,
            form_class,
            operation="update",
            data={"title": "New"},
            stored={"value": stored},
            mode=mode,
            bind="dict" if bind == "prefixed" else bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", stored)]


_JSON_TOO_LONG_ERROR = {
    "field": "tags",
    "messages": _array_too_long_messages(3, 2),
    "codes": ["max_length"],
    "path": ["tags"],
}


def _split_json_form(
    model_class: type[models.Model],
    *,
    bind: str = "dict",
    disabled: bool = False,
) -> type[forms.BaseForm]:
    """A ``JSONField`` over the ``tags`` JSON column, read through a ``size`` 2 split widget.

    Prefixed ``pfx`` when ``bind`` is a hook's prefixed copy.
    """
    field = forms.JSONField(
        widget=FakeSplitArrayWidget(forms.TextInput(), size=2),
        disabled=disabled,
    )
    prefix = "pfx" if bind.startswith("prefixed") else None
    return _keyed_row_form(model_class, "tags", field, prefix=prefix)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "bind",
    ["dict", "prefixed-copy", "prefixed-copy-multivalue"],
)
@pytest.mark.parametrize(("sent", "written"), [([1, 2], [1, 2]), ([1], [1, None])])
def test_modelform_split_array_widget_binds_each_element_padded_to_size(
    sent: list[int],
    written: list[int | None],
    bind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each element is bound under ``<name>_<index>``, padded with ``None`` to the widget's ``size``.

    The field reads the padded list the widget's keys hold (a ``JSONField`` keeps the
    padding, where a ``SplitArrayField`` would drop it under ``remove_trailing_nulls``):
    from the package's mapping, and from a hook's own prefixed copy, a ``dict`` or a
    ``MultiValueDict``, whose whole value gets its parts beside it.
    """
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    model_class = _keyed_row_model("SplitJsonRow", tags=models.JSONField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _split_json_form(model_class, bind=bind),
            operation="create",
            data={"title": "New", "tags": sent},
            stored=None,
            mode="sync",
            bind=bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "bind",
    [
        "dict",
        "multivalue",
        "doseq",
        "prefixed-copy",
        "prefixed-copy-multivalue",
    ],
)
@pytest.mark.parametrize(
    ("operation", "data", "stored"),
    [
        pytest.param("create", {"title": "New", "tags": [1, 2, 3]}, None, id="create"),
        pytest.param("update", {"title": "New", "tags": [1, 2, 3]}, [9], id="update-sent"),
        pytest.param("update", {"title": "New"}, [7, 8, 9], id="update-omitted"),
    ],
)
def test_modelform_split_array_widget_value_past_size_is_refused(
    operation: str,
    data: dict[str, object],
    stored: list[int] | None,
    bind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A list longer than the widget's ``size`` is the field's ``max_length`` error before validation.

    Sent or cleaned from the row, from the package's mapping, a ``MultiValueDict`` or a
    ``doseq`` ``QueryDict`` a ``get_form_kwargs`` override binds (the whole list read, never
    its last element), or a hook's own prefixed copy; nothing is written.
    """
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    model_class = _keyed_row_model("SplitJsonRow", tags=models.JSONField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _split_json_form(model_class, bind=bind),
            operation=operation,
            data=data,
            stored=None if stored is None else {"tags": stored},
            mode="sync",
            bind=bind,
        )
        assert payload == {"result": None, "errors": [_JSON_TOO_LONG_ERROR]}
        kept = [] if stored is None else [("Old", stored)]
        assert list(model_class._base_manager.values_list("title", "tags")) == kept


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("bind", ["dict", "prefixed", "prefixed-copy"])
def test_disabled_split_widget_field_keeps_its_stored_value_past_size(
    bind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``disabled`` field reads its initial, never the data: bound whole, never split or refused.

    The stored list is longer than the widget's ``size``; Django cleans the disabled
    field's initial, so the update omitting it keeps the stored list, unprefixed, re-keyed
    under the form's prefix, and in a hook's own prefixed copy.
    """
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    model_class = _keyed_row_model("SplitJsonRow", tags=models.JSONField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _split_json_form(model_class, bind=bind, disabled=True),
            operation="update",
            data={"title": "New"},
            stored={"tags": [7, 8, 9]},
            mode="sync",
            bind="dict" if bind == "prefixed" else bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        rows = list(model_class._base_manager.values_list("title", "tags"))
        assert rows == [("New", [7, 8, 9])]


def _split_initial_form(model_class: type[models.Model]) -> type[forms.BaseForm]:
    """A ``MultipleChoiceField`` over a text column, its initial the stored text split on commas."""

    class SplitInitialForm(forms.ModelForm[models.Model]):
        tags = forms.MultipleChoiceField(
            choices=[("a", "A"), ("b", "B")],
            required=False,
            widget=FakeSplitArrayWidget(forms.TextInput(), size=1),
        )

        class Meta:
            model = model_class
            fields = ("title", "tags")

        @override
        def get_initial_for_field(self, field: forms.Field, field_name: str) -> object:
            initial = object_result(super().get_initial_for_field, field, field_name)
            return str(initial).split(",") if field_name == "tags" else initial

        def clean_tags(self) -> str:
            return ",".join(str(tag) for tag in list_of(dict_of(self.cleaned_data)["tags"]))

    return SplitInitialForm


@pytest.mark.django_db(transaction=True)
def test_omitted_field_cleans_its_initial_under_a_split_widget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An omitted field cleans the form's own initial under a split widget and keeps it.

    A list field over a text column cleans the form's own initial when omitted
    (``_disable_omitted``): here ``get_initial_for_field`` splits the stored text, so the
    unchanged field validates and is written back. An initial longer than the widget's
    ``size`` is refused
    (``test_omitted_field_whose_initial_passes_the_split_widgets_size_is_refused``).
    """
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    model_class = _keyed_row_model("SplitInitialRow", tags=models.TextField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _split_initial_form(model_class),
            operation="update",
            data={"title": "New"},
            stored={"tags": "a"},
            mode="sync",
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "tags")) == [("New", "a")]


@pytest.mark.django_db(transaction=True)
def test_omitted_field_whose_initial_passes_the_split_widgets_size_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An omitted field whose own initial is longer than the widget's ``size`` is refused.

    The form's ``get_initial_for_field`` splits the stored ``"a,b"`` into two elements, which
    the one-element widget's field answers with its ``max_length`` error; nothing is written.
    """
    monkeypatch.setattr(widgets_module, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    model_class = _keyed_row_model("SplitInitialRow", tags=models.TextField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _split_initial_form(model_class),
            operation="update",
            data={"title": "New"},
            stored={"tags": "a,b"},
            mode="sync",
        )
        assert payload == {
            "result": None,
            "errors": [
                {
                    "field": "tags",
                    "messages": _array_too_long_messages(2, 1),
                    "codes": ["max_length"],
                    "path": ["tags"],
                },
            ],
        }
        assert list(model_class._base_manager.values_list("title", "tags")) == [("Old", "a,b")]


# ---------------------------------------------------------------------------
# The ModelForm flavor writes only its own model's table (``_require_backing_row``)
# ---------------------------------------------------------------------------


class _PatronNameForm(forms.ModelForm[library_models.Patron]):
    class Meta:
        model = library_models.Patron
        fields = ("name",)


class _VenueNameForm(forms.ModelForm[library_models.Venue]):
    class Meta:
        model = library_models.Venue
        fields = ("name",)


class _LendingDeskNameForm(forms.ModelForm[library_models.LendingDesk]):
    class Meta:
        model = library_models.LendingDesk
        fields = ("name",)


class _BranchNameForm(forms.ModelForm[library_models.Branch]):
    class Meta:
        model = library_models.Branch
        fields = ("name",)


class _ProxyBranchNameForm(forms.ModelForm[library_models.ProxyBranch]):
    class Meta:
        model = library_models.ProxyBranch
        fields = ("name",)


class _VisibleBranchNameForm(forms.ModelForm[library_models.VisibleBranch]):
    class Meta:
        model = library_models.VisibleBranch
        fields = ("name",)


class _GlossaryAliasLabelForm(forms.ModelForm[glossary_models.GlossaryAlias]):
    class Meta:
        model = glossary_models.GlossaryAlias
        fields = ("label",)


class _PlainNameForm(forms.Form):
    name = forms.CharField()


class _SwappingGenreForm(forms.ModelForm[models.Model]):
    """A ``Genre`` form whose ``save()`` writes a ``Patron`` and leaves it on ``instance``."""

    class Meta:
        model = library_models.Genre
        fields = ("name",)

    @override
    def save(self, commit: bool = True) -> models.Model:
        self.instance = library_models.Patron.objects.create(name=self.cleaned_data["name"])
        return self.instance


#: Builds the form a ``get_form`` override returns from the bound data and located row.
_BuildForm: TypeAlias = "Callable[[dict[str, object], models.Model | None], forms.BaseForm]"


def _row_model_refusal(held: str, model_name: str) -> str:
    """The pre-validation refusal of a ``WriteRow`` form holding ``held`` over ``model_name``."""
    return (
        f"WriteRow: get_form() returned {held}, not a {model_name} instance; the form's "
        f"instance must be a {model_name} row (or a subclass's): a ModelForm over "
        f"{model_name}, given the located row on update, or its save would write another table."
    )


def _row_model_schema(
    backing: type[models.Model],
    build_form: _BuildForm,
    monkeypatch: pytest.MonkeyPatch,
    *,
    op: str,
) -> tuple[strawberry.Schema, type[DjangoType]]:
    """A ``writeRow`` mutation over ``backing`` whose ``get_form`` returns ``build_form``'s form."""

    class RowT(DjangoType, relay.Node):
        class Meta:
            model = backing
            fields = ("name",)
            primary = True

    class WriteRow(DjangoModelFormMutation):
        class Meta:
            form_class = forms.modelform_factory(backing, fields=("name",))
            operation = op
            permission_classes = [AllowAll]

    def get_form(
        _self: object,
        _info: object,
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> forms.BaseForm:
        del files
        return build_form(data, instance)

    monkeypatch.setattr(WriteRow, "get_form", get_form)

    @strawberry.type
    class Mutation:
        write_row = DjangoMutationField(WriteRow)

    finalize_django_types()
    return _schema(Mutation), RowT


def _write_row(
    schema: strawberry.Schema,
    backing: type[models.Model],
    name: str,
    *,
    located: tuple[type[DjangoType], models.Model] | None = None,
) -> ExecutionResult:
    """Send ``writeRow`` a ``name``: a create, or an update of ``located``'s row."""
    selection = "{ node{ name } errors{ field messages } }"
    model_name = backing.__name__
    if located is None:
        document = f"mutation($d: {model_name}FormInput!){{ writeRow(data:$d){selection} }}"
        return schema.execute_sync(document, variable_values={"d": {"name": name}})
    row_type, row = located
    document = (
        f"mutation($id: ID!, $d: {model_name}FormPartialInput!){{ "
        f"writeRow(id:$id, data:$d){selection} }}"
    )
    variables = {"id": global_id_for(row_type, saved_pk(row)), "d": {"name": name}}
    return schema.execute_sync(document, variable_values=variables)


def _row_names(*model_classes: type[models.Model]) -> list[list[str]]:
    """Every stored ``name`` of each model, sorted (no row written shows as no change)."""
    return [
        sorted(str(read_attr(row, "name")) for row in model_class._base_manager.all())
        for model_class in model_classes
    ]


def _next_free_pk(*model_classes: type[models.Model]) -> int:
    """A pk no row of any of ``model_classes`` holds."""
    taken = [
        saved_pk(row) for model_class in model_classes for row in model_class._base_manager.all()
    ]
    return max([0, *taken]) + 1


@pytest.mark.django_db
def test_create_through_a_form_over_another_model_with_a_coincident_pk_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``Genre`` create whose ``get_form`` builds a ``Patron`` form writes no ``Patron``.

    The new patron would take the pk the genre already holds, so the re-fetch would answer
    success with that genre's data while the patron row commits. The form's instance is
    read before ``is_valid()``: a ``ConfigurationError``, and neither table changes.
    """
    schema, _ = _row_model_schema(
        library_models.Genre,
        lambda data, _instance: _PatronNameForm(data=data),
        monkeypatch,
        op="create",
    )
    anchor = library_models.Patron.objects.create(name=_uniq("Pa"))
    library_models.Genre.objects.create(pk=saved_pk(anchor) + 1, name="Coincident")
    before = _row_names(library_models.Genre, library_models.Patron)
    res = _write_row(schema, library_models.Genre, "New")
    assert res.errors is not None
    message = _row_model_refusal("a form whose instance is a Patron", "Genre")
    assert [error.message for error in res.errors] == [message]
    assert _row_names(library_models.Genre, library_models.Patron) == before


def _patron_over_located_genre(
    data: dict[str, object],
    instance: models.Model | None,
) -> forms.BaseForm:
    located = require_instance(instance, library_models.Genre)
    return _PatronNameForm(
        data=data,
        instance=library_models.Patron.objects.get(pk=saved_pk(located)),
    )


def _venue_over_located_desk(
    data: dict[str, object],
    instance: models.Model | None,
) -> forms.BaseForm:
    located = require_instance(instance, library_models.LendingDesk)
    return _VenueNameForm(
        data=data,
        instance=library_models.Venue.objects.get(pk=saved_pk(located)),
    )


def _plain_name_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    return _PlainNameForm(data=data)


def _branch_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    return _BranchNameForm(data=data)


def _lending_desk_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    return _LendingDeskNameForm(data=data)


def _proxy_branch_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    return _ProxyBranchNameForm(data=data)


def _visible_branch_form(
    data: dict[str, object],
    _instance: models.Model | None,
) -> forms.BaseForm:
    return _VisibleBranchNameForm(data=data)


def _lazy_genre_form(data: dict[str, object], _instance: models.Model | None) -> forms.BaseForm:
    # Evaluated, the proxy would be a ``Genre`` row the backing check admits.
    form = forms.modelform_factory(library_models.Genre, fields=("name",))(data=data)
    vars(form)["instance"] = SimpleLazyObject(library_models.Genre)
    return form


def _glossary_alias_form(
    data: dict[str, object],
    _instance: models.Model | None,
) -> forms.BaseForm:
    # An unsaved alias's ``__str__`` reads its ``term``, which it does not hold yet.
    return _GlossaryAliasLabelForm(data=data)


@pytest.mark.parametrize(
    (
        "backing",
        "op",
        "build_form",
        "held",
    ),
    [
        pytest.param(
            library_models.Genre,
            "update",
            _patron_over_located_genre,
            "a form whose instance is a Patron",
            id="update-coincident-pk",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _plain_name_form,
            "a form with no instance",
            id="plain-form",
        ),
        pytest.param(
            library_models.LendingDesk,
            "update",
            _venue_over_located_desk,
            "a form whose instance is a Venue",
            id="mti-parent-form",
        ),
        pytest.param(
            library_models.ProxyBranch,
            "create",
            _branch_form,
            "a form whose instance is a Branch",
            id="concrete-base-form",
        ),
        pytest.param(
            library_models.ProxyBranch,
            "create",
            _visible_branch_form,
            "a form whose instance is a VisibleBranch",
            id="sibling-proxy-form",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _glossary_alias_form,
            "a form whose instance is a GlossaryAlias",
            id="unsaved-instance-str-reads-a-relation",
        ),
        pytest.param(
            library_models.Genre,
            "create",
            _lazy_genre_form,
            "a form whose instance is a SimpleLazyObject",
            id="lazy-instance",
        ),
    ],
)
@pytest.mark.django_db
def test_get_form_over_another_row_model_is_refused_before_validation(
    backing: type[models.Model],
    op: str,
    build_form: _BuildForm,
    held: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A form whose instance is no row of the mutation's model refuses the request.

    The save writes the instance's table: a ``Patron`` form over the located genre's pk
    would rename that patron and answer success, a plain ``Form`` has no row at all, an
    MTI parent's form writes only the parent table, and a concrete base's or a sibling
    proxy's form under a proxy-backed mutation writes a row the mutation's model is not. The
    message names the instance's class, never the row: an unsaved ``GlossaryAlias``'s
    ``__str__`` reads a ``term`` it does not hold yet. Each is a ``ConfigurationError``
    before ``is_valid()``, and no table changes.
    """
    schema, row_type = _row_model_schema(backing, build_form, monkeypatch, op=op)
    located: tuple[type[DjangoType], models.Model] | None = None
    if op == "update":
        pk = _next_free_pk(backing, library_models.Venue, library_models.Patron)
        row = backing._base_manager.create(pk=pk, name="Orig")
        library_models.Patron.objects.create(pk=pk, name="Coincident")
        located = (row_type, row)
    watched = (
        backing,
        library_models.Venue,
        library_models.Patron,
        library_models.Branch,
    )
    before = _row_names(*watched)
    aliases = glossary_models.GlossaryAlias.objects.count()
    res = _write_row(schema, backing, "New", located=located)
    assert res.errors is not None
    message = _row_model_refusal(held, backing.__name__)
    assert [error.message for error in res.errors] == [message]
    assert _row_names(*watched) == before
    assert glossary_models.GlossaryAlias.objects.count() == aliases


@pytest.mark.django_db
def test_save_that_swaps_the_form_instance_rolls_its_write_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``save()`` leaving another model's row on ``form.instance`` is refused after it.

    The form is over ``Genre``, so the pre-validation read admits it; its ``save()``
    writes a ``Patron`` and leaves it as the instance. The saved instance is read again
    inside the pipeline transaction: a ``ConfigurationError``, and the patron rolls back.
    """
    schema, _ = _row_model_schema(
        library_models.Genre,
        lambda data, _instance: _SwappingGenreForm(data=data),
        monkeypatch,
        op="create",
    )
    before = _row_names(library_models.Genre, library_models.Patron)
    res = _write_row(schema, library_models.Genre, "New")
    assert res.errors is not None
    message = (
        "WriteRow: the form's save() left its instance a Patron, not a Genre instance; "
        "the save must write the mutation's model (or a subclass) and leave the written row "
        "on form.instance."
    )
    assert [error.message for error in res.errors] == [message]
    assert _row_names(library_models.Genre, library_models.Patron) == before


def _patron_form_on_the_located_row(
    data: dict[str, object],
    instance: models.Model | None,
) -> forms.BaseForm:
    # A ``Patron`` form handed the located genre: its instance, the table it writes, is a genre.
    return call_forwarded(_PatronNameForm, (), {"data": data, "instance": instance})


@pytest.mark.parametrize(
    (
        "backing",
        "op",
        "build_form",
        "written",
    ),
    [
        pytest.param(
            library_models.Venue,
            "create",
            _lending_desk_form,
            library_models.LendingDesk,
            id="mti-child-form",
        ),
        pytest.param(
            library_models.Branch,
            "create",
            _proxy_branch_form,
            library_models.ProxyBranch,
            id="proxy-subclass-form",
        ),
        pytest.param(
            library_models.Genre,
            "update",
            _patron_form_on_the_located_row,
            library_models.Genre,
            id="other-model-form-on-the-located-row",
        ),
    ],
)
@pytest.mark.django_db
def test_get_form_whose_instance_is_a_row_of_the_model_writes(
    backing: type[models.Model],
    op: str,
    build_form: _BuildForm,
    written: type[models.Model],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A form whose instance is a row of the mutation's model, or a subclass's, writes.

    An MTI child's form under a parent-backed mutation and a proxy subclass's form under
    its concrete model write rows of the mutation's model; a ``Patron`` form handed the
    located genre writes the genre, so the rule reads the instance, never the form's
    ``Meta.model``. No patron is written.
    """
    schema, row_type = _row_model_schema(backing, build_form, monkeypatch, op=op)
    located: tuple[type[DjangoType], models.Model] | None = None
    if op == "update":
        located = (row_type, backing._base_manager.create(name="Orig"))
    patrons = _row_names(library_models.Patron)
    res = _write_row(schema, backing, "New", located=located)
    assert res.errors is None, res.errors
    assert res.data == {"writeRow": {"node": {"name": "New"}, "errors": []}}
    assert _row_names(written) == [["New"]]
    assert _row_names(library_models.Patron) == patrons


# ---------------------------------------------------------------------------
# An update omitting a column keeps its stored value where the form's cleaning rewrote it
# ---------------------------------------------------------------------------

_PADDED = "  Padded  "
_STAMP = datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)


class _KeptRow(models.Model):
    """An unmanaged row: the ``title`` each update sends beside the columns it omits."""

    title: _Text = models.TextField()
    note: _Text = models.TextField(blank=True)
    at: _NullStamp = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"


class _DateOfStamp(forms.DateField):
    """A ``DateField`` that reads a datetime as its date: lossy over a ``DateTimeField``."""

    @override
    def to_python(
        self,
        value: str | datetime.datetime | datetime.date | None,
    ) -> datetime.date | None:
        if isinstance(value, datetime.datetime):
            return value.date()
        return super().to_python(value)


class _KeptNoteForm(forms.ModelForm[_KeptRow]):
    class Meta:
        model = _KeptRow
        fields = ("title", "note")


class _KeptStampForm(forms.ModelForm[_KeptRow]):
    at = _DateOfStamp()

    class Meta:
        model = _KeptRow
        fields = ("title", "at")


class _LowerNoteForm(_KeptNoteForm):
    def clean_note(self) -> str:
        return str(object_result(self.cleaned_data.get, "note")).lower()


class _NoteFromTitleForm(_KeptNoteForm):
    @override
    def clean(self) -> dict[str, object] | None:
        cleaned = super().clean()
        self.cleaned_data["note"] = f"about {self.cleaned_data['title']}"
        return cleaned


class _DisabledNoteForm(_KeptNoteForm):
    note = forms.CharField(disabled=True, required=False)


_PRECISE_STAMP = datetime.datetime(2020, 1, 2, 3, 4, 5, 123456, tzinfo=datetime.timezone.utc)
_OTHER_STAMP = datetime.datetime(2021, 2, 3, 4, 5, 6, 654321, tzinfo=datetime.timezone.utc)


class _DisabledStampForm(forms.ModelForm[_KeptRow]):
    at = forms.DateTimeField(disabled=True, required=False)

    class Meta:
        model = _KeptRow
        fields = ("title", "at")


class _DisabledSplitStampForm(forms.ModelForm[_KeptRow]):
    at = forms.SplitDateTimeField(disabled=True, required=False)

    class Meta:
        model = _KeptRow
        fields = ("title", "at")


class _DisabledDateOfStampForm(forms.ModelForm[_KeptRow]):
    """``_KeptStampForm`` with the lossy ``at`` disabled: Django cleans its initial."""

    at = _DateOfStamp(disabled=True, required=False)

    class Meta:
        model = _KeptRow
        fields = ("title", "at")


class _PresentedStampForm(_DisabledStampForm):
    """Presents ``at`` as another instant through its own ``get_initial_for_field``."""

    @override
    def get_initial_for_field(self, field: forms.Field, field_name: str) -> object:
        if field_name == "at":
            return _OTHER_STAMP
        return object_result(super().get_initial_for_field, field, field_name)


class _SlugRow(models.Model):
    """An unmanaged row whose model ``clean()`` derives ``slug`` from ``title``."""

    title: _Text = models.TextField()
    slug: _Text = models.TextField()

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"

    @override
    def clean(self) -> None:
        self.slug = str(self.title).lower().replace(" ", "-")


class _SlugForm(forms.ModelForm[_SlugRow]):
    class Meta:
        model = _SlugRow
        fields = ("title", "slug")


class _Kind(models.TextChoices):
    A = "a", "A"
    B = "b", "B"


class _KindRow(models.Model):
    """An unmanaged row with a ``TextChoices`` column ``kind``."""

    title: _Text = models.TextField()
    kind: _Text = models.TextField(choices=_Kind.choices, default=_Kind.A)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"


class _KindForm(forms.ModelForm[_KindRow]):
    class Meta:
        model = _KindRow
        fields = ("title", "kind")


class _DefaultJsonRow(models.Model):
    """An unmanaged row: a ``blank=True`` JSON column under its own default form field."""

    title: _Text = models.TextField()
    payload: _JSON = models.JSONField(blank=True, default=dict)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"


class _DefaultJsonForm(forms.ModelForm[_DefaultJsonRow]):
    class Meta:
        model = _DefaultJsonRow
        fields = ("title", "payload")


class _HStoreShapedField(models.JSONField):
    """``contrib.postgres``'s ``HStoreField.to_python`` over SQLite: ``json.loads`` of a str.

    ``""`` is no JSON, so ``to_python("")`` raises ``JSONDecodeError``, not a
    ``ValidationError``.
    """

    @override
    def to_python(self, value: object) -> object:
        if isinstance(value, str):
            return object_result(json.loads, value)
        return value


def _fill_empty_tags(row: models.Model) -> None:
    # A model ``clean()`` that fills an empty ``tags`` in.
    if not read_attr(row, "tags"):
        vars(row)["tags"] = {"k": "v"}


class _TagsRow(models.Model):
    title: _Text = models.TextField()
    tags = _HStoreShapedField(blank=True, default=dict)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"

    @override
    def clean(self) -> None:
        _fill_empty_tags(self)


class _NullTagsRow(models.Model):
    title: _Text = models.TextField()
    tags = _HStoreShapedField(blank=True, null=True)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"

    @override
    def clean(self) -> None:
        _fill_empty_tags(self)


def _tags_form(model: type[models.Model]) -> type[forms.BaseForm]:
    # A ``CharField`` over the JSON column: it cleans a stored ``{}`` or ``NULL`` to ``""``.
    return type(
        f"{model.__name__}Form",
        (forms.ModelForm,),
        {
            "tags": forms.CharField(required=False),
            "Meta": type("Meta", (), {"model": model, "fields": ("title", "tags")}),
        },
    )


class _KeptUpdate(DjangoModelFormMutation):
    """The base (no ``Meta``) of each update below: its hook binds ``bind`` as ``hook`` says.

    ``"copy"`` binds a copy of the package's data holding ``bind``, ``"in-place"`` sets
    ``bind`` in the mapping the hook is handed, ``"initial"`` passes ``bind`` as the form's
    ``initial``, and ``"rebind"`` hands the form a fresh copy of the located row.
    """

    bind: ClassVar[dict[str, object]] = {}
    hook: ClassVar[str] = "copy"
    #: Values the ``"rebind"`` hook sets on the fresh copy of the row it hands the form.
    rebound: ClassVar[dict[str, object]] = {}

    @override
    def get_form_kwargs(
        self,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> dict[str, object]:
        if self.hook == "in-place":
            data.update(self.bind)
        kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
        if self.hook == "copy":
            kwargs["data"] = {**data, **self.bind}
        if self.hook == "initial":
            kwargs["initial"] = self.bind
        if self.hook == "rebind" and instance is not None:
            fresh = type(instance)._base_manager.get(pk=pk_of(instance))
            vars(fresh).update(self.rebound)
            kwargs["instance"] = fresh
        return kwargs


def _update_omitting(
    model: type[models.Model],
    form_class: type[forms.BaseForm],
    stored: dict[str, object],
    *,
    title: str = "New",
    bind: dict[str, object] | None = None,
    hook: str = "copy",
    rebound: dict[str, object] | None = None,
    sent: dict[str, object] | None = None,
    written_title: str | None = None,
) -> dict[str, object]:
    """Update a row stored with ``stored``, sending ``title`` and ``sent``; return its columns.

    The update succeeds with empty ``errors`` and a result titled ``written_title`` (default
    ``title``); the row is read back through its base manager, ``title`` included.
    """
    type(
        f"{model.__name__}T",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model, "fields": ("id", "title")})},
    )
    update = type(
        "UpdateRow",
        (_KeptUpdate,),
        {
            "bind": bind or {},
            "hook": hook,
            "rebound": rebound or {},
            "Meta": type(
                "Meta",
                (),
                {"form_class": form_class, "operation": "update", "permission_classes": []},
            ),
        },
    )

    @strawberry.type
    class Mutation:
        update_row = DjangoMutationField(update)

    finalize_django_types()
    schema = _schema(Mutation)
    assert update._input_class is not None
    columns = [field.attname for field in model._meta.concrete_fields if not field.primary_key]
    with model_tables(model):
        row = model._base_manager.create(title="Old", **stored)
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update._input_class.__name__}!){{ "
            "updateRow(id: $id, data: $d){ result{ title } errors{ field codes } } }",
            variable_values={"id": str(pk_of(row)), "d": {"title": title, **(sent or {})}},
        )
        assert res.errors is None, res.errors
        shown = title if written_title is None else written_title
        assert res.data == {"updateRow": {"result": {"title": shown}, "errors": []}}
        return dict(model._base_manager.values(*columns).get())


@pytest.mark.filterwarnings("ignore:DateTimeField .* received a naive datetime:RuntimeWarning")
@pytest.mark.parametrize(
    ("time_zone", "stamp"),
    [
        pytest.param("UTC", _STAMP, id="utc"),
        pytest.param(
            "Asia/Tokyo",
            datetime.datetime(1, 1, 1, 3, 4, 5, tzinfo=datetime.timezone.utc),
            id="tokyo-year-one",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_datetime_under_a_lossy_date_field_keeps_it(
    time_zone: str,
    stamp: datetime.datetime,
) -> None:
    """A ``DateField`` subclass over a ``DateTimeField`` keeps the omitted stored datetime.

    The form field cleans the stored datetime to its date, ``Model.clean_fields``
    converts that date to local midnight (``DateTimeField.to_python``), and the instance
    gets the stored datetime back: never midnight, and under ``Asia/Tokyo`` never the
    ``invalid`` error year 1's local midnight would answer.
    """
    with override_settings(TIME_ZONE=time_zone):
        row = _update_omitting(_KeptRow, _KeptStampForm, {"at": stamp})
    assert row == {"title": "New", "note": "", "at": stamp}


#: A stored datetime whose local midnight under ``Asia/Tokyo`` falls before year 1.
_YEAR_ONE_STAMP = datetime.datetime(1, 1, 1, 3, 4, 5, tzinfo=datetime.timezone.utc)


@pytest.mark.filterwarnings("ignore:DateTimeField .* received a naive datetime:RuntimeWarning")
@pytest.mark.parametrize(
    "sent",
    [pytest.param({}, id="omitted"), pytest.param({"at": "2020-01-02"}, id="sent")],
)
@pytest.mark.django_db(transaction=True)
def test_update_through_a_disabled_lossy_date_field_keeps_the_stored_datetime(
    sent: dict[str, object],
) -> None:
    """A disabled ``DateField`` subclass over a ``DateTimeField`` keeps the stored datetime.

    Django cleans the disabled field's initial and ignores a value sent for it, so its
    column is the stored datetime the update keeps, whether the input omits the field or
    sends one: under ``Asia/Tokyo`` year 1's local midnight, the date's conversion, is never
    the ``invalid`` error.
    """
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        row = _update_omitting(
            _KeptRow,
            _DisabledDateOfStampForm,
            {"at": _YEAR_ONE_STAMP},
            sent=sent,
        )
    assert row == {"title": "New", "note": "", "at": _YEAR_ONE_STAMP}


@pytest.mark.parametrize(
    (
        "form_class",
        "bind",
        "hook",
        "note",
    ),
    [
        pytest.param(_KeptNoteForm, {"note": "  bound  "}, "copy", "bound", id="hook-binds-note"),
        pytest.param(
            _KeptNoteForm,
            {"note": "  bound  "},
            "in-place",
            "bound",
            id="hook-sets-note-in-place",
        ),
        pytest.param(_LowerNoteForm, {}, "copy", "padded", id="clean-note"),
        pytest.param(_NoteFromTitleForm, {}, "copy", "about New", id="form-clean"),
        pytest.param(_DisabledNoteForm, {"note": "  bound  "}, "copy", _PADDED, id="disabled"),
        pytest.param(_KeptNoteForm, {}, "rebind", _PADDED, id="rebound-instance"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_note_writes_only_the_consumers_value(
    form_class: type[forms.BaseForm],
    bind: dict[str, object],
    hook: str,
    note: str,
) -> None:
    """An omitted ``note`` keeps its stored value unless consumer code set another.

    A ``get_form_kwargs`` binding its own ``note`` (in a copy of the data or set in place in
    the mapping it is handed), a ``clean_note`` and a form ``clean()`` setting one are the
    consumer's and are written. A ``disabled`` field ignores the hook's bound value and
    cleans its initial, the stored value, so the stored value is kept; so is it under a hook
    handing the form a fresh copy of the row.
    """
    row = _update_omitting(
        _KeptRow,
        form_class,
        {"note": _PADDED},
        bind=bind,
        hook=hook,
    )
    assert row == {"title": "New", "note": note, "at": None}


@pytest.mark.parametrize(
    (
        "form_class",
        "bind",
        "hook",
        "at",
    ),
    [
        pytest.param(_DisabledStampForm, {}, "copy", _PRECISE_STAMP, id="disabled"),
        pytest.param(_DisabledSplitStampForm, {}, "copy", _PRECISE_STAMP, id="disabled-split"),
        pytest.param(
            _DisabledStampForm,
            {"at": _PRECISE_STAMP},
            "initial",
            _PRECISE_STAMP,
            id="initial-the-stored-value",
        ),
        pytest.param(
            _DisabledStampForm,
            {"at": _OTHER_STAMP},
            "initial",
            _OTHER_STAMP.replace(microsecond=0),
            id="initial-another-value",
        ),
        pytest.param(
            _DisabledStampForm,
            {"at": lambda: _OTHER_STAMP},
            "initial",
            _OTHER_STAMP.replace(microsecond=0),
            id="initial-a-callable",
        ),
        pytest.param(_PresentedStampForm, {}, "copy", _OTHER_STAMP, id="get-initial-for-field"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_disabled_stamp_writes_only_the_consumers_initial(
    form_class: type[forms.BaseForm],
    bind: dict[str, object],
    hook: str,
    at: datetime.datetime,
) -> None:
    """A ``disabled`` datetime keeps its stored microseconds unless consumer code set another.

    Django cleans a disabled field's initial, which a ``DateTimeInput`` or
    ``SplitDateTimeWidget`` presents with its microseconds zeroed, so the form field's own
    cleaning of the stored instant drops them and the stored value is kept, as it is under
    an ``initial`` equal to it. An ``initial`` the consumer sets (a ``get_form_kwargs``
    value or callable) is written as the form cleans it, and so is the value
    a ``get_initial_for_field`` override presents.
    """
    row = _update_omitting(
        _KeptRow,
        form_class,
        {"at": _PRECISE_STAMP},
        bind=bind,
        hook=hook,
    )
    assert row == {"title": "New", "note": "", "at": at}


@pytest.mark.parametrize(
    "stored",
    [pytest.param(_PADDED, id="padded-text"), pytest.param(None, id="null")],
)
@pytest.mark.django_db
def test_update_sending_a_disabled_text_field_keeps_its_stored_value(stored: str | None) -> None:
    """A value the input sends for a ``disabled`` field is ignored and the column kept as stored.

    Django cleans the disabled ``CharField``'s initial, the stored value, to its stripped text
    or, for a stored ``NULL``, its ``""``; the instance gets the stored value back before the
    save, while ``flag`` is written as sent.
    """

    class LockedLabelForm(forms.ModelForm[scalars_models.NullableScalarSpecimen]):
        label = forms.CharField(disabled=True, required=False)

        class Meta:
            model = scalars_models.NullableScalarSpecimen
            fields = ("label", "flag")

    class LockedT(DjangoType):
        class Meta:
            model = scalars_models.NullableScalarSpecimen
            fields = ("id", "label", "flag")

    assert registry.get(scalars_models.NullableScalarSpecimen) is LockedT

    class UpdateLocked(DjangoModelFormMutation):
        class Meta:
            form_class = LockedLabelForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_locked = DjangoMutationField(UpdateLocked)

    finalize_django_types()
    schema = _schema(Mutation)
    assert UpdateLocked._input_class is not None
    row = scalars_models.NullableScalarSpecimen.objects.create(label=stored, flag=False)
    res = schema.execute_sync(
        f"mutation($id: ID!, $d: {UpdateLocked._input_class.__name__}!){{ "
        "updateLocked(id: $id, data: $d){ errors{ field codes } } }",
        variable_values={"id": str(pk_of(row)), "d": {"label": "sent", "flag": True}},
    )
    assert res.errors is None, res.errors
    assert res.data == {"updateLocked": {"errors": []}}
    assert list(
        scalars_models.NullableScalarSpecimen.objects.values_list("label", "flag"),
    ) == [(stored, True)]


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_disabled_naive_stamp_keeps_its_microseconds() -> None:
    """Under ``USE_TZ = False`` a ``disabled`` naive datetime keeps its stored microseconds."""
    stamp = _PRECISE_STAMP.replace(tzinfo=None)
    with override_settings(USE_TZ=False):
        row = _update_omitting(_KeptRow, _DisabledStampForm, {"at": stamp})
    assert row == {"title": "New", "note": "", "at": stamp}


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_column_a_model_clean_sets_writes_the_models_value() -> None:
    """A model ``clean()`` deriving the omitted ``slug`` is the consumer's and is written."""
    row = _update_omitting(_SlugRow, _SlugForm, {"slug": "old"}, title="New Title")
    assert row == {"title": "New Title", "slug": "new-title"}


@pytest.mark.parametrize(
    ("model", "stored", "tags"),
    [
        pytest.param(_TagsRow, {}, {"k": "v"}, id="null-false"),
        pytest.param(_NullTagsRow, None, {"k": "v"}, id="null-true"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_an_empty_column_a_model_clean_fills_never_converts_it(
    model: type[models.Model],
    stored: object,
    tags: object,
) -> None:
    """An empty cleaned value ``Model.clean_fields`` skipped is never run through ``to_python``.

    The ``CharField`` cleans the stored ``{}`` / ``NULL`` to ``""``, which a ``blank=True``
    column's ``clean_fields`` skips, and the model ``clean()`` fills ``tags`` in: the
    instance holds the model's value, which is written, and the
    ``HStoreField``-shaped ``to_python``, which raises ``JSONDecodeError`` on ``""``, never
    runs. On the ``null=True`` column the bound ``None`` the ``CharField`` cleaned to ``""``
    is not stored as ``NULL``: the instance holds the model's value in place of the form
    field's own cleaning (``_holds_own_cleaning``), so it is written there too.
    """
    row = _update_omitting(model, _tags_form(model), {"tags": stored})
    assert row == {"title": "New", "tags": tags}


@pytest.mark.parametrize("stored", [{}, []], ids=["empty-object", "empty-list"])
@pytest.mark.django_db(transaction=True)
def test_update_omitting_an_empty_json_value_keeps_it(stored: object) -> None:
    """A stored empty JSON value under the default ``forms.JSONField`` is kept when omitted.

    ``forms.JSONField`` cleans the stored ``{}`` / ``[]``, both empty values, to
    ``None``, which the ``null=False`` column cannot store; the instance gets the stored
    value back, so the update writes instead of answering the column's ``null`` error.
    """
    row = _update_omitting(_DefaultJsonRow, _DefaultJsonForm, {"payload": stored})
    assert row == {"title": "New", "payload": stored}


class _NullJsonRow(models.Model):
    """An unmanaged row: a ``null=True`` JSON column a consumer text field writes."""

    title: _Text = models.TextField()
    payload: _JSON = models.JSONField(null=True, blank=True)

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"


class _PickedJsonRow(models.Model):
    """An unmanaged row: a ``JSONField`` listing choices, written through its own form field."""

    title: _Text = models.TextField()
    pick: _JSON = models.JSONField(
        choices=[("north", "North"), ("south", "South")],
        null=True,
        blank=True,
    )

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"


class _PickedJsonForm(forms.ModelForm[_PickedJsonRow]):
    """The ``TypedChoiceField`` Django builds for ``pick``, typed by the column's choice enum."""

    class Meta:
        model = _PickedJsonRow
        fields = ("title", "pick")


@pytest.mark.parametrize(
    "stored",
    [pytest.param("south", id="value"), pytest.param(None, id="null")],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_json_choice_column_keeps_it(stored: object) -> None:
    """An update omitting a ``JSONField`` listing choices cleans it from the row.

    The column is a choice column, so its field keeps the column's enum and the omitted
    value is cleaned from the stored value, as any choice column's is.
    """
    row = _update_omitting(_PickedJsonRow, _PickedJsonForm, {"pick": stored})
    assert row == {"title": "New", "pick": stored}


class _JsonTextField(forms.CharField):
    """A text field reading JSON text, presenting a value as its JSON text as ``forms.JSONField`` does."""

    @override
    def clean(self, value: object) -> object:
        text = object_result(super().clean, value)
        return object_result(json.loads, text) if isinstance(text, str) and text else None

    @override
    def prepare_value(self, value: object) -> object:
        return json.dumps(value)


class _JsonTextForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` through ``_JsonTextField``, which presents the stored value as JSON text."""

    payload = _JsonTextField(required=False)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _InitialTextForm(forms.ModelForm[_NullJsonRow]):
    """A plain ``CharField`` parsed in ``clean_payload``, presented as JSON text in ``__init__``."""

    payload = forms.CharField(required=False)

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        files: _FilesT | None = None,
        instance: _NullJsonRow | None = None,
    ) -> None:
        super().__init__(data=data, files=files, instance=instance)
        self.initial["payload"] = json.dumps(self.instance.payload)

    def clean_payload(self) -> object:
        text = self.cleaned_data.get("payload")
        return object_result(json.loads, text) if isinstance(text, str) and text else None

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _PresentedTextField(forms.CharField):
    """A text field presenting a value as its JSON text and cleaning the text as text."""

    @override
    def prepare_value(self, value: object) -> object:
        return json.dumps(value)


class _PresentedTextForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` through ``_PresentedTextField``, which cleans the JSON text it presents as text."""

    payload = _PresentedTextField(required=False)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _DroppedTextForm(_JsonTextForm):
    """Drops ``payload`` in ``__init__``, so the bound form declares no such field."""

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        files: _FilesT | None = None,
        instance: _NullJsonRow | None = None,
    ) -> None:
        super().__init__(data=data, files=files, instance=instance)
        del self.fields["payload"]


@pytest.mark.parametrize("stored", STORED_JSON)
@pytest.mark.parametrize(
    "form_class",
    [
        pytest.param(_InitialTextForm, id="init-initial"),
        pytest.param(_PresentedTextForm, id="presented-text"),
        pytest.param(_DroppedTextForm, id="dropped"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_json_text_field_cleans_its_initial(
    form_class: type[forms.BaseForm],
    stored: object,
) -> None:
    """An omitted text field over a JSON column cleans its initial; the column keeps its value.

    The field is disabled, so Django cleans its initial, never posted text: an ``__init__``
    setting ``self.initial`` to the stored value's JSON text, which ``clean_payload`` parses,
    reads the stored value back, every JSON kind and ``NULL`` included. A field cleaning the
    stored value as given makes the stored value's text of it, which the restore replaces
    with the stored value. A field the form's ``__init__`` drops keeps the column.
    """
    row = _update_omitting(_NullJsonRow, form_class, {"payload": stored})
    assert row == {"title": "New", "payload": stored}


@pytest.mark.parametrize(
    ("hook", "bind", "written"),
    [
        pytest.param("copy", {"payload": '{"n": 2}'}, {"n": 2}, id="hook-bound"),
        pytest.param("copy", {"payload": "null"}, None, id="hook-bound-null"),
        pytest.param("in-place", {"payload": "[3]"}, [3], id="hook-in-place"),
        pytest.param("initial", {"payload": '{"n": 3}'}, {"n": 3}, id="hook-initial-text"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_json_text_field_writes_the_consumers_value(
    hook: str,
    bind: dict[str, object],
    written: object,
) -> None:
    """A value a hook binds, or JSON text it sets as initial, for the omitted JSON text field is written.

    A ``get_form_kwargs`` binding the field's text, in a copy of the mapping it is handed or
    in that mapping in place, keeps it: the field is disabled only where the form holds
    nothing for it. An ``initial=`` of JSON text for it is what the disabled field cleans, so
    its parsed value replaces the stored one.
    """
    row = _update_omitting(
        _NullJsonRow,
        _JsonTextForm,
        {"payload": {"k": "v"}},
        bind=bind,
        hook=hook,
    )
    assert row == {"title": "New", "payload": written}


class _PrefixedJsonForm(forms.ModelForm[_NullJsonRow]):
    """The ``forms.JSONField`` Django builds for ``payload``, read under the prefix ``row``."""

    prefix = "row"

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _EncodedJsonField(forms.JSONField):
    """A ``forms.JSONField`` subclass, read as one."""


class _SubclassJsonForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` through ``_EncodedJsonField``."""

    payload = _EncodedJsonField(required=False)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _TaggingDecoder(json.JSONDecoder):
    """A JSON decoder marking every object it decodes ``"decoded": true``."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(object_hook=lambda decoded: {**decoded, "decoded": True})
        del kwargs


class _DecodingJsonForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` through a ``forms.JSONField`` parsing its text with ``_TaggingDecoder``."""

    payload = forms.JSONField(required=False, decoder=_TaggingDecoder)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _DisabledJsonForm(forms.ModelForm[_NullJsonRow]):
    """A disabled ``forms.JSONField`` for ``payload``, which reads no data."""

    payload = forms.JSONField(required=False, disabled=True)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _RebuiltTextForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` declared a ``forms.JSONField``, rebuilt in ``__init__`` as a text field."""

    payload = forms.JSONField(required=False)

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        files: _FilesT | None = None,
        instance: _NullJsonRow | None = None,
    ) -> None:
        super().__init__(data=data, files=files, instance=instance)
        self.fields["payload"] = _PresentedTextField(required=False)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


class _JsonTitleForm(forms.ModelForm[_NullJsonRow]):
    """The text column ``title`` through a ``forms.JSONField``, typed ``String`` by the column."""

    title = forms.JSONField()

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


#: JSON values a ``forms.JSONField`` reads as JSON text if bound as they are decoded.
_JSON_STRINGS_AND_EMPTIES = [
    pytest.param("hi", id="string"),
    pytest.param('{"a": 1}', id="string-of-json-text"),
    pytest.param("null", id="string-null"),
    pytest.param("", id="empty-string"),
    pytest.param({}, id="empty-object"),
    pytest.param([], id="empty-list"),
]


@pytest.mark.parametrize("sent", _JSON_STRINGS_AND_EMPTIES)
@pytest.mark.parametrize(
    "form_class",
    [
        pytest.param(_PrefixedJsonForm, id="prefixed"),
        pytest.param(_SubclassJsonForm, id="subclass"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_json_form_field_binds_its_presentation_of_the_value_sent(
    form_class: type[forms.BaseForm],
    sent: object,
) -> None:
    """A ``forms.JSONField`` sent a JSON value stores it as sent, under a prefix and subclassed.

    The value is bound as the field's ``prepare_value`` of it, the JSON text an HTML form
    posts, under the key the bound form reads (``row-payload`` for the prefixed form), so a
    JSON string is stored as that string and ``{}`` / ``[]`` as themselves.
    """
    row = _update_omitting(
        _NullJsonRow,
        form_class,
        {"payload": {"k": "v"}},
        sent={"payload": sent},
    )
    assert row == {"title": "New", "payload": sent}


@pytest.mark.parametrize(
    ("sent", "written"),
    [
        pytest.param({"payload": {"a": 1}}, {"a": 1, "decoded": True}, id="sent"),
        pytest.param({}, {"a": 1}, id="omitted"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_json_form_field_parses_its_presentation_with_its_decoder(
    sent: dict[str, object],
    written: object,
) -> None:
    """The field's decoder reads the presentation bound for it, as it reads an HTML post.

    An object sent is bound as its JSON text, which the field's ``to_python`` parses with its
    decoder, so the decoded object is written; an update omitting the field cleans the stored
    object as given (a disabled ``forms.JSONField``'s ``to_python``) and keeps it.
    """
    row = _update_omitting(_NullJsonRow, _DecodingJsonForm, {"payload": {"a": 1}}, sent=sent)
    assert row == {"title": "New", "payload": written}


class _UnreadableJsonField(forms.JSONField):
    """A ``forms.JSONField`` presenting every value as text its ``to_python`` cannot read back."""

    @override
    def prepare_value(self, value: object) -> str:
        return "not json"


class _UnreadableJsonForm(forms.ModelForm[_NullJsonRow]):
    """``payload`` through ``_UnreadableJsonField``."""

    payload = _UnreadableJsonField(required=False)

    class Meta:
        model = _NullJsonRow
        fields = ("title", "payload")


@pytest.mark.parametrize(
    ("sent", "expected", "row"),
    [
        pytest.param(
            {"payload": {"a": 1}},
            {"result": None, "errors": [{"field": "payload", "codes": ["invalid"]}]},
            ("Old", {"k": "v"}),
            id="sent",
        ),
        pytest.param(
            {},
            {"result": {"title": "New"}, "errors": []},
            ("New", {"k": "v"}),
            id="omitted",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_json_form_field_presenting_unreadable_text_refuses_only_a_value_sent(
    sent: dict[str, object],
    expected: dict[str, object],
    row: tuple[str, object],
) -> None:
    """A ``forms.JSONField`` whose ``prepare_value`` its ``to_python`` cannot read refuses a value sent.

    A value sent is bound as the field's ``prepare_value`` of it, which the field cannot parse,
    so the update answers the field's own ``invalid`` error and writes nothing. An update
    omitting the field cleans the stored object as given (a disabled ``forms.JSONField``'s
    ``to_python``), never its presentation, and keeps it.
    """
    with model_tables(_NullJsonRow):
        schema, _create_input, update_input = _keyed_row_schema(_UnreadableJsonForm, _NullJsonRow)
        stored = _NullJsonRow._base_manager.create(title="Old", payload={"k": "v"})
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ title } errors{ field codes } } }",
            variable_values={"id": str(saved_pk(stored)), "d": {"title": "New", **sent}},
        )
        assert res.errors is None, res.errors
        assert res.data == {"updateRow": expected}
        assert list(_NullJsonRow._base_manager.values_list("title", "payload")) == [row]


@pytest.mark.parametrize(
    (
        "form_class",
        "hook",
        "bind",
        "written",
    ),
    [
        pytest.param(_DisabledJsonForm, "copy", {}, "s", id="disabled"),
        pytest.param(_RebuiltTextForm, "copy", {}, "y", id="rebuilt-reads-text"),
        pytest.param(_SubclassJsonForm, "copy", {"payload": '"x"'}, "x", id="hook-copy"),
        pytest.param(_SubclassJsonForm, "in-place", {"payload": '"x"'}, "x", id="hook-in-place"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_json_form_field_leaves_a_value_it_does_not_read_as_bound(
    form_class: type[forms.BaseForm],
    hook: str,
    bind: dict[str, object],
    written: object,
) -> None:
    """A value the bound ``forms.JSONField`` does not read as sent is left as bound.

    A ``disabled`` field reads no data and cleans the stored value; a field an ``__init__``
    rebuilds as a text field (here one presenting values as JSON text) reads the string sent as
    text, never its presentation; and a value a ``get_form_kwargs`` hook binds, in a copy of the
    mapping or in place, is the consumer's JSON text, which the field parses.
    """
    row = _update_omitting(
        _NullJsonRow,
        form_class,
        {"payload": "s"},
        bind=bind,
        hook=hook,
        sent={"payload": "y"},
    )
    assert row == {"title": "New", "payload": written}


@pytest.mark.django_db(transaction=True)
def test_a_json_form_field_typed_string_reads_the_text_sent() -> None:
    """A ``forms.JSONField`` over a text column is typed ``String`` and parses the text sent.

    The client sends the text an HTML form posts, so it is bound as sent: ``'"New"'`` is the
    JSON text of the string ``"New"``, which the field parses and the column stores.
    """
    row = _update_omitting(
        _NullJsonRow,
        _JsonTitleForm,
        {"payload": None},
        title='"New"',
        written_title="New",
    )
    assert row == {"title": "New", "payload": None}


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_column_a_rebound_instance_holds_writes_its_value() -> None:
    """A hook's rebound instance's own value for the omitted ``kind`` is the one written.

    The ``get_form_kwargs`` hook hands the form a fresh copy of the row holding
    ``_Kind.B`` over the stored ``"a"``; the form validates the stored ``"a"``, and
    the instance gets back the value it held when the form was built, the hook's member.
    """
    row = _update_omitting(
        _KindRow,
        _KindForm,
        {"kind": _Kind.A},
        hook="rebind",
        rebound={"kind": _Kind.B},
    )
    assert row == {"title": "New", "kind": "b"}


class FormUnboundedAmount(models.Model):
    """Decimal columns a ``ModelForm`` can carry past PostgreSQL ``numeric``'s format.

    ``amount`` and the nullable ``spare`` have no ``max_digits`` (Django's unconstrained
    ``numeric``, from 6.1), so neither their ``forms.DecimalField`` nor their
    ``DecimalValidator`` holds any digits; ``priced`` is bounded, and its validator counts
    no digit for a zero's positive exponent.
    """

    amount: models.DecimalField[str | float | decimal.Decimal | Combinable, decimal.Decimal] = (
        models.DecimalField(max_digits=None, decimal_places=None)
    )
    spare: models.DecimalField[
        str | float | decimal.Decimal | Combinable | None,
        decimal.Decimal | None,
    ] = models.DecimalField(max_digits=None, decimal_places=None, null=True, blank=True)
    priced: models.DecimalField[
        str | float | decimal.Decimal | Combinable | None,
        decimal.Decimal | None,
    ] = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        app_label = "products"
        managed = False
        db_table = "forms_unbounded_amount"


class UnboundedAmountForm(forms.ModelForm[FormUnboundedAmount]):
    """The ``ModelForm`` Django builds for every column."""

    class Meta:
        model = FormUnboundedAmount
        fields = ("amount", "spare", "priced")


class DeclaredUnboundedAmountForm(forms.ModelForm[FormUnboundedAmount]):
    """A ``ModelForm`` declaring a ``forms.DecimalField`` without ``max_digits`` for each column."""

    amount = forms.DecimalField(max_digits=None, decimal_places=None)
    spare = forms.DecimalField(max_digits=None, decimal_places=None, required=False)
    priced = forms.DecimalField(max_digits=None, decimal_places=None, required=False)

    class Meta:
        model = FormUnboundedAmount
        fields = ("amount", "spare", "priced")


_AMOUNT_FORMS = [
    pytest.param(UnboundedAmountForm, id="auto"),
    pytest.param(DeclaredUnboundedAmountForm, id="declared"),
]

_REQUIRES_UNBOUNDED_DECIMAL = pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="a DecimalField without max_digits is read back from Django 6.1",
)


def _write_amount_via_form(
    amount_form: type[forms.ModelForm[FormUnboundedAmount]],
    operation: str,
    data: dict[str, object],
    pk: object = None,
) -> object:
    """Run ``amount_form``'s ``operation`` with ``data``; its payload."""

    class FormUnboundedAmountT(DjangoType):
        class Meta:
            model = FormUnboundedAmount
            fields = (
                "id",
                "amount",
                "spare",
                "priced",
            )
            primary = True

    class CreateAmount(DjangoModelFormMutation):
        class Meta:
            form_class = amount_form
            operation = "create"
            permission_classes = [AllowAll]

    class UpdateAmount(DjangoModelFormMutation):
        class Meta:
            form_class = amount_form
            operation = "update"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_amount = DjangoMutationField(CreateAmount)
        update_amount = DjangoMutationField(UpdateAmount)

    finalize_django_types()
    del FormUnboundedAmountT
    selection = "{ result { amount } errors { field messages codes } }"
    if operation == "create":
        document = (
            f"mutation($d: {amount_form.__name__}Input!) {{ createAmount(data: $d) {selection} }}"
        )
        variables: dict[str, object] = {"d": data}
    else:
        document = (
            f"mutation($id: ID!, $d: {amount_form.__name__}PartialInput!) "
            f"{{ updateAmount(id: $id, data: $d) {selection} }}"
        )
        variables = {"id": str(pk), "d": data}
    result = _schema(Mutation).execute_sync(document, variable_values=variables)
    assert result.errors is None, result.errors
    assert is_object_dict(result.data), result.data
    return result.data[f"{operation}Amount"]


def _stored_form_amounts() -> list[tuple[object, ...]]:
    """Every ``FormUnboundedAmount`` row's three decimals."""
    return list(
        FormUnboundedAmount.objects.order_by("pk").values_list("amount", "spare", "priced"),
    )


@_REQUIRES_UNBOUNDED_DECIMAL
@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("form_class", _AMOUNT_FORMS)
@pytest.mark.parametrize(("column", "wire"), PAST_NUMERIC)
def test_modelform_write_refuses_a_decimal_past_postgresql_numeric(
    operation: str,
    form_class: type[forms.ModelForm[FormUnboundedAmount]],
    column: str,
    wire: str,
) -> None:
    """A decimal the valid form holds but PostgreSQL cannot bind is the field's error.

    ``is_valid()`` passes it and PostgreSQL's ``numeric_in`` refuses it at the save, a
    ``DataError`` no save mapper owns. The form flavor answers the field's ``invalid``
    error before the save instead, with nothing written.
    """
    with numeric_refusing_postgresql(FormUnboundedAmount):
        pk = (
            saved_pk(FormUnboundedAmount.objects.create(amount=decimal.Decimal(7)))
            if operation == "update"
            else None
        )
        before = _stored_form_amounts()
        payload = _write_amount_via_form(form_class, operation, {"amount": "7", column: wire}, pk)

        assert payload == {
            "result": None,
            "errors": [
                {
                    "field": column,
                    "messages": ["Enter a value the database can represent."],
                    "codes": ["invalid"],
                },
            ],
        }
        assert _stored_form_amounts() == before


@_REQUIRES_UNBOUNDED_DECIMAL
@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("form_class", _AMOUNT_FORMS)
@pytest.mark.parametrize("column", ["amount", "spare", "priced"])
def test_modelform_write_stores_a_decimal_within_postgresql_numeric(
    operation: str,
    form_class: type[forms.ModelForm[FormUnboundedAmount]],
    column: str,
) -> None:
    """A decimal PostgreSQL's ``numeric`` holds is written through the same stand-in."""
    with numeric_refusing_postgresql(FormUnboundedAmount):
        pk = (
            saved_pk(FormUnboundedAmount.objects.create(amount=decimal.Decimal(7)))
            if operation == "update"
            else None
        )
        payload = _write_amount_via_form(
            form_class,
            operation,
            {"amount": "7", column: "12.5"},
            pk,
        )

        assert is_object_dict(payload), payload
        assert payload["errors"] == []
        assert read_attr(FormUnboundedAmount.objects.get(), column) == decimal.Decimal("12.5")


# ---------------------------------------------------------------------------
# A value refused before model validation inside ``is_valid()`` converts or binds it
# (``_unstorable_values_kept_from_checks``), and exceptions ``is_valid()`` raises
# ---------------------------------------------------------------------------

#: The aware datetime a hook answers for ``0001-01-01``: its midnight UTC, whose date under
#: ``America/New_York`` falls in year 0.
_YEAR_ONE_MIDNIGHT_UTC = datetime.datetime(1, 1, 1, tzinfo=datetime.timezone.utc)

#: The input a ``ScalarSpecimen`` create sends.
_SPECIMEN_INPUT: dict[str, object] = {
    "label": "written",
    "occurredOn": "0001-01-01",
    "occurredAt": "2021-06-15T09:30:00+00:00",
    "occurredTime": "09:30:00",
    "externalId": "12345678-1234-5678-1234-567812345678",
}


class _SpecimenForm(forms.ModelForm[scalars_models.ScalarSpecimen]):
    class Meta:
        model = scalars_models.ScalarSpecimen
        fields = (
            "label",
            "occurred_on",
            "occurred_at",
            "occurred_time",
            "external_id",
        )


class _InstantDayForm(_SpecimenForm):
    """``clean_occurred_on`` answers the aware midnight UTC of ``0001-01-01``."""

    def clean_occurred_on(self) -> datetime.datetime:
        return _YEAR_ONE_MIDNIGHT_UTC


class _RefusedLabelInstantDayForm(_InstantDayForm):
    """``_InstantDayForm`` whose ``clean_label`` refuses the label first."""

    def clean_label(self) -> str:
        raise ValidationError("Refused by clean_label().", code="refused")


class _OwnOverflowForm(_SpecimenForm):
    """A form ``clean()`` raising its own ``OverflowError``, naming no column."""

    @override
    def clean(self) -> dict[str, object] | None:
        raise OverflowError("the hook's own arithmetic")


class _InstantDayValueErrorForm(_InstantDayForm):
    """A form ``clean()`` setting the instance's ``occurred_on`` to the hook's value, then raising.

    The instance holds a value the database cannot store when the ``ValueError`` is raised.
    """

    @override
    def clean(self) -> dict[str, object] | None:
        self.instance.occurred_on = _YEAR_ONE_MIDNIGHT_UTC
        raise ValueError("the hook's own failure")


def _create_specimen(
    specimen_form: type[forms.ModelForm[scalars_models.ScalarSpecimen]],
) -> ExecutionResult:
    """Run a ``ModelForm`` create over ``specimen_form`` sending ``_SPECIMEN_INPUT``."""

    class ScalarSpecimenT(DjangoType):
        class Meta:
            model = scalars_models.ScalarSpecimen
            fields = ("label", "occurred_on")
            primary = True

    class CreateSpecimen(DjangoModelFormMutation):
        class Meta:
            form_class = specimen_form
            operation = "create"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_specimen = DjangoMutationField(CreateSpecimen)

    finalize_django_types()
    del ScalarSpecimenT
    return _schema(Mutation).execute_sync(
        f"mutation($d: {specimen_form.__name__}Input!) {{ createSpecimen(data: $d) "
        "{ result { label } errors { field messages codes } } }",
        variable_values={"d": _SPECIMEN_INPUT},
    )


@pytest.mark.django_db
@override_settings(TIME_ZONE="America/New_York")
def test_a_hook_value_the_date_column_cannot_store_is_refused_beside_the_form_s_errors() -> None:
    """A column the instance cannot store is refused before ``clean_fields()`` converts it.

    ``clean_label`` refuses the label, and ``clean_occurred_on``'s aware midnight UTC of
    ``0001-01-01``, whose date under ``America/New_York`` falls in year 0, would make
    ``DateField.to_python`` raise ``OverflowError`` inside ``_post_clean``. The form's own
    error and ``occurred_on``'s ``invalid`` error are answered together, keyed to the input
    fields, with nothing written.
    """
    result = _create_specimen(_RefusedLabelInstantDayForm)

    assert result.errors is None, result.errors
    assert result.data == {
        "createSpecimen": {
            "result": None,
            "errors": [
                {
                    "field": "label",
                    "messages": ["Refused by clean_label()."],
                    "codes": ["refused"],
                },
                {
                    "field": "occurredOn",
                    "messages": ["Enter a value the database can represent."],
                    "codes": ["invalid"],
                },
            ],
        },
    }
    assert not scalars_models.ScalarSpecimen.objects.exists()


@pytest.mark.django_db
@override_settings(TIME_ZONE="America/New_York")
@pytest.mark.parametrize(
    ("form_class", "raised"),
    [
        pytest.param(_OwnOverflowForm, OverflowError, id="own-overflow"),
        pytest.param(_InstantDayValueErrorForm, ValueError, id="another-exception"),
    ],
)
def test_an_exception_naming_no_unstorable_column_propagates_from_is_valid(
    form_class: type[forms.ModelForm[scalars_models.ScalarSpecimen]],
    raised: type[Exception],
) -> None:
    """An exception ``is_valid()`` raises is the application's and propagates.

    A form ``clean()`` raising its own ``OverflowError`` propagates, and so does any other
    exception, even when the instance holds a value the database refuses.
    """
    result = _create_specimen(form_class)

    assert result.errors is not None
    assert [type(error.original_error) for error in result.errors] == [raised]
    assert not scalars_models.ScalarSpecimen.objects.exists()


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


class _UniqueAmountColumns(models.Model):
    """A bounded ``amount`` beside the ``other`` and ``flag`` a uniqueness rule reads."""

    amount: _Amount = models.DecimalField(max_digits=20, decimal_places=4)
    other: _Int = models.IntegerField(default=0)
    flag: _Bool = models.BooleanField(default=True)

    class Meta:
        abstract = True


class _PairUniqueAmount(_UniqueAmountColumns):
    """``amount`` unique together with ``other`` through a two-field ``UniqueConstraint``."""

    class Meta(_UniqueAmountColumns.Meta):
        app_label = "products"
        managed = False
        db_table = "forms_pair_unique_amount"
        constraints = (
            models.UniqueConstraint(
                fields=("amount", "other"),
                name="forms_pair_unique_amount_key",
            ),
        )


class _ConditionalUniqueAmount(_UniqueAmountColumns):
    """``amount`` unique among the ``flag`` rows through a conditional ``UniqueConstraint``."""

    class Meta(_UniqueAmountColumns.Meta):
        app_label = "products"
        managed = False
        db_table = "forms_conditional_unique_amount"
        constraints = (
            models.UniqueConstraint(
                fields=("amount",),
                condition=models.Q(flag=True),
                name="forms_conditional_unique_amount_key",
            ),
        )


class _TogetherUniqueAmount(_UniqueAmountColumns):
    """``amount`` unique together with ``other`` through ``unique_together``."""

    class Meta(_UniqueAmountColumns.Meta):
        app_label = "products"
        managed = False
        db_table = "forms_together_unique_amount"
        unique_together = (("amount", "other"),)


class _PairUniqueAmountForm(forms.ModelForm[_PairUniqueAmount]):
    class Meta:
        model = _PairUniqueAmount
        fields = ("amount", "other", "flag")


class _ConditionalUniqueAmountForm(forms.ModelForm[_ConditionalUniqueAmount]):
    class Meta:
        model = _ConditionalUniqueAmount
        fields = ("amount", "other", "flag")


class _TogetherUniqueAmountForm(forms.ModelForm[_TogetherUniqueAmount]):
    class Meta:
        model = _TogetherUniqueAmount
        fields = ("amount", "other", "flag")


#: Each uniqueness shape over ``amount``: its model and the ``ModelForm`` writing it.
_UNIQUE_AMOUNT_SHAPES = [
    pytest.param(_PairUniqueAmount, _PairUniqueAmountForm, id="two-field-constraint"),
    pytest.param(
        _ConditionalUniqueAmount,
        _ConditionalUniqueAmountForm,
        id="conditional-constraint",
    ),
    pytest.param(_TogetherUniqueAmount, _TogetherUniqueAmountForm, id="unique-together"),
]


def _write_via_form(
    model_class: type[_M],
    writing_form: type[forms.ModelForm[_M]],
    data: dict[str, object],
    pk: object = None,
    get_form_hook: Callable[[forms.ModelForm[_M]], None] | None = None,
) -> object:
    """Run ``writing_form``'s create (``pk`` ``None``) or update of ``pk``; its payload.

    ``get_form_hook`` is handed each form the mutation's ``get_form`` builds.
    """

    class RowT(DjangoType):
        class Meta:
            model = model_class
            fields = ("id",)
            primary = True

    class WriteRow(DjangoModelFormMutation):
        class Meta:
            form_class = writing_form
            operation = "create" if pk is None else "update"
            permission_classes = [AllowAll]

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[_M]:
            form = require_instance(
                super().get_form(info, data=data, files=files, instance=instance),
                writing_form,
            )
            if get_form_hook is not None:
                get_form_hook(form)
            return form

    @strawberry.type
    class Mutation:
        write_row = DjangoMutationField(WriteRow)

    finalize_django_types()
    del RowT
    selection = "{ result { id } errors { field messages codes } }"
    if pk is None:
        document = (
            f"mutation($d: {writing_form.__name__}Input!) {{ writeRow(data: $d) {selection} }}"
        )
        variables: dict[str, object] = {"d": data}
    else:
        document = (
            f"mutation($id: ID!, $d: {writing_form.__name__}PartialInput!) "
            f"{{ writeRow(id: $id, data: $d) {selection} }}"
        )
        variables = {"id": str(pk), "d": data}
    result = _schema(Mutation).execute_sync(document, variable_values=variables)
    assert result.errors is None, result.errors
    return json_at(result.data, "writeRow")


def _unstorable_payload(field: str) -> dict[str, object]:
    """The payload refusing ``field`` with its ``invalid`` storability error."""
    return {
        "result": None,
        "errors": [
            {
                "field": field,
                "messages": ["Enter a value the database can represent."],
                "codes": ["invalid"],
            },
        ],
    }


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(("model_class", "form_class"), _UNIQUE_AMOUNT_SHAPES)
def test_decimal_past_postgresql_numeric_is_refused_before_its_uniqueness_check(
    operation: str,
    model_class: type[models.Model],
    form_class: type[forms.ModelForm[models.Model]],
) -> None:
    """A decimal ``numeric`` refuses is ``amount``'s error before a uniqueness check binds it.

    ``amount``'s bounded ``DecimalValidator`` counts no digit for a zero's positive exponent,
    so the form is valid while PostgreSQL refuses the bind: the uniqueness check inside
    ``is_valid()`` would raise its ``DataError`` (a two-field ``UniqueConstraint``,
    ``unique_together``) or read it as a violation, the ``"__all__"`` answer (a conditional
    ``UniqueConstraint``). The form answers ``amount``'s ``invalid`` error instead, with
    nothing written. Two guards in ``_unstorable_values_kept_from_checks`` hold it in series:
    the refused column is added as the form's error, which Django's own validation
    exclusions then leave out of the check, and it joins the ``exclude`` each check is
    handed. A decimal ``numeric`` holds is written
    (``test_decimal_postgresql_numeric_holds_is_written_through_its_uniqueness_check``).
    """
    with numeric_refusing_postgresql(model_class):
        pk = (
            saved_pk(model_class._default_manager.create(amount=decimal.Decimal(7), other=1))
            if operation == "update"
            else None
        )
        before = list(model_class._default_manager.values_list("amount", flat=True))
        payload = _write_via_form(
            model_class,
            form_class,
            {"amount": "0E+1073741824", "other": 1, "flag": True},
            pk,
        )
        amounts = list(model_class._default_manager.values_list("amount", flat=True))

    assert payload == _unstorable_payload("amount")
    assert amounts == before


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(("model_class", "form_class"), _UNIQUE_AMOUNT_SHAPES)
def test_decimal_postgresql_numeric_holds_is_written_through_its_uniqueness_check(
    operation: str,
    model_class: type[models.Model],
    form_class: type[forms.ModelForm[models.Model]],
) -> None:
    """A decimal PostgreSQL's ``numeric`` holds passes the uniqueness check and is written."""
    with numeric_refusing_postgresql(model_class):
        pk = (
            saved_pk(model_class._default_manager.create(amount=decimal.Decimal(7), other=1))
            if operation == "update"
            else None
        )
        payload = _write_via_form(
            model_class,
            form_class,
            {"amount": "12.5", "other": 1, "flag": True},
            pk,
        )
        amounts = list(model_class._default_manager.values_list("amount", flat=True))

    assert json_at(payload, "errors") == []
    assert amounts == [decimal.Decimal("12.5")]


class _CountedUniqueTime(models.Model):
    """An unmanaged row with a unique ``opened`` whose model validation hooks record each call.

    ``calls`` holds, per hook, the ``exclude`` of each call, sorted.
    """

    calls: ClassVar[dict[str, list[list[str]]]] = {}
    #: The time a model ``clean()`` sets on ``opened`` after ``clean_fields()`` ran, if any.
    clean_sets: ClassVar[datetime.time | None] = None

    label: _Text = models.TextField()
    opened: _Time = models.TimeField(unique=True)

    class Meta:
        app_label = "products"
        managed = False
        db_table = "forms_counted_unique_time"

    def _record(self, hook: str, exclude: Iterable[str] | None) -> None:
        type(self).calls.setdefault(hook, []).append(sorted(exclude or ()))

    @override
    def clean(self) -> None:
        clean_sets = type(self).clean_sets
        if clean_sets is not None:
            self.opened = clean_sets

    @override
    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        self._record("clean_fields", exclude)
        super().clean_fields(exclude=exclude)

    @override
    def validate_unique(self, exclude: Collection[str] | None = None) -> None:
        self._record("validate_unique", exclude)
        super().validate_unique(exclude=exclude)

    @override
    def validate_constraints(self, exclude: Collection[str] | None = None) -> None:
        self._record("validate_constraints", exclude)
        super().validate_constraints(exclude=exclude)


class _CountedUniqueTimeForm(forms.ModelForm[_CountedUniqueTime]):
    class Meta:
        model = _CountedUniqueTime
        fields = ("label", "opened")


class _NoSuperCleanForm(_CountedUniqueTimeForm):
    """A form ``clean()`` skipping ``super().clean()``: ``ModelForm`` runs no uniqueness check."""

    @override
    def clean(self) -> dict[str, object] | None:
        return self.cleaned_data


class _UnfieldedOpenedForm(forms.ModelForm[_CountedUniqueTime]):
    """A form with no ``opened`` field whose ``clean()`` sets the column to an aware time.

    Its ``validate_unique()`` checks the instance with no ``exclude``, so the check meets a
    refused column the form declares no field for.
    """

    class Meta:
        model = _CountedUniqueTime
        fields = ("label",)

    @override
    def clean(self) -> dict[str, object] | None:
        cleaned = super().clean()
        aware = datetime.time(9, 30, tzinfo=datetime.timezone.utc)
        self.cleaned_data["opened"] = aware
        self.instance.opened = aware
        return cleaned

    @override
    def validate_unique(self) -> None:
        try:
            self.instance.validate_unique()
        except ValidationError as error:
            self.add_error(None, error)


#: The model validation hooks ``_post_clean`` reaches on every supported Django.
_CHECKS = ("clean_fields", "validate_unique", "validate_constraints")


def _opened_excluded_per_call(calls: dict[str, list[list[str]]]) -> dict[str, list[bool]]:
    """Per recorded hook, whether each call's ``exclude`` named ``opened``."""
    return {
        hook: [("opened" in exclude) for exclude in excludes] for hook, excludes in calls.items()
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
def test_model_validation_overrides_run_once_with_the_refused_column_excluded() -> None:
    """A model's own ``clean_fields``, ``validate_unique`` and ``validate_constraints`` run once.

    Each runs once with the value refused, so no consumer override is skipped; the refused
    ``opened`` is in the ``exclude`` each is handed, so neither ``clean_fields()`` converts
    it nor ``validate_unique()`` binds it, and its ``invalid`` error is the answer. A stored
    value runs each once with ``opened`` validated
    (``test_model_validation_overrides_run_once_over_a_stored_value``).
    """
    _CountedUniqueTime.calls = {}
    with model_tables(_CountedUniqueTime):
        payload = _write_via_form(
            _CountedUniqueTime,
            _CountedUniqueTimeForm,
            {"label": "row", "opened": "09:30:00+02:00"},
        )
        rows = _CountedUniqueTime.objects.count()

    assert _opened_excluded_per_call(_CountedUniqueTime.calls) == {
        check: [True] for check in _CHECKS
    }
    assert payload == _unstorable_payload("opened")
    assert rows == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
def test_model_validation_overrides_run_once_over_a_stored_value() -> None:
    """Each model validation override runs once over a stored value, ``opened`` not excluded."""
    _CountedUniqueTime.calls = {}
    with model_tables(_CountedUniqueTime):
        payload = _write_via_form(
            _CountedUniqueTime,
            _CountedUniqueTimeForm,
            {"label": "row", "opened": "09:30:00"},
        )
        rows = _CountedUniqueTime.objects.count()

    assert _opened_excluded_per_call(_CountedUniqueTime.calls) == {
        check: [False] for check in _CHECKS
    }
    assert json_at(payload, "errors") == []
    assert rows == 1


def _write_with_own_validate_unique(sent: str) -> tuple[object, list[list[str]]]:
    """Write ``opened`` as ``sent`` through a ``get_form`` hook setting its own ``validate_unique``.

    Asserts the hook's method stays set on the one form's instance and is the only one; returns
    the payload and the ``exclude`` of each call the hook's ``validate_unique`` saw.
    """
    seen: list[list[str]] = []
    forms_built: list[forms.ModelForm[_CountedUniqueTime]] = []

    def own_validate_unique(exclude: Collection[str] | None = None) -> None:
        seen.append(sorted(exclude or ()))

    def set_own_validate_unique(form: forms.ModelForm[_CountedUniqueTime]) -> None:
        form.instance.validate_unique = own_validate_unique
        forms_built.append(form)

    _CountedUniqueTime.calls = {}
    with model_tables(_CountedUniqueTime):
        payload = _write_via_form(
            _CountedUniqueTime,
            _CountedUniqueTimeForm,
            {"label": "row", "opened": sent},
            get_form_hook=set_own_validate_unique,
        )
    [form] = forms_built
    namespace = vars(form.instance)
    assert namespace["validate_unique"] is own_validate_unique
    assert "validate_unique" not in _CountedUniqueTime.calls
    assert [name for name in ("clean_fields", "validate_constraints") if name in namespace] == []
    return payload, seen


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
def test_a_validate_unique_a_get_form_hook_sets_runs_and_is_kept_over_a_stored_value() -> None:
    """A ``validate_unique`` a ``get_form`` hook sets on the instance runs once and stays set.

    The storability check runs before it for the length of ``is_valid()`` and is removed
    after, leaving the hook's own attribute on the instance; over a stored value the hook's
    method is handed an ``exclude`` without ``opened`` and the row is written.
    """
    payload, seen = _write_with_own_validate_unique("09:30:00")
    assert [("opened" in exclude) for exclude in seen] == [False]
    assert json_at(payload, "errors") == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
def test_a_validate_unique_a_get_form_hook_sets_on_the_instance_runs_and_is_kept() -> None:
    """A hook's own ``validate_unique`` runs once with a refused ``opened`` excluded, and stays.

    The aware time SQLite cannot store is ``opened``'s ``invalid`` error; the hook's method
    still runs once, handed an ``exclude`` naming ``opened``, and stays set on the instance.
    ``opened`` reaches that ``exclude`` two ways in series
    (``_unstorable_values_kept_from_checks``): as the form error Django's validation
    exclusions leave out, and as a refused column the shadowed check adds.
    Over a stored value it runs with ``opened`` validated
    (``test_a_validate_unique_a_get_form_hook_sets_runs_and_is_kept_over_a_stored_value``).
    """
    payload, seen = _write_with_own_validate_unique("09:30:00+02:00")
    assert [("opened" in exclude) for exclude in seen] == [True]
    assert payload == _unstorable_payload("opened")


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
@pytest.mark.parametrize(
    ("sent", "clean_sets"),
    [
        pytest.param("09:30:00+02:00", None, id="sent"),
        pytest.param(
            "09:30:00",
            datetime.time(9, 30, tzinfo=datetime.timezone.utc),
            id="model-clean-sets-it",
        ),
    ],
)
def test_a_form_clean_skipping_super_still_refuses_the_unstorable_value(
    sent: str,
    clean_sets: datetime.time | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A form ``clean()`` skipping ``super().clean()`` runs no uniqueness check, yet refuses.

    ``ModelForm`` then calls no ``validate_unique()`` (nor, on Django 6,
    ``validate_constraints()``). An aware time sent is refused before ``clean_fields()``
    converts it; one a model ``clean()`` sets after ``clean_fields()`` ran is refused by the
    check after ``is_valid()``. Either is ``opened``'s ``invalid`` error, with nothing
    written.
    """
    _CountedUniqueTime.calls = {}
    monkeypatch.setattr(_CountedUniqueTime, "clean_sets", clean_sets)
    with model_tables(_CountedUniqueTime):
        payload = _write_via_form(
            _CountedUniqueTime,
            _NoSuperCleanForm,
            {"label": "row", "opened": sent},
        )
        rows = _CountedUniqueTime.objects.count()

    assert "validate_unique" not in _CountedUniqueTime.calls
    assert payload == _unstorable_payload("opened")
    assert rows == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite cannot store an aware time")
def test_a_refused_column_without_a_form_field_is_answered_after_is_valid() -> None:
    """A refused column the form declares no field for is excluded, then answered by its name.

    ``_UnfieldedOpenedForm.clean()`` sets ``opened``, a column with no form field, and its
    ``validate_unique()`` checks the instance with no ``exclude``: the column joins the
    ``exclude`` the check runs with, never added as a form error (the form has no field to
    carry it), and the check after ``is_valid()`` answers ``opened``'s ``invalid`` error
    under the column's own name, with nothing written.
    """
    _CountedUniqueTime.calls = {}
    with model_tables(_CountedUniqueTime):
        payload = _write_via_form(_CountedUniqueTime, _UnfieldedOpenedForm, {"label": "row"})
        rows = _CountedUniqueTime.objects.count()

    assert [("opened" in exclude) for exclude in _CountedUniqueTime.calls["validate_unique"]] == [
        True,
    ]
    assert payload == _unstorable_payload("opened")
    assert rows == 0


# ---------------------------------------------------------------------------
# An update disables each field its input omits (``_disable_omitted``)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_update_writes_a_consumer_initial_for_an_omitted_field() -> None:
    """A ``get_form_kwargs`` ``initial=`` for an omitted field is cleaned and written.

    The omitted field is disabled, so Django cleans its initial: the consumer's value, which
    replaces the stored one ``ModelForm`` reads off the row.
    """
    row = _update_omitting(
        _KeptRow,
        _KeptNoteForm,
        {"note": "stored"},
        bind={"note": "from-initial"},
        hook="initial",
    )
    assert row["note"] == "from-initial"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("kind", list(_HOOK_BOUND_PARTS))
def test_update_writes_the_parts_a_hook_binds_for_an_omitted_field(kind: str, mode: str) -> None:
    """A value a hook binds under an omitted field's widget part keys is cleaned and written.

    The field is disabled only where the bound form holds nothing under any key it reads
    (``_binds_nothing``), so parts a ``get_form_kwargs`` binds under a
    ``SplitDateTimeWidget``'s or ``SelectDateWidget``'s own keys are the consumer's value and
    replace the stored one; sync and async.
    """
    column, form_field, bind, written = _HOOK_BOUND_PARTS[kind]()
    stored = _STAMP if isinstance(column, models.DateTimeField) else datetime.date(2020, 5, 6)
    model_class = _keyed_row_model("HookPartsUpdateRow", value=column)
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", form_field),
            operation="update",
            data={"title": "New"},
            stored={"value": stored},
            mode=mode,
            bind=bind,
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", written)]


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_field_whose_clean_refuses_its_python_initial_raises() -> None:
    """A consumer field whose ``clean()`` cannot take its own Python initial raises.

    Django hands a disabled field's ``clean()`` the initial as the stored Python value, never
    its ``prepare_value`` text: ``_JsonTextField`` reads text as JSON, so the stored object's
    ``str()`` is no JSON and ``json.loads`` raises, the application's exception, at the top
    level. Nothing is written.
    """
    with model_tables(_NullJsonRow):
        schema, _create_input, update_input = _keyed_row_schema(_JsonTextForm, _NullJsonRow)
        row = _NullJsonRow._base_manager.create(title="Old", payload={"k": "v"})
        res = schema.execute_sync(
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ title } errors{ field codes } } }",
            variable_values={"id": str(saved_pk(row)), "d": {"title": "New"}},
        )
        assert res.data is None
        assert [error.message for error in res.errors or []] == [
            "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
        ]
        assert list(_NullJsonRow._base_manager.values_list("title", "payload")) == [
            ("Old", {"k": "v"}),
        ]


class _UnitWidget(forms.TextInput):
    """A widget reading its value under ``<name>_unit``, a key no other widget names."""

    @override
    def value_from_datadict(
        self,
        data: Mapping[str, object],
        files: Mapping[str, object],
        name: str,
    ) -> object:
        return data.get(f"{name}_unit")


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_field_under_a_widget_reading_another_key_keeps_it() -> None:
    """An omitted required field under a widget reading another key keeps its stored value.

    The field is disabled, so Django cleans its initial and never asks the widget for data.
    """
    model_class = _keyed_row_model("UnitRow", value=models.FloatField())
    with model_tables(model_class):
        payload = _write_keyed_row(
            model_class,
            _keyed_row_form(model_class, "value", forms.FloatField(widget=_UnitWidget())),
            operation="update",
            data={"title": "New"},
            stored={"value": 2.5},
            mode="sync",
        )
        assert payload == {"result": {"title": "New"}, "errors": []}
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 2.5)]


@pytest.mark.django_db(transaction=True)
def test_update_disables_an_omitted_field_on_its_own_bound_form_alone() -> None:
    """Disabling an omitted field touches only that request's form: the next update sends it.

    Django deep-copies the class's ``base_fields`` into each form, so the first update's
    disabled ``value`` leaves the class field enabled, and a second update through the same
    mutation that sends ``value`` writes it.
    """
    model_class = _keyed_row_model("TwiceRow", value=models.IntegerField())
    form_class = _keyed_row_form(model_class, "value", forms.IntegerField())
    with model_tables(model_class):
        schema, _create_input, update_input = _keyed_row_schema(form_class, model_class)
        row = model_class._base_manager.create(title="Old", value=1)
        query = (
            f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
            "result{ title } errors{ field codes } } }"
        )
        results = [
            schema.execute_sync(query, variable_values={"id": str(saved_pk(row)), "d": data})
            for data in ({"title": "One"}, {"title": "Two", "value": 7})
        ]
        assert [(res.errors, res.data) for res in results] == [
            (None, {"updateRow": {"result": {"title": "One"}, "errors": []}}),
            (None, {"updateRow": {"result": {"title": "Two"}, "errors": []}}),
        ]
        assert list(model_class._base_manager.values_list("title", "value")) == [("Two", 7)]
        class_field = dict_of(read_attr(form_class, "base_fields"))["value"]
        assert require_instance(class_field, forms.Field).disabled is False


def _hooked_media_schema(
    *,
    data: Mapping[str, object],
    files: Mapping[str, object],
) -> tuple[strawberry.Schema, type[DjangoType]]:
    """An ``updateMedia`` over ``label`` / ``optional_attachment`` whose hook adds ``data`` / ``files``."""

    class MediaForm(forms.ModelForm[scalars_models.MediaSpecimen]):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("label", "optional_attachment")

    class MediaT(DjangoType, relay.Node):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("id", "label")
            primary = True

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = MediaForm
            operation = "update"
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
            kwargs["data"] = {**data, **hook_data}
            kwargs["files"] = {**files, **hook_files}
            return kwargs

    hook_data, hook_files = dict(data), dict(files)

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    finalize_django_types()
    return _schema(Mutation), MediaT


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "upload", "written"),
    [
        pytest.param({"optional_attachment-clear": "on"}, False, "", id="clear-key"),
        pytest.param({}, True, "scalar_media/files/hooked.txt", id="hooked-file"),
    ],
)
def test_update_omitting_a_file_field_reads_what_a_hook_binds_for_it(
    tmp_path: Path,
    data: dict[str, object],
    written: str,
    *,
    upload: bool,
) -> None:
    """An omitted file field is never disabled: a hook's clear key or upload is read.

    ``ClearableFileInput`` reads ``<name>-clear``, so a hook binding it clears the optional
    file; a hook binding an upload under ``files`` writes it. File fields keep reading the
    bound form, as Django cleans a disabled one's initial through ``to_python``.
    """
    files = {"optional_attachment": SimpleUploadedFile("hooked.txt", b"x")} if upload else {}
    storages = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    schema, media_type = _hooked_media_schema(data=data, files=files)
    specimen = _stored_media_specimen()
    with override_settings(STORAGES=storages):
        res = schema.execute_sync(
            _UPDATE_MEDIA,
            variable_values={
                "id": global_id_for(media_type, saved_pk(specimen)),
                "d": {"label": "renamed"},
            },
        )
    assert res.errors is None, res.errors
    assert json_at(res.data, "updateMedia", "errors") == []
    specimen.refresh_from_db()
    assert (specimen.label, specimen.optional_attachment.name) == ("renamed", written)


class _WindowRow(models.Model):
    """An unmanaged ``lo`` .. ``hi`` window whose model ``clean()`` keys an error to each end."""

    title: _Text = models.TextField()
    lo: _Int = models.IntegerField()
    hi: _Int = models.IntegerField()

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"

    @override
    def clean(self) -> None:
        if self.lo > self.hi:
            raise ValidationError({"hi": "hi must be at least lo", "lo": "lo must be at most hi"})


class _WindowForm(forms.ModelForm[_WindowRow]):
    class Meta:
        model = _WindowRow
        fields = ("title", "lo", "hi")


class _WidthForm(_WindowForm):
    """A form ``clean()`` reading both ends from ``cleaned_data``, an omitted one included."""

    @override
    def clean(self) -> dict[str, object] | None:
        cleaned = super().clean()
        values = dict_of(cleaned)
        if require_instance(values["hi"], int) - require_instance(values["lo"], int) > 10:
            raise ValidationError("The window is wider than 10.")
        return cleaned


def _update_row_payload(
    form_class: type[forms.BaseForm],
    model_class: type[models.Model],
    row: models.Model,
    data: dict[str, object],
) -> object:
    """Run ``form_class``'s update of ``row`` with ``data``; its payload."""
    schema, _create_input, update_input = _keyed_row_schema(form_class, model_class)
    res = schema.execute_sync(
        f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
        "result{ title } errors{ field messages codes } } }",
        variable_values={"id": str(saved_pk(row)), "d": data},
    )
    assert res.errors is None, res.errors
    return json_at(res.data, "updateRow")


@pytest.mark.django_db(transaction=True)
def test_update_answers_a_model_clean_error_keyed_to_an_omitted_field() -> None:
    """A model ``clean()`` error keyed to an omitted field is that field's error.

    The omitted ``hi`` stays on the form, disabled, so ``Model.clean()``'s error keyed to it
    lands on its form field beside ``lo``'s, as a complete form answers it.
    """
    with model_tables(_WindowRow):
        row = _WindowRow._base_manager.create(title="Old", lo=1, hi=5)
        payload = _update_row_payload(_WindowForm, _WindowRow, row, {"lo": 9})
        assert payload == {
            "result": None,
            "errors": [
                {"field": "hi", "messages": ["hi must be at least lo"], "codes": []},
                {"field": "lo", "messages": ["lo must be at most hi"], "codes": []},
            ],
        }
        assert list(_WindowRow._base_manager.values_list("lo", "hi")) == [(1, 5)]


@pytest.mark.django_db(transaction=True)
def test_update_form_clean_reads_an_omitted_fields_stored_value() -> None:
    """A form ``clean()`` reading ``cleaned_data`` of an omitted field gets its stored value.

    ``_WidthForm`` bounds ``hi - lo``; the update sends ``lo`` alone, so ``hi`` is the stored
    5 and a window of 3 is written. A wider window is refused by the same stored value
    (``test_update_form_clean_refuses_by_an_omitted_fields_stored_value``).
    """
    with model_tables(_WindowRow):
        row = _WindowRow._base_manager.create(title="Old", lo=1, hi=5)
        payload = _update_row_payload(_WidthForm, _WindowRow, row, {"lo": 2})
        assert json_at(payload, "errors") == []
        assert list(_WindowRow._base_manager.values_list("lo", "hi")) == [(2, 5)]


@pytest.mark.django_db(transaction=True)
def test_update_form_clean_refuses_by_an_omitted_fields_stored_value() -> None:
    """A form ``clean()`` refusing by an omitted field's stored value answers its error.

    With ``hi`` the stored 5, a sent ``lo`` of -20 makes the window wider than 10, so
    ``_WidthForm.clean()`` answers its ``__all__`` error and nothing is written.
    """
    with model_tables(_WindowRow):
        row = _WindowRow._base_manager.create(title="Old", lo=1, hi=5)
        payload = _update_row_payload(_WidthForm, _WindowRow, row, {"lo": -20})
        assert json_at(payload, "errors") == [
            {"field": "__all__", "messages": ["The window is wider than 10."], "codes": []},
        ]
        assert list(_WindowRow._base_manager.values_list("lo", "hi")) == [(1, 5)]


class _PairRow(models.Model):
    """An unmanaged row unique on ``(title, code)``."""

    title: _Text = models.TextField()
    code: _Text = models.TextField()

    class Meta:
        managed = False
        app_label = "test_forms_kept_columns"
        unique_together = (("title", "code"),)


class _PairForm(forms.ModelForm[_PairRow]):
    class Meta:
        model = _PairRow
        fields = ("title", "code")
        error_messages = {
            NON_FIELD_ERRORS: {"unique_together": "That pair is taken."},
        }


class _PairOwnUniqueForm(_PairForm):
    """A form ``validate_unique()`` override keying its own error to ``code``."""

    @override
    def validate_unique(self) -> None:
        self.add_error("code", "Pick another code.")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_class", "error"),
    [
        pytest.param(
            _PairForm,
            {
                "field": "__all__",
                "messages": ["That pair is taken."],
                "codes": ["unique_together"],
            },
            id="meta-error-messages",
        ),
        pytest.param(
            _PairOwnUniqueForm,
            {"field": "code", "messages": ["Pick another code."], "codes": []},
            id="validate-unique-override",
        ),
    ],
)
def test_update_uniqueness_between_a_sent_and_an_omitted_field_runs_through_the_form(
    form_class: type[forms.ModelForm[_PairRow]],
    error: dict[str, object],
) -> None:
    """A sent ``title`` colliding with another row through the omitted ``code`` is the form's.

    The omitted ``code`` stays on the form, disabled, so the collision is checked by the
    form's own ``validate_unique()``: ``Meta.error_messages`` words Django's error, and a
    consumer override replaces the check.
    """
    with model_tables(_PairRow):
        _PairRow._base_manager.create(title="Taken", code="x")
        row = _PairRow._base_manager.create(title="Mine", code="x")
        payload = _update_row_payload(form_class, _PairRow, row, {"title": "Taken"})
        assert payload == {"result": None, "errors": [error]}
        assert sorted(_PairRow._base_manager.values_list("title", flat=True)) == ["Mine", "Taken"]


def _hooked_update_schema(
    form_class: type[forms.BaseForm],
    model_class: type[models.Model],
    hooks: Mapping[str, object],
) -> tuple[strawberry.Schema, str]:
    """A non-Relay primary + an update over ``form_class`` carrying ``hooks``; the input name."""
    type(
        "HookedRowT",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": ("id", "title")})},
    )
    meta = type(
        "Meta",
        (),
        {"form_class": form_class, "operation": "update", "permission_classes": []},
    )
    update = type("UpdateRow", (DjangoModelFormMutation,), {"Meta": meta, **hooks})

    @strawberry.type
    class Mutation:
        update_row = DjangoMutationField(update)

    finalize_django_types()
    return _schema(Mutation), require_instance(update._input_class, type).__name__


def _run_hooked_update(
    schema: strawberry.Schema,
    update_input: str,
    row: models.Model,
    data: dict[str, object],
) -> ExecutionResult:
    return schema.execute_sync(
        f"mutation($id: ID!, $d: {update_input}!){{ updateRow(id:$id, data:$d){{ "
        "result{ title } errors{ field messages codes } } }",
        variable_values={"id": str(saved_pk(row)), "d": data},
    )


#: A field object a ``get_form`` hook installs on every form it builds, shared across requests.
_SHARED_VALUE_FIELD = forms.IntegerField()


class _SharedValueForm(forms.ModelForm[models.Model]):
    """A form over ``title`` / ``value`` whose ``save()`` refuses the title ``"Boom"``."""

    @override
    def save(self, commit: bool = True) -> models.Model:
        if dict_of(self.cleaned_data).get("title") == "Boom":
            raise ValueError("The save refused the row.")
        return super().save(commit)


def _install_shared_value_field(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> forms.BaseForm:
    form = DjangoModelFormMutation.get_form(self, info, data=data, files=files, instance=instance)
    form.fields["value"] = _SHARED_VALUE_FIELD
    return form


def _first_written() -> tuple[list[str], object]:
    """The first update's answer when it writes: its title, no error."""
    return [], {"updateRow": {"result": {"title": "One"}, "errors": []}}


def _first_invalid() -> tuple[list[str], object]:
    """The first update's answer when its empty title fails validation: Django's ``required``."""
    required = str(forms.Field.default_error_messages["required"])
    error = {"field": "title", "messages": [required], "codes": ["required"]}
    return [], {"updateRow": {"result": None, "errors": [error]}}


def _first_raised() -> tuple[list[str], object]:
    """The first update's answer when its ``save()`` raises: the exception, no payload."""
    return ["The save refused the row."], None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("first", "answer"),
    [
        pytest.param({"title": "One"}, _first_written, id="first-written"),
        pytest.param({"title": ""}, _first_invalid, id="first-invalid"),
        pytest.param({"title": "Boom"}, _first_raised, id="first-save-raises"),
    ],
)
def test_update_enables_a_shared_field_object_again_after_its_write(
    first: dict[str, object],
    answer: Callable[[], tuple[list[str], object]],
) -> None:
    """A field object a ``get_form`` hook shares is enabled again however the write ends.

    The first update omits ``value``, so the shared field object is disabled for its form;
    whether that write succeeds, fails validation or its ``save()`` raises, the object is
    enabled again after it, so a second update sending ``value`` writes the value sent.
    """
    _SHARED_VALUE_FIELD.disabled = False
    model_class = _keyed_row_model("SharedFieldRow", value=models.IntegerField())
    form_class = type(
        "SharedValueForm",
        (_SharedValueForm,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": ("title", "value")})},
    )
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form": _install_shared_value_field},
        )
        row = model_class._base_manager.create(title="Old", value=1)
        res = _run_hooked_update(schema, update_input, row, first)
        assert ([error.message for error in res.errors or []], res.data) == answer()
        assert _SHARED_VALUE_FIELD.disabled is False
        res = _run_hooked_update(schema, update_input, row, {"title": "Two", "value": 7})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert list(model_class._base_manager.values_list("title", "value")) == [("Two", 7)]
        assert _SHARED_VALUE_FIELD.disabled is False


def _read_value_bound_field(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> forms.BaseForm:
    form = DjangoModelFormMutation.get_form(self, info, data=data, files=files, instance=instance)
    _ = form["value"]
    return form


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_field_whose_bound_field_a_hook_read_keeps_it() -> None:
    """A ``get_form`` hook reading ``form["value"]`` caches its bound field; omitted, it is kept.

    The omitted field object itself is disabled, so the bound field Django cached for it
    cleans the stored value, never the empty data.
    """
    model_class = _keyed_row_model("ReadBoundRow", value=models.IntegerField(null=True))
    form_class = _keyed_row_form(model_class, "value", forms.IntegerField(required=False))
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form": _read_value_bound_field},
        )
        row = model_class._base_manager.create(title="Old", value=3)
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 3)]


def _bind_no_data(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> dict[str, object]:
    kwargs = DjangoModelFormMutation.get_form_kwargs(
        self,
        info,
        data=data,
        files=files,
        instance=instance,
    )
    kwargs["data"] = None
    return kwargs


@pytest.mark.django_db(transaction=True)
def test_update_hook_binding_no_data_refuses_the_sent_field_and_keeps_the_omitted_one() -> None:
    """A ``get_form_kwargs`` binding ``data=None`` leaves the sent ``title`` unbound.

    Django binds the form through ``files``, so the sent ``title`` reads nothing and is its
    ``required`` error, while the omitted ``value`` is disabled and cleans its stored value;
    nothing is written.
    """
    model_class = _keyed_row_model("NoDataRow", value=models.IntegerField())
    form_class = _keyed_row_form(model_class, "value", forms.IntegerField())
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form_kwargs": _bind_no_data},
        )
        row = model_class._base_manager.create(title="Old", value=3)
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == [
            {"field": "title", "messages": ["This field is required."], "codes": ["required"]},
        ]
        assert list(model_class._base_manager.values_list("title", "value")) == [("Old", 3)]


@pytest.mark.django_db
def test_partial_update_refuses_an_omitted_relation_whose_form_key_is_empty() -> None:
    """An omitted relation whose related row's form key is ``""`` is refused, never cleared.

    ``Loan.patron`` stores the patron pk and the field resolves its choice by ``name``, so
    the omitted field's initial is the related patron's name, ``""``, which
    ``ModelChoiceField`` reads as no choice: the field's own ``invalid_choice`` error, the
    relation kept and nothing written.
    """
    shelf = library_models.Shelf.objects.create(
        code=_uniq("Sh"),
        branch=library_models.Branch.objects.create(name=_uniq("Br")),
    )
    book = library_models.Book.objects.create(title="Book", shelf=shelf)
    patron = library_models.Patron.objects.create(name="")
    loan = library_models.Loan.objects.create(book=book, patron=patron, note="Original")

    class LoanForm(forms.ModelForm[library_models.Loan]):
        patron = forms.ModelChoiceField(
            queryset=library_models.Patron.objects.all(),
            to_field_name="name",
        )

        class Meta:
            model = library_models.Loan
            fields = ("note", "patron")

    class UpdateLoan(DjangoModelFormMutation):
        class Meta:
            form_class = LoanForm
            operation = "update"
            permission_classes = []

    message = LoanForm.base_fields["patron"].error_messages["invalid_choice"]
    assert _update_through_schema(UpdateLoan, loan, {"note": "Renamed"}) == [
        {"field": "patronId", "messages": [str(message)], "codes": ["invalid_choice"]},
    ]
    loan.refresh_from_db()
    assert (loan.note, read_attr(loan, "patron_id")) == ("Original", patron.pk)


#: The ``changed_data`` each ``_ChangedDataForm.save()`` read.
_SEEN_CHANGED: list[list[str]] = []


class _ChangedDataForm(forms.ModelForm[models.Model]):
    """Records ``changed_data`` when saved."""

    @override
    def save(self, commit: bool = True) -> models.Model:
        _SEEN_CHANGED.append(sorted(self.changed_data))
        return super().save(commit)


@pytest.mark.django_db(transaction=True)
def test_update_reports_an_omitted_field_unchanged_in_changed_data() -> None:
    """An omitted field is unchanged in ``changed_data``, Django's answer for a disabled field.

    The stored ``value`` is padded text a ``CharField`` strips, which the form would report
    changed were it bound; disabled, only the sent ``title`` is reported.
    """
    _SEEN_CHANGED.clear()
    model_class = _keyed_row_model("ChangedDataRow", value=models.TextField())
    form_class = type(
        "ChangedForm",
        (_ChangedDataForm,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": ("title", "value")})},
    )
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(form_class, model_class, {})
        row = model_class._base_manager.create(title="Old", value="  padded  ")
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert _SEEN_CHANGED == [["title"]]
        assert list(model_class._base_manager.values_list("title", "value")) == [
            ("New", "  padded  "),
        ]


#: The ``cleaned_data`` each ``_SeenCleanedForm.save()`` read for ``value``.
_SEEN_CLEANED_VALUE: list[object] = []


class _SeenCleanedForm(forms.ModelForm[models.Model]):
    """Records ``cleaned_data["value"]`` when saved."""

    @override
    def save(self, commit: bool = True) -> models.Model:
        _SEEN_CLEANED_VALUE.append(dict_of(self.cleaned_data).get("value"))
        return super().save(commit)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("meta", ["fields", "exclude"])
@pytest.mark.parametrize("required", [True, False], ids=["required", "optional"])
def test_update_omitting_a_declared_field_meta_leaves_out_cleans_its_stored_value(
    meta: str,
    *,
    required: bool,
) -> None:
    """A declared field over a column ``Meta.fields`` / ``Meta.exclude`` leaves out cleans it.

    ``model_to_dict`` builds no initial for such a column, so the omitted field's initial is
    the column's stored value, as ``model_to_dict`` reads it: a required field validates and
    ``cleaned_data`` holds the stored value. The column stays as stored, since
    ``construct_instance`` never writes a column the form's ``Meta`` leaves out.
    """
    _SEEN_CLEANED_VALUE.clear()
    model_class = _keyed_row_model("MetaGapRow", value=models.FloatField())
    options = {"fields": ("title",)} if meta == "fields" else {"exclude": ("value",)}
    form_class = type(
        "MetaGapForm",
        (_SeenCleanedForm,),
        {
            "value": forms.FloatField(required=required),
            "Meta": type("Meta", (), {"model": model_class, **options}),
        },
    )
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(form_class, model_class, {})
        row = model_class._base_manager.create(title="Old", value=2.5)
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert _SEEN_CLEANED_VALUE == [2.5]
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 2.5)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("null", [True, False], ids=["nullable", "required"])
def test_update_omitting_a_field_whose_part_key_a_sent_field_fills_keeps_it(*, null: bool) -> None:
    """A key the input supplies for a sent field is never a hook's value for an omitted one.

    The omitted ``value`` reads ``value_year`` through its ``SelectDateWidget``, and the form
    declares a ``value_year`` field the input sends: the field is still disabled and keeps
    its stored date, never refused as ``required`` nor cleared to ``NULL``.
    """
    stored = datetime.date(2020, 1, 2)
    model_class = _keyed_row_model("PartKeyRow", value=models.DateField(null=null, blank=null))
    form_class = type(
        "PartKeyForm",
        (forms.ModelForm,),
        {
            "value": forms.DateField(
                required=not null,
                widget=forms.SelectDateWidget(years=range(2000, 2030)),
            ),
            "value_year": forms.CharField(required=False),
            "Meta": type("Meta", (), {"model": model_class, "fields": ("title", "value")}),
        },
    )
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(form_class, model_class, {})
        row = model_class._base_manager.create(title="Old", value=stored)
        res = _run_hooked_update(schema, update_input, row, {"title": "New", "valueYear": "2001"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", stored)]


def _bind_value_extra(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> dict[str, object]:
    kwargs = DjangoModelFormMutation.get_form_kwargs(
        self,
        info,
        data=data,
        files=files,
        instance=instance,
    )
    kwargs["data"] = {**data, "value_extra": "x"}
    return kwargs


@pytest.mark.django_db(transaction=True)
def test_update_omitting_a_field_beside_a_bound_one_its_name_prefixes_keeps_it() -> None:
    """A hook's ``value_extra`` is no value for the omitted ``value``: its key is not ``value``."""
    model_class = _keyed_row_model("NamePrefixRow", value=models.TextField())
    form_class = type(
        "NamePrefixForm",
        (forms.ModelForm,),
        {
            "value_extra": forms.CharField(required=False),
            "Meta": type("Meta", (), {"model": model_class, "fields": ("title", "value")}),
        },
    )
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form_kwargs": _bind_value_extra},
        )
        row = model_class._base_manager.create(title="Old", value="kept")
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", "kept")]


def _bind_prefixed_value(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> dict[str, object]:
    kwargs = DjangoModelFormMutation.get_form_kwargs(
        self,
        info,
        data=data,
        files=files,
        instance=instance,
    )
    kwargs["data"] = {**{f"p-{name}": value for name, value in data.items()}, "p-value": "hooked"}
    return kwargs


@pytest.mark.django_db(transaction=True)
def test_update_writes_a_prefixed_key_a_hook_binds_for_an_omitted_field() -> None:
    """A hook binding ``p-value`` on a form prefixed ``p`` binds the omitted ``value``: written."""
    model_class = _keyed_row_model("PrefixedHookRow", value=models.TextField())
    form_class = _keyed_row_form(model_class, "value", forms.CharField(), prefix="p")
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form_kwargs": _bind_prefixed_value},
        )
        row = model_class._base_manager.create(title="Old", value="stored")
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert json_at(res.data, "updateRow", "errors") == []
        assert list(model_class._base_manager.values_list("title", "value")) == [
            ("New", "hooked"),
        ]


#: One field object a form declares under two names.
_ALIASED_FIELD = forms.IntegerField(required=False)


def _lo_hi_update(
    model_class: type[models.Model],
    lo: forms.Field,
    hi: forms.Field,
    row: models.Model,
) -> tuple[ExecutionResult, list[tuple[object, object]]]:
    """Send ``hi`` alone through an ``AliasedForm`` declaring ``lo`` / ``hi``; result and rows."""
    form_class = type(
        "AliasedForm",
        (forms.ModelForm,),
        {
            "lo": lo,
            "hi": hi,
            "Meta": type("Meta", (), {"model": model_class, "fields": ("title", "lo", "hi")}),
        },
    )
    schema, update_input = _hooked_update_schema(form_class, model_class, {})
    res = _run_hooked_update(schema, update_input, row, {"hi": 20})
    return res, list(model_class._base_manager.values_list("lo", "hi"))


@pytest.mark.django_db(transaction=True)
def test_update_refuses_an_omitted_field_object_another_field_name_holds() -> None:
    """One field object under two names cannot be disabled for one of them alone.

    Disabling the omitted ``lo`` would disable the sent ``hi`` too and drop its value, so
    the request is a ``ConfigurationError`` naming both fields, nothing written, and the
    shared object is left enabled. Two field objects of one class are two fields
    (``test_update_omitting_one_of_two_field_objects_of_one_class_writes_the_other``).
    """
    model_class = _keyed_row_model(
        "AliasedRow",
        lo=models.IntegerField(null=True),
        hi=models.IntegerField(null=True),
    )
    with model_tables(model_class):
        row = model_class._base_manager.create(title="Old", lo=0, hi=10)
        res, written = _lo_hi_update(model_class, _ALIASED_FIELD, _ALIASED_FIELD, row)
    refusal = (
        "AliasedForm: form fields 'lo' and 'hi' hold one field object, and one field "
        "object cannot serve two form fields: disabling the omitted 'lo' would disable "
        "'hi' too. Declare a field object for each."
    )
    assert [(type(error.original_error), error.message) for error in res.errors or []] == [
        (ConfigurationError, refusal),
    ]
    assert written == [(0, 10)]
    assert _ALIASED_FIELD.disabled is False


@pytest.mark.django_db(transaction=True)
def test_update_omitting_one_of_two_field_objects_of_one_class_writes_the_other() -> None:
    """Two field objects of one class are two fields: the omitted one alone is disabled.

    The sent ``hi`` is written and the omitted ``lo`` keeps its stored value.
    """
    model_class = _keyed_row_model(
        "AliasedRow",
        lo=models.IntegerField(null=True),
        hi=models.IntegerField(null=True),
    )
    with model_tables(model_class):
        row = model_class._base_manager.create(title="Old", lo=0, hi=10)
        res, written = _lo_hi_update(
            model_class,
            forms.IntegerField(required=False),
            forms.IntegerField(required=False),
            row,
        )
    assert res.errors is None, res.errors
    assert written == [(0, 20)]


#: A field object a ``get_form`` hook installs already ``disabled``, shared across requests.
_SHARED_DISABLED_FIELD = forms.IntegerField(disabled=True, required=False)


def _install_shared_disabled_field(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> forms.BaseForm:
    form = DjangoModelFormMutation.get_form(self, info, data=data, files=files, instance=instance)
    form.fields["value"] = _SHARED_DISABLED_FIELD
    return form


@pytest.mark.django_db(transaction=True)
def test_update_leaves_a_field_the_consumer_disabled_disabled() -> None:
    """A field the consumer disabled, omitted by an update, is still disabled after it."""
    model_class = _keyed_row_model("ConsumerDisabledRow", value=models.IntegerField(null=True))
    form_class = _keyed_row_form(model_class, "value", forms.IntegerField(required=False))
    with model_tables(model_class):
        schema, update_input = _hooked_update_schema(
            form_class,
            model_class,
            {"get_form": _install_shared_disabled_field},
        )
        row = model_class._base_manager.create(title="Old", value=3)
        res = _run_hooked_update(schema, update_input, row, {"title": "New"})
        assert res.errors is None, res.errors
        assert list(model_class._base_manager.values_list("title", "value")) == [("New", 3)]
    assert _SHARED_DISABLED_FIELD.disabled is True


@pytest.mark.django_db
def test_partial_update_cleans_a_consumer_initial_for_an_omitted_fk_under_to_field_name() -> None:
    """A consumer initial for an omitted FK keyed by ``name`` is cleaned, never replaced.

    The initial names another patron in the field's own key column, so the form cleans it
    and the loan is moved to that patron; the stored key's projection replaces only the
    initial ``ModelForm`` read off the row.
    """
    shelf = library_models.Shelf.objects.create(
        code=_uniq("Sh"),
        branch=library_models.Branch.objects.create(name=_uniq("Br")),
    )
    book = library_models.Book.objects.create(title="Book", shelf=shelf)
    previous = library_models.Patron.objects.create(name=_uniq("Previous"))
    chosen = library_models.Patron.objects.create(name=_uniq("Chosen"))
    loan = library_models.Loan.objects.create(book=book, patron=previous, note="Original")

    class LoanForm(forms.ModelForm[library_models.Loan]):
        patron = forms.ModelChoiceField(
            queryset=library_models.Patron.objects.all(),
            to_field_name="name",
        )

        class Meta:
            model = library_models.Loan
            fields = ("note", "patron")

    class UpdateLoan(DjangoModelFormMutation):
        class Meta:
            form_class = LoanForm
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
            kwargs["initial"] = {"patron": chosen.name}
            return kwargs

    assert _update_through_schema(UpdateLoan, loan, {"note": "Renamed"}) == []
    loan.refresh_from_db()
    assert (loan.note, read_attr(loan, "patron_id")) == ("Renamed", chosen.pk)

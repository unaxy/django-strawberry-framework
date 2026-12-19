"""A write id and a relation id name their row by the key column's value, as ``node(id:)`` does.

Text keys under SQLite's ``NOCASE`` collation hold the stored ``abc``. Django's own
``filter(pk="ABC")`` finds that row, so ``ABC`` names a row only through the column's
collation; ``node(id:)`` answers ``null`` for it, and so does every write decode: the
update / delete ``id`` of the model, form and serializer flavors is the not-found error,
and a relation id (a form's single and many-to-many, a serializer's single; by primary
key, by a ``to_field`` column and through a ``relay.NodeID`` column) is the relation's
invalid-id error. Both answers are the ones an id no row holds (``zzz``) receives, byte
for byte, in the same number of queries, with every table untouched. The stored spelling
writes and stores the row's own key, and so does a spelling equal in value (an aware
``DateTimeField`` key's UTC instant written at ``+02:00``). Relay ids and raw (non-Relay)
keys behave alike, sync and async. The model flavor's relation ids and a serializer's
many-to-many refuse the collation-only spelling through the batched set decode. A
``GlobalID`` filter is the database's comparison and matches the row through the collation.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
import strawberry
from asgiref.sync import async_to_sync
from django import forms
from django.db import connection
from django.db import models as db_models
from django.test.utils import CaptureQueriesContext
from drf_serializers import ModelSerializerBase
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    json_at,
    response_json,
    statement_counts,
)
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoNodeField,
    DjangoSchema,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, GlobalIDFilter
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import list_of
from tests._idioms import model_tables

if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = [
    pytest.mark.usefixtures("private_registry"),
    pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite NOCASE collation"),
    pytest.mark.django_db(transaction=True),
]

_MOUNT = SchemaMount(__name__, "graphql-exact-id/", async_route="graphql-exact-id-async/")
urlpatterns = _MOUNT.urlpatterns

#: The stored key, a spelling equal to it only under ``NOCASE``, and one no row holds.
STORED, COLLATED, ABSENT = "abc", "ABC", "zzz"


class _NamedRow(db_models.Model):
    """A row shown by its ``name``."""

    name: db_models.TextField[str | Combinable, str] = db_models.TextField()

    class Meta:
        abstract = True

    @override
    def __str__(self) -> str:
        return self.name


class CaseTag(_NamedRow):
    """A tag keyed by a case-insensitive text primary key."""

    code: db_models.TextField[str | Combinable, str] = db_models.TextField(
        primary_key=True,
        db_collation="NOCASE",
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_tag"


class CaseSlug(_NamedRow):
    """A row whose Relay id is its case-insensitive ``code``, not its integer pk."""

    code: db_models.TextField[str | Combinable, str] = db_models.TextField(
        unique=True,
        db_collation="NOCASE",
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_slug"


class CaseHolder(_NamedRow):
    """A row relating to both keyed models by pk, by ``to_field`` and by many-to-many."""

    tag: db_models.ForeignKey[CaseTag | Combinable | None, CaseTag | None] = db_models.ForeignKey(
        CaseTag,
        null=True,
        blank=True,
        on_delete=db_models.CASCADE,
    )
    tags: db_models.ManyToManyField[CaseTag, db_models.Model] = db_models.ManyToManyField(
        CaseTag,
        blank=True,
        related_name="holders",
    )
    slug: db_models.ForeignKey[CaseSlug | Combinable | None, CaseSlug | None] = (
        db_models.ForeignKey(
            CaseSlug,
            null=True,
            blank=True,
            to_field="code",
            on_delete=db_models.CASCADE,
            related_name="+",
            db_constraint=False,
        )
    )
    slugpk: db_models.ForeignKey[CaseSlug | Combinable | None, CaseSlug | None] = (
        db_models.ForeignKey(
            CaseSlug,
            null=True,
            blank=True,
            on_delete=db_models.CASCADE,
            related_name="+",
        )
    )
    slugs: db_models.ManyToManyField[CaseSlug, db_models.Model] = db_models.ManyToManyField(
        CaseSlug,
        blank=True,
        related_name="holders",
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_holder"


class RawCaseTag(_NamedRow):
    """A case-insensitive text-keyed tag no Relay type publishes."""

    code: db_models.TextField[str | Combinable, str] = db_models.TextField(
        primary_key=True,
        db_collation="NOCASE",
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_raw_tag"


class RawCaseHolder(_NamedRow):
    """A row relating to ``RawCaseTag`` by its raw key."""

    tag: db_models.ForeignKey[RawCaseTag | Combinable | None, RawCaseTag | None] = (
        db_models.ForeignKey(RawCaseTag, null=True, blank=True, on_delete=db_models.CASCADE)
    )
    tags: db_models.ManyToManyField[RawCaseTag, db_models.Model] = db_models.ManyToManyField(
        RawCaseTag,
        blank=True,
        related_name="holders",
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_raw_holder"


class StampedRow(_NamedRow):
    """A row keyed by an aware instant, stored in UTC."""

    stamp: db_models.DateTimeField[
        str | datetime.datetime | datetime.date | Combinable,
        datetime.datetime,
    ] = db_models.DateTimeField(primary_key=True)

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_stamped_row"


class StampedHolder(_NamedRow):
    """A row relating to ``StampedRow`` by its instant key."""

    stamped: db_models.ForeignKey[StampedRow | Combinable | None, StampedRow | None] = (
        db_models.ForeignKey(StampedRow, null=True, blank=True, on_delete=db_models.CASCADE)
    )

    class Meta(_NamedRow.Meta):
        app_label = "library"
        managed = False
        db_table = "exact_id_stamped_holder"


#: The instant ``StampedRow`` is keyed by, and the same instant written at ``+02:00``.
STAMP = datetime.datetime(2021, 6, 15, 9, 30, tzinfo=datetime.timezone.utc)
STAMP_AT_PLUS_TWO = "2021-06-15T11:30:00+02:00"

_MODELS = (
    CaseTag,
    CaseSlug,
    CaseHolder,
    RawCaseTag,
    RawCaseHolder,
    StampedRow,
    StampedHolder,
)
_THROUGH: dict[str, type[db_models.Model]] = {
    "tags": CaseHolder.tags.through,
    "slugs": CaseHolder.slugs.through,
    "raw tags": RawCaseHolder.tags.through,
}


class _HolderForm(forms.ModelForm[CaseHolder]):
    class Meta:
        model = CaseHolder
        fields = (
            "name",
            "tag",
            "tags",
            "slug",
            "slugpk",
            "slugs",
        )


class _TagForm(forms.ModelForm[CaseTag]):
    class Meta:
        model = CaseTag
        fields = ("name",)


class _SlugForm(forms.ModelForm[CaseSlug]):
    class Meta:
        model = CaseSlug
        fields = ("name",)


class _RawHolderForm(forms.ModelForm[RawCaseHolder]):
    class Meta:
        model = RawCaseHolder
        fields = ("name", "tag", "tags")


class _StampedForm(forms.ModelForm[StampedRow]):
    class Meta:
        model = StampedRow
        fields = ("name",)


class _StampedHolderForm(forms.ModelForm[StampedHolder]):
    class Meta:
        model = StampedHolder
        fields = ("name", "stamped")


class _RawTagForm(forms.ModelForm[RawCaseTag]):
    class Meta:
        model = RawCaseTag
        fields = ("name",)


class _HolderSerializer(ModelSerializerBase[CaseHolder]):
    class Meta:
        model = CaseHolder
        fields = (
            "name",
            "tag",
            "tags",
            "slugpk",
            "slugs",
        )


class _TagSerializer(ModelSerializerBase[CaseTag]):
    class Meta:
        model = CaseTag
        fields = ("name",)


class _SlugSerializer(ModelSerializerBase[CaseSlug]):
    class Meta:
        model = CaseSlug
        fields = ("name",)


class _RawHolderSerializer(ModelSerializerBase[RawCaseHolder]):
    class Meta:
        model = RawCaseHolder
        fields = ("name", "tag", "tags")


class _StampedSerializer(ModelSerializerBase[StampedRow]):
    class Meta:
        model = StampedRow
        fields = ("name",)


class _StampedHolderSerializer(ModelSerializerBase[StampedHolder]):
    class Meta:
        model = StampedHolder
        fields = ("name", "stamped")


class _RawTagSerializer(ModelSerializerBase[RawCaseTag]):
    class Meta:
        model = RawCaseTag
        fields = ("name",)


def _mutation(base: type[DjangoMutation], name: str, **meta: object) -> object:
    """Declare ``name`` over ``base`` with ``meta`` as its ``Meta``, open to every caller."""
    attrs: dict[str, object] = {"permission_classes": [], **meta}
    declared = type(name, (base,), {"Meta": type("Meta", (), attrs)})
    assert issubclass(declared, DjangoMutation)
    return DjangoMutationField(declared)


def _schema() -> tuple[DjangoSchema, dict[str, type[DjangoType]]]:
    """Return the schema serving every write site, with its Relay types by id kind."""

    class TagFilter(FilterSet):
        chosen = GlobalIDFilter(field_name="code")

        class Meta:
            model = CaseTag
            fields = ()

    class HolderFilter(FilterSet):
        tagged = GlobalIDFilter(field_name="tag")

        class Meta:
            model = CaseHolder
            fields = ()

    tag_type = make_django_type(
        "CaseTagNode",
        CaseTag,
        ("code", "name"),
        meta_extra={"filterset_class": TagFilter},
    )
    slug_type = make_django_type(
        "CaseSlugNode",
        CaseSlug,
        ("code", "name"),
        namespace_extra={"__annotations__": {"code": relay.NodeID[str]}},
    )
    holder_type = make_django_type(
        "CaseHolderNode",
        CaseHolder,
        ("id", "name"),
        meta_extra={"filterset_class": HolderFilter},
    )
    stamp_type = make_django_type("StampedNode", StampedRow, ("stamp", "name"))
    stamped_holder_type = make_django_type("StampedHolderNode", StampedHolder, ("id", "name"))
    raw_types = [
        make_django_type("RawCaseTagType", RawCaseTag, ("code", "name"), node=False),
        make_django_type("RawCaseHolderType", RawCaseHolder, ("id", "name"), node=False),
    ]
    form, serializer = DjangoModelFormMutation, SerializerMutation

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        tags = DjangoConnectionField(tag_type)
        holders = DjangoConnectionField(holder_type)

    @strawberry.type
    class Mutation:
        update_tag = _mutation(DjangoMutation, "UpdateTag", model=CaseTag, operation="update")
        delete_tag = _mutation(DjangoMutation, "DeleteTag", model=CaseTag, operation="delete")
        update_slug = _mutation(DjangoMutation, "UpdateSlug", model=CaseSlug, operation="update")
        delete_slug = _mutation(DjangoMutation, "DeleteSlug", model=CaseSlug, operation="delete")
        create_holder = _mutation(
            DjangoMutation,
            "CreateHolder",
            model=CaseHolder,
            operation="create",
        )
        form_update_tag = _mutation(form, "FormUpdateTag", form_class=_TagForm, operation="update")
        form_update_slug = _mutation(
            form,
            "FormUpdateSlug",
            form_class=_SlugForm,
            operation="update",
        )
        form_create_holder = _mutation(
            form,
            "FormCreateHolder",
            form_class=_HolderForm,
            operation="create",
        )
        serializer_update_tag = _mutation(
            serializer,
            "SerializerUpdateTag",
            serializer_class=_TagSerializer,
            operation="update",
        )
        serializer_update_slug = _mutation(
            serializer,
            "SerializerUpdateSlug",
            serializer_class=_SlugSerializer,
            operation="update",
        )
        serializer_create_holder = _mutation(
            serializer,
            "SerializerCreateHolder",
            serializer_class=_HolderSerializer,
            operation="create",
        )
        update_raw_tag = _mutation(
            DjangoMutation,
            "UpdateRawTag",
            model=RawCaseTag,
            operation="update",
        )
        delete_raw_tag = _mutation(
            DjangoMutation,
            "DeleteRawTag",
            model=RawCaseTag,
            operation="delete",
        )
        create_raw_holder = _mutation(
            DjangoMutation,
            "CreateRawHolder",
            model=RawCaseHolder,
            operation="create",
        )
        form_update_raw_tag = _mutation(
            form,
            "FormUpdateRawTag",
            form_class=_RawTagForm,
            operation="update",
        )
        form_create_raw_holder = _mutation(
            form,
            "FormCreateRawHolder",
            form_class=_RawHolderForm,
            operation="create",
        )
        serializer_update_raw_tag = _mutation(
            serializer,
            "SerializerUpdateRawTag",
            serializer_class=_RawTagSerializer,
            operation="update",
        )
        update_stamped = _mutation(
            DjangoMutation,
            "UpdateStamped",
            model=StampedRow,
            operation="update",
        )
        delete_stamped = _mutation(
            DjangoMutation,
            "DeleteStamped",
            model=StampedRow,
            operation="delete",
        )
        form_update_stamped = _mutation(
            form,
            "FormUpdateStamped",
            form_class=_StampedForm,
            operation="update",
        )
        serializer_update_stamped = _mutation(
            serializer,
            "SerializerUpdateStamped",
            serializer_class=_StampedSerializer,
            operation="update",
        )
        form_create_stamped_holder = _mutation(
            form,
            "FormCreateStampedHolder",
            form_class=_StampedHolderForm,
            operation="create",
        )
        serializer_create_stamped_holder = _mutation(
            serializer,
            "SerializerCreateStampedHolder",
            serializer_class=_StampedHolderSerializer,
            operation="create",
        )
        serializer_create_raw_holder = _mutation(
            serializer,
            "SerializerCreateRawHolder",
            serializer_class=_RawHolderSerializer,
            operation="create",
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        mutation=Mutation,
        config=strawberry_config(),
        types=[
            tag_type,
            slug_type,
            holder_type,
            stamp_type,
            stamped_holder_type,
            *raw_types,
        ],
    )
    return schema, {"tag": tag_type, "slug": slug_type, "stamp": stamp_type}


async def _post_async(schema: strawberry.Schema, query: str) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-exact-id-async/",
        )
    return response_json(result.response)


def _tables() -> list[list[object]]:
    """Every row of every table the module's models and their through tables own, in pk order."""
    return [
        list_of(model._default_manager.order_by("pk").values_list())
        for model in (*_MODELS, *_THROUGH.values())
    ]


def _seed() -> None:
    _ = CaseTag.objects.create(code=STORED, name="stored-tag")
    _ = CaseSlug.objects.create(code=STORED, name="stored-slug")
    _ = RawCaseTag.objects.create(code=STORED, name="stored-tag")
    _ = StampedRow.objects.create(stamp=STAMP, name="stored-stamp")


#: ``(mutation, arguments, id kind, refused field, the sync route's statements per table, stored
#: column, its stored values)``; ``{id}`` in ``arguments`` is the spelled id as a GraphQL
#: literal. Each statement counts under its own table, a transaction statement under its verb.
WriteSite = tuple[str, str, str, str, dict[str, int], str, list[object]]

#: The values a deleted row's key column holds afterwards.
_NO_ROW: list[object] = []
_UPDATE = 'id: {id}, data: {{name: "changed"}}'
_DELETE = "id: {id}"

#: Every site whose collation-only spelling names no row, as ``node(id:)`` reads it.
EXACT_SITES = [
    pytest.param(
        (
            "updateTag",
            _UPDATE,
            "tag",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_tag": 3,
            },
            "CaseTag.name",
            ["changed"],
        ),
        id="model-update-pk",
    ),
    pytest.param(
        (
            "updateSlug",
            _UPDATE,
            "slug",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_slug": 4,
            },
            "CaseSlug.name",
            ["changed"],
        ),
        id="model-update-node-id-column",
    ),
    pytest.param(
        (
            "deleteTag",
            _DELETE,
            "tag",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 1,
                "exact_id_holder_tags": 1,
                "exact_id_tag": 3,
            },
            "CaseTag.code",
            _NO_ROW,
        ),
        id="model-delete-pk",
    ),
    pytest.param(
        (
            "deleteSlug",
            _DELETE,
            "slug",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_holder_slugs": 1,
                "exact_id_slug": 4,
            },
            "CaseSlug.code",
            _NO_ROW,
        ),
        id="model-delete-node-id-column",
    ),
    pytest.param(
        (
            "formUpdateTag",
            _UPDATE,
            "tag",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_tag": 3,
            },
            "CaseTag.name",
            ["changed"],
        ),
        id="form-update-pk",
    ),
    pytest.param(
        (
            "formUpdateSlug",
            _UPDATE,
            "slug",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_slug": 4,
            },
            "CaseSlug.name",
            ["changed"],
        ),
        id="form-update-node-id-column",
    ),
    pytest.param(
        (
            "serializerUpdateTag",
            _UPDATE,
            "tag",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_tag": 3,
            },
            "CaseTag.name",
            ["changed"],
        ),
        id="serializer-update-pk",
    ),
    pytest.param(
        (
            "serializerUpdateSlug",
            _UPDATE,
            "slug",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_slug": 4,
            },
            "CaseSlug.name",
            ["changed"],
        ),
        id="serializer-update-node-id-column",
    ),
    pytest.param(
        (
            "formCreateHolder",
            'data: {{name: "made", tagId: {id}}}',
            "tag",
            "tagId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_slug": 1,
                "exact_id_tag": 4,
            },
            "CaseHolder.tag_id",
            [STORED],
        ),
        id="form-fk-pk",
    ),
    pytest.param(
        (
            "formCreateHolder",
            'data: {{name: "made", slugId: {id}}}',
            "slug",
            "slugId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_slug": 5,
                "exact_id_tag": 1,
            },
            "CaseHolder.slug_id",
            [STORED],
        ),
        id="form-fk-to-field",
    ),
    pytest.param(
        (
            "formCreateHolder",
            'data: {{name: "made", slugpkId: {id}}}',
            "slug",
            "slugpkId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_slug": 5,
                "exact_id_tag": 1,
            },
            "CaseHolder.slugpk_id",
            [1],
        ),
        id="form-fk-node-id-column",
    ),
    pytest.param(
        (
            "formCreateHolder",
            'data: {{name: "made", tags: [{id}]}}',
            "tag",
            "tags",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_holder_tags": 1,
                "exact_id_slug": 1,
                "exact_id_tag": 3,
            },
            "tags.casetag_id",
            [STORED],
        ),
        id="form-m2m-pk",
    ),
    pytest.param(
        (
            "formCreateHolder",
            'data: {{name: "made", slugs: [{id}]}}',
            "slug",
            "slugs",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_holder": 2,
                "exact_id_holder_slugs": 1,
                "exact_id_slug": 4,
                "exact_id_tag": 1,
            },
            "slugs.caseslug_id",
            [1],
        ),
        id="form-m2m-node-id-column",
    ),
    pytest.param(
        (
            "serializerCreateHolder",
            'data: {{name: "made", tagId: {id}}}',
            "tag",
            "tagId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_holder": 2,
                "exact_id_tag": 2,
            },
            "CaseHolder.tag_id",
            [STORED],
        ),
        id="serializer-fk-pk",
    ),
    pytest.param(
        (
            "serializerCreateHolder",
            'data: {{name: "made", slugpkId: {id}}}',
            "slug",
            "slugpkId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_holder": 2,
                "exact_id_slug": 3,
            },
            "CaseHolder.slugpk_id",
            [1],
        ),
        id="serializer-fk-node-id-column",
    ),
    pytest.param(
        (
            "updateRawTag",
            _UPDATE,
            "raw",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_raw_tag": 3,
            },
            "RawCaseTag.name",
            ["changed"],
        ),
        id="raw-model-update",
    ),
    pytest.param(
        (
            "deleteRawTag",
            _DELETE,
            "raw",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_raw_holder": 1,
                "exact_id_raw_holder_tags": 1,
                "exact_id_raw_tag": 3,
            },
            "RawCaseTag.code",
            _NO_ROW,
        ),
        id="raw-model-delete",
    ),
    pytest.param(
        (
            "formUpdateRawTag",
            _UPDATE,
            "raw",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_raw_tag": 3,
            },
            "RawCaseTag.name",
            ["changed"],
        ),
        id="raw-form-update",
    ),
    pytest.param(
        (
            "serializerUpdateRawTag",
            _UPDATE,
            "raw",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_raw_tag": 3,
            },
            "RawCaseTag.name",
            ["changed"],
        ),
        id="raw-serializer-update",
    ),
    pytest.param(
        (
            "formCreateRawHolder",
            'data: {{name: "made", tagId: {id}}}',
            "raw",
            "tagId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_raw_holder": 2,
                "exact_id_raw_tag": 4,
            },
            "RawCaseHolder.tag_id",
            [STORED],
        ),
        id="raw-form-fk",
    ),
    pytest.param(
        (
            "formCreateRawHolder",
            'data: {{name: "made", tags: [{id}]}}',
            "raw",
            "tags",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_raw_holder": 2,
                "exact_id_raw_holder_tags": 1,
                "exact_id_raw_tag": 3,
            },
            "raw tags.rawcasetag_id",
            [STORED],
        ),
        id="raw-form-m2m",
    ),
    pytest.param(
        (
            "serializerCreateRawHolder",
            'data: {{name: "made", tagId: {id}}}',
            "raw",
            "tagId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_raw_holder": 2,
                "exact_id_raw_tag": 2,
            },
            "RawCaseHolder.tag_id",
            [STORED],
        ),
        id="raw-serializer-fk",
    ),
]

#: Relation sites the batched set decode answers, collation-only spelling refused there too.
SET_DECODE_SITES = [
    pytest.param(
        (
            "createHolder",
            "tagId: {id}",
            "tag",
            "tagId",
        ),
        id="model-fk-pk",
    ),
    pytest.param(
        (
            "createHolder",
            "slugId: {id}",
            "slug",
            "slugId",
        ),
        id="model-fk-to-field",
    ),
    pytest.param(
        (
            "createHolder",
            "slugpkId: {id}",
            "slug",
            "slugpkId",
        ),
        id="model-fk-node-id-column",
    ),
    pytest.param(
        (
            "createHolder",
            "tags: [{id}]",
            "tag",
            "tags",
        ),
        id="model-m2m-pk",
    ),
    pytest.param(
        (
            "createHolder",
            "slugs: [{id}]",
            "slug",
            "slugs",
        ),
        id="model-m2m-node-id-column",
    ),
    pytest.param(
        (
            "serializerCreateHolder",
            "tags: [{id}]",
            "tag",
            "tags",
        ),
        id="serializer-m2m-pk",
    ),
    pytest.param(
        (
            "serializerCreateHolder",
            "slugs: [{id}]",
            "slug",
            "slugs",
        ),
        id="serializer-m2m-node-id-column",
    ),
    pytest.param(
        (
            "createRawHolder",
            "tagId: {id}",
            "raw",
            "tagId",
        ),
        id="raw-model-fk",
    ),
    pytest.param(
        (
            "createRawHolder",
            "tags: [{id}]",
            "raw",
            "tags",
        ),
        id="raw-model-m2m",
    ),
    pytest.param(
        (
            "serializerCreateRawHolder",
            "tags: [{id}]",
            "raw",
            "tags",
        ),
        id="raw-serializer-m2m",
    ),
]

EXECUTORS = ["sync", "async"]


def _literal(id_types: dict[str, type[DjangoType]], kind: str, spelled: str) -> str:
    """The GraphQL literal naming ``spelled``: a Relay id for a node type, else the raw key."""
    value = spelled if kind == "raw" else global_id_for(id_types[kind], spelled)
    return json.dumps(value)


def _write(
    executor: str,
    mutation: str,
    arguments: str,
    literal: str,
) -> tuple[JSONObject, dict[str, int] | None]:
    """Run one write; return its payload and, on the sync route, its statements per table."""
    schema = _MOUNT.schema
    assert schema is not None
    selection = "result" if "Raw" in mutation else "node"
    document = (
        f"mutation {{ out: {mutation}({arguments.format(id=literal)}) "
        f"{{ {selection} {{ name }} errors {{ field messages codes }} }} }}"
    )
    if executor == "async":
        return async_to_sync(_post_async)(schema, document), None
    with CaptureQueriesContext(connection) as queries:
        payload = _MOUNT.payload(schema, document)
    return payload, statement_counts(captured_sql(queries))


def _refused_statements(kind: str) -> dict[str, int]:
    """A refused write's statements: one lookup on the id's own table, in a rolled-back savepoint."""
    table = {"tag": CaseTag, "slug": CaseSlug, "raw": RawCaseTag}[kind]._meta.db_table
    return {
        "BEGIN": 1,
        "SAVEPOINT": 1,
        table: 1,
        "ROLLBACK": 1,
        "RELEASE": 1,
        "COMMIT": 1,
    }


def _refusal(mutation: str, field: str) -> JSONObject:
    """The payload an id no row holds receives at ``field``."""
    located = field == "id"
    message = "No matching row found." if located else f"Invalid id for relation '{field}'."
    error = {
        "field": field,
        "messages": [message],
        "codes": ["not_found" if located else "invalid"],
    }
    selection = "result" if "Raw" in mutation else "node"
    return {"data": {"out": {selection: None, "errors": [error]}}}


def _stored(column: str) -> list[object]:
    """The values ``column`` (``"<model or through name>.<attname>"``) holds, in pk order."""
    owner, attname = column.split(".")
    models = {model.__name__: model for model in _MODELS}
    model = _THROUGH[owner] if owner in _THROUGH else models[owner]
    return list_of(model._default_manager.order_by("pk").values_list(attname, flat=True))


def _served(test: Callable[[DjangoSchema, dict[str, type[DjangoType]]], None]) -> None:
    """Run ``test`` over seeded tables with the module's schema served."""
    with model_tables(*_MODELS):
        _seed()
        schema, id_types = _schema()
        _MOUNT.schema = schema
        try:
            test(schema, id_types)
        finally:
            _MOUNT.schema = None


@pytest.mark.parametrize("executor", EXECUTORS)
@pytest.mark.parametrize("spelled", [COLLATED, ABSENT], ids=["collation-only", "absent"])
@pytest.mark.parametrize("site", EXACT_SITES)
def test_a_collation_only_id_names_no_row_at_a_write_site(
    site: WriteSite,
    spelled: str,
    executor: str,
) -> None:
    """The collation-only spelling is refused exactly as an absent id, tables untouched."""
    mutation, arguments, kind, field, _queries, _column, _values = site

    def check(_schema: DjangoSchema, id_types: dict[str, type[DjangoType]]) -> None:
        before = _tables()
        payload, queries = _write(executor, mutation, arguments, _literal(id_types, kind, spelled))
        assert payload == _refusal(mutation, field)
        assert _tables() == before
        assert queries == (None if executor == "async" else _refused_statements(kind))

    _served(check)


@pytest.mark.parametrize("executor", EXECUTORS)
@pytest.mark.parametrize("site", EXACT_SITES)
def test_the_stored_spelling_writes_its_row_at_a_write_site(
    site: WriteSite,
    executor: str,
) -> None:
    """The stored key names its row: the write lands and stores the row's own key."""
    mutation, arguments, kind, _field, expected_queries, column, values = site

    def check(_schema: DjangoSchema, id_types: dict[str, type[DjangoType]]) -> None:
        payload, queries = _write(executor, mutation, arguments, _literal(id_types, kind, STORED))
        assert json_at(payload, "data", "out", "errors") == []
        assert _stored(column) == values
        assert queries == (None if executor == "async" else expected_queries)

    _served(check)


@pytest.mark.parametrize("executor", EXECUTORS)
@pytest.mark.parametrize("site", SET_DECODE_SITES)
def test_a_collation_only_relation_id_stays_refused_by_the_set_decode(
    site: tuple[str, str, str, str],
    executor: str,
) -> None:
    """The model flavor's relation ids and a serializer's many-to-many refuse it too."""
    mutation, relation, kind, field = site

    def check(_schema: DjangoSchema, id_types: dict[str, type[DjangoType]]) -> None:
        before = _tables()
        arguments = f'data: {{{{name: "made", {relation}}}}}'
        payload, queries = _write(
            executor,
            mutation,
            arguments,
            _literal(id_types, kind, COLLATED),
        )
        assert payload == _refusal(mutation, field)
        assert _tables() == before
        assert queries == (None if executor == "async" else _refused_statements(kind))

    _served(check)


@pytest.mark.parametrize(
    (
        "root",
        "filter_name",
        "kind",
        "answer",
    ),
    [
        pytest.param("tags", "chosen", "tag", "stored-tag", id="own-id"),
        pytest.param("holders", "tagged", "tag", "holding", id="relation"),
    ],
)
def test_a_globalid_filter_matches_through_the_collation(
    root: str,
    filter_name: str,
    kind: str,
    answer: str,
) -> None:
    """A filter is the database's comparison: the collation-only id finds the row."""

    def check(schema: DjangoSchema, id_types: dict[str, type[DjangoType]]) -> None:
        _ = CaseHolder.objects.create(name="holding", tag=CaseTag.objects.get())
        literal = _literal(id_types, kind, COLLATED)
        payload = _MOUNT.payload(
            schema,
            f"{{ {root}(filter: {{ {filter_name}: {{ exact: {literal} }} }}) "
            "{ edges { node { name } } } }",
        )
        assert payload == {"data": {root: {"edges": [{"node": {"name": answer}}]}}}

    _served(check)


#: Sites naming the ``StampedRow`` instant: by its own key and as a relation id.
OFFSET_SITES = [
    pytest.param(
        (
            "updateStamped",
            _UPDATE,
            "stamp",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_stamped_row": 3,
            },
            "StampedRow.name",
            ["changed"],
        ),
        id="model-update",
    ),
    pytest.param(
        (
            "deleteStamped",
            _DELETE,
            "stamp",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_stamped_holder": 1,
                "exact_id_stamped_row": 3,
            },
            "StampedRow.stamp",
            _NO_ROW,
        ),
        id="model-delete",
    ),
    pytest.param(
        (
            "formUpdateStamped",
            _UPDATE,
            "stamp",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_stamped_row": 3,
            },
            "StampedRow.name",
            ["changed"],
        ),
        id="form-update",
    ),
    pytest.param(
        (
            "serializerUpdateStamped",
            _UPDATE,
            "stamp",
            "id",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_stamped_row": 3,
            },
            "StampedRow.name",
            ["changed"],
        ),
        id="serializer-update",
    ),
    pytest.param(
        (
            "formCreateStampedHolder",
            'data: {{name: "made", stampedId: {id}}}',
            "stamp",
            "stampedId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 1,
                "SAVEPOINT": 1,
                "exact_id_stamped_holder": 2,
                "exact_id_stamped_row": 3,
            },
            "StampedHolder.stamped_id",
            [STAMP],
        ),
        id="form-fk",
    ),
    pytest.param(
        (
            "serializerCreateStampedHolder",
            'data: {{name: "made", stampedId: {id}}}',
            "stamp",
            "stampedId",
            {
                "BEGIN": 1,
                "COMMIT": 1,
                "RELEASE": 2,
                "SAVEPOINT": 2,
                "exact_id_stamped_holder": 2,
                "exact_id_stamped_row": 2,
            },
            "StampedHolder.stamped_id",
            [STAMP],
        ),
        id="serializer-fk",
    ),
]


@pytest.mark.parametrize("executor", EXECUTORS)
@pytest.mark.parametrize("site", OFFSET_SITES)
def test_an_instant_in_another_utc_offset_names_its_row(site: WriteSite, executor: str) -> None:
    """An id is compared by value: the ``+02:00`` spelling of the stored UTC instant writes it."""
    mutation, arguments, kind, _field, expected_queries, column, values = site

    def check(_schema: DjangoSchema, id_types: dict[str, type[DjangoType]]) -> None:
        literal = _literal(id_types, kind, STAMP_AT_PLUS_TWO)
        payload, queries = _write(executor, mutation, arguments, literal)
        assert json_at(payload, "data", "out", "errors") == []
        assert _stored(column) == values
        assert queries == (None if executor == "async" else expected_queries)

    _served(check)

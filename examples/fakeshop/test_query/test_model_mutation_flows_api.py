"""Live HTTP tests for mutation identities, relation decoding, hook state and write errors."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Generator, Mapping
from contextlib import contextmanager

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products.services import seed_data
from django import forms
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import F, Model, QuerySet
from django.db.models.signals import m2m_changed, pre_save
from django.test.utils import CaptureQueriesContext
from graphql_client import JSONObject, SchemaMount, json_at, json_list, response_json
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.scalars import JSON
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import NameConverter
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    ResourcePolicy,
    SerializerHookContext,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.input_values import UNSET
from tests._catalog_data import categories_from_seed
from tests._idioms import ModelSerializerBase, PingQuery

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-model-flows/", async_route="graphql-model-flows-async/")
urlpatterns = _MOUNT.urlpatterns


def _schema(
    mutation: type[object],
    *,
    config: StrawberryConfig | None = None,
    resource_policy: ResourcePolicy | None = None,
) -> DjangoSchema:
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=PingQuery,
        mutation=mutation,
        config=config,
        resource_policy=resource_policy,
        extensions=[lambda: optimizer],
    )


_post = _MOUNT.payload


def _error(field: str) -> JSONObject:
    """The independently stated relation-refusal wire contract."""
    return {
        "field": field,
        "messages": [f"Invalid id for relation {field!r}."],
        "codes": ["invalid"],
        "path": field.split("."),
    }


#: The update / delete answer for an ``id`` naming no row.
_NOT_FOUND: JSONObject = {
    "field": "id",
    "messages": ["No matching row found."],
    "codes": ["not_found"],
    "path": ["id"],
}


def _category_node_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    class CategoryNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = product_models.Category
            fields = ("id", "name", "description")
            interfaces = (relay.Node,)

    class UpdateCategory(DjangoMutation):
        class Meta:
            model = product_models.Category
            operation = "update"
            permission_classes = []

    class DeleteCategory(DjangoMutation):
        class Meta:
            model = product_models.Category
            operation = "delete"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_category = DjangoMutationField(UpdateCategory)
        delete_category = DjangoMutationField(DeleteCategory)

    finalize_django_types()
    return _schema(Mutation), CategoryNode


def _node_id_decoy_pair() -> tuple[product_models.Category, product_models.Category]:
    decoy, target = categories_from_seed(("decoy", False), ("target", False))
    product_models.Category.objects.filter(pk=decoy.pk).update(description="decoy-untouched")
    product_models.Category.objects.filter(pk=target.pk).update(
        name=str(decoy.pk),
        description="before",
    )
    decoy.refresh_from_db()
    target.refresh_from_db()
    assert target.pk != decoy.pk
    assert target.name == str(decoy.pk)
    return decoy, target


@pytest.mark.django_db
def test_custom_node_id_update_uses_the_named_row_and_preserves_the_pk_decoy() -> None:
    """A custom Relay id updates the name-matched row and emits that same id again."""
    seed_data(0)
    decoy, target = _node_id_decoy_pair()
    schema, node_type = _category_node_schema()
    gid = global_id_for(node_type, target.name)
    payload = _post(
        schema,
        "mutation($id: ID!, $d: CategoryPartialInput!){ updateCategory(id:$id, data:$d){ "
        "node{ id description } errors{ field messages } } }",
        {"id": gid, "d": {"description": "after"}},
    )
    assert payload == {
        "data": {"updateCategory": {"node": {"id": gid, "description": "after"}, "errors": []}},
    }
    target.refresh_from_db()
    decoy.refresh_from_db()
    assert (target.description, decoy.description) == ("after", "decoy-untouched")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_write_answers_the_row_its_models_default_manager_hides(transport: str) -> None:
    """A row the write moves outside its default manager's rows is stored and answered.

    ``OpenVenue``'s default manager keeps the venues that have opened. A create leaving
    ``opened_on`` unset and an update clearing it each store a row that manager hides, and
    each payload answers it; the update that keeps the venue open is the control.
    """
    make_django_type(
        "OpenVenueType",
        library_models.OpenVenue,
        ("name", "opened_on"),
        node=False,
    )

    class CreateVenue(DjangoMutation):
        class Meta:
            model = library_models.OpenVenue
            operation = "create"
            fields = ("name", "opened_on")
            permission_classes = []

    class UpdateVenue(DjangoMutation):
        class Meta:
            model = library_models.OpenVenue
            operation = "update"
            fields = ("name", "opened_on")
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_venue = DjangoMutationField(CreateVenue)
        update_venue = DjangoMutationField(UpdateVenue)

    finalize_django_types()
    schema = _schema(Mutation)
    venue = library_models.OpenVenue.objects.create(
        name="Open",
        opened_on=datetime.date(2026, 1, 2),
    )
    slots = "{ result{ name openedOn } errors{ field codes } }"
    document = f"""
        mutation {{
          created: createVenue(data:{{name:"Planned"}}){slots}
          renamed: updateVenue(id:"{venue.pk}", data:{{name:"Renamed"}}){slots}
          closed: updateVenue(id:"{venue.pk}", data:{{openedOn:null}}){slots}
        }}
    """

    async def post_async() -> object:
        with _MOUNT.serving(schema):
            result = await AsyncTestClient().query(document, url="/graphql-model-flows-async/")
        return response_json(result.response)

    payload = (
        asyncio.run(post_async()) if transport == "async" else _MOUNT.payload(schema, document)
    )
    assert payload == {
        "data": {
            "created": {"result": {"name": "Planned", "openedOn": None}, "errors": []},
            "renamed": {"result": {"name": "Renamed", "openedOn": "2026-01-02"}, "errors": []},
            "closed": {"result": {"name": "Renamed", "openedOn": None}, "errors": []},
        },
    }
    stored = library_models.Venue.objects.order_by("name").values_list("name", "opened_on")
    assert list(stored) == [("Planned", None), ("Renamed", None)]


@pytest.mark.django_db
def test_custom_node_id_delete_removes_the_named_row_and_preserves_the_pk_decoy() -> None:
    """A custom Relay id deletes the name-matched row and keeps its id in the snapshot."""
    seed_data(0)
    decoy, target = _node_id_decoy_pair()
    schema, node_type = _category_node_schema()
    gid = global_id_for(node_type, target.name)
    payload = _post(
        schema,
        "mutation($id: ID!){ deleteCategory(id:$id){ node{ id } errors{ field messages } } }",
        {"id": gid},
    )
    assert payload == {"data": {"deleteCategory": {"node": {"id": gid}, "errors": []}}}
    assert not product_models.Category.objects.filter(pk=target.pk).exists()
    assert list(product_models.Category.objects.values_list("pk", "description")) == [
        (decoy.pk, "decoy-untouched"),
    ]


def _handle_publisher_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    """Publisher writes and a printing's publisher relations, over an annotated publisher id."""

    class PublisherNode(DjangoType):
        handle: relay.NodeID[str]

        class Meta:
            model = library_models.Publisher
            fields = ("name", "house_code")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Publisher],
            info: strawberry.Info,
        ) -> QuerySet[library_models.Publisher]:
            del cls, info
            return queryset.annotate(handle=F("name"))

    class PrintingNode(DjangoType):
        class Meta:
            model = library_models.Printing
            fields = ("run_size",)

    assert registry.get(library_models.Printing) is PrintingNode

    class UpdatePublisher(DjangoMutation):
        class Meta:
            model = library_models.Publisher
            operation = "update"
            permission_classes = []

    class DeletePublisher(DjangoMutation):
        class Meta:
            model = library_models.Publisher
            operation = "delete"
            permission_classes = []

    class UpdatePrinting(DjangoMutation):
        class Meta:
            model = library_models.Printing
            operation = "update"
            fields = ("publisher_2", "co_publishers")
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_publisher = DjangoMutationField(UpdatePublisher)
        delete_publisher = DjangoMutationField(DeletePublisher)
        update_printing = DjangoMutationField(UpdatePrinting)

    finalize_django_types()
    return _schema(Mutation), PublisherNode


def _publisher_rows() -> dict[str, list[tuple[object, ...]]]:
    """Every publisher, and every printing's publisher key and co-publisher links."""
    publishers = library_models.Publisher.objects.order_by("pk")
    printings = library_models.Printing.objects
    return {
        "publishers": list(publishers.values_list("pk", "name", "house_code")),
        "printings": list(printings.values_list("pk", "publisher_2_id", "co_publishers")),
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("write", "selection", "error"),
    [
        pytest.param(
            'updatePublisher(id: $id, data: {houseCode: "AFTER"})',
            "node{ houseCode }",
            _NOT_FOUND,
            id="update",
        ),
        pytest.param("deletePublisher(id: $id)", "node{ houseCode }", _NOT_FOUND, id="delete"),
        pytest.param(
            "updatePrinting(id: $printing, data: {publisher2Id: $id})",
            "result{ runSize }",
            _error("publisher2Id"),
            id="foreign-key",
        ),
        pytest.param(
            "updatePrinting(id: $printing, data: {coPublishers: [$id]})",
            "result{ runSize }",
            _error("coPublishers"),
            id="many-to-many",
        ),
    ],
)
def test_a_write_refuses_a_node_id_no_column_holds(
    write: str,
    selection: str,
    error: JSONObject,
) -> None:
    """An annotated Relay id is refused, and the row whose pk equals its text stays as it was."""
    decoy = library_models.Publisher.objects.create(name="Decoy", house_code="DECOY")
    target = library_models.Publisher.objects.create(name=str(decoy.pk), house_code="TARGET")
    edition = library_models.Edition.objects.create(isbn_13="978-handle", publisher=target)
    printing = library_models.Printing.objects.create(edition=edition)
    schema, node_type = _handle_publisher_schema()
    before = _publisher_rows()
    variables = "$id: ID!, $printing: ID!" if "$printing" in write else "$id: ID!"
    payload = _post(
        schema,
        f"mutation({variables}){{ write: {write}{{ {selection} "
        "errors{ field messages codes path } } }",
        {"id": global_id_for(node_type, target.name), "printing": str(printing.pk)},
    )
    slot = selection.partition("{")[0]
    assert payload == {"data": {"write": {slot: None, "errors": [error]}}}
    assert _publisher_rows() == before


@strawberry.input
class _CategoryRelationOverride:
    category_id: strawberry.ID = strawberry.field(description="custom category ref")


@strawberry.input
class _RenamedItemName:
    name: str = strawberry.field(name="itemName")


def _item_schema(
    *,
    input_override: type[object] | None = None,
    hide_private: bool = False,
) -> tuple[DjangoSchema, type[DjangoType]]:
    class CategoryNode(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[product_models.Category],
            info: strawberry.Info,
        ) -> QuerySet[product_models.Category]:
            del cls, info
            return queryset.filter(is_private=False) if hide_private else queryset

    class ItemNode(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name", "category")
            interfaces = (relay.Node,)

    assert registry.get(product_models.Item) is ItemNode

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = []
            if input_override is not None:
                input_class = input_override

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)

    finalize_django_types()
    return _schema(Mutation), CategoryNode


_OVERRIDE_CREATE = (
    "mutation($d: ItemInput!){ createItem(data:$d){ "
    "node{ name category{ name } } errors{ field messages codes path } } }"
)


@pytest.mark.django_db
def test_relation_input_override_resolves_a_visible_category() -> None:
    """A consumer input override writes a category its declared target hook shows."""
    seed_data(0)
    (category,) = categories_from_seed(("Override category", False))
    schema, category_type = _item_schema(
        input_override=_CategoryRelationOverride,
        hide_private=True,
    )
    payload = _post(
        schema,
        _OVERRIDE_CREATE,
        {
            "d": {
                "name": "Override item",
                "categoryId": global_id_for(category_type, category.pk),
            },
        },
    )
    assert payload == {
        "data": {
            "createItem": {
                "node": {"name": "Override item", "category": {"name": category.name}},
                "errors": [],
            },
        },
    }
    assert list(product_models.Item.objects.values_list("name", "category_id")) == [
        ("Override item", category.pk),
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("private", "pk_offset"),
    [pytest.param(True, 0, id="hidden"), pytest.param(False, 1000, id="missing")],
)
def test_relation_input_override_keeps_visibility_and_existence_validation(
    *,
    private: bool,
    pk_offset: int,
) -> None:
    """A consumer input override still refuses a category its target hook hides or no row holds.

    The relation decodes through ``CategoryNode.get_queryset``: a private category and a key
    no row holds are both the ``categoryId`` relation error, and no item is written.
    """
    seed_data(0)
    (category,) = categories_from_seed(("Override category", private))
    schema, category_type = _item_schema(
        input_override=_CategoryRelationOverride,
        hide_private=True,
    )
    assert category.pk is not None
    payload = _post(
        schema,
        _OVERRIDE_CREATE,
        {
            "d": {
                "name": "Override item",
                "categoryId": global_id_for(category_type, category.pk + pk_offset),
            },
        },
    )
    assert payload == {
        "data": {"createItem": {"node": None, "errors": [_error("categoryId")]}},
    }
    assert list(product_models.Item.objects.values_list("name", "category_id")) == []


@pytest.mark.django_db
def test_matching_mutations_share_one_custom_input_type() -> None:
    """The same custom input and effective fields serve both live mutations."""

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    @strawberry.input
    class BranchNaming:
        name: str = strawberry.field(name="branchName")

    class FirstCreate(DjangoMutation):
        class Meta:
            model = library_models.Branch
            operation = "create"
            fields = ("name", "city")
            input_class = BranchNaming
            permission_classes = []

    class SecondCreate(DjangoMutation):
        class Meta:
            model = library_models.Branch
            operation = "create"
            exclude = ("isil",)
            input_class = BranchNaming
            permission_classes = []

    @strawberry.type
    class Mutation:
        first_create = DjangoMutationField(FirstCreate)
        second_create = DjangoMutationField(SecondCreate)

    finalize_django_types()
    assert registry.get(library_models.Branch) is BranchType
    schema = _schema(Mutation)
    payload = _post(
        schema,
        "mutation($a: BranchCityNameInput!, $b: BranchCityNameInput!) { "
        "firstCreate(data:$a){ result{ name city } errors{ field } } "
        "secondCreate(data:$b){ result{ name city } errors{ field } } }",
        {
            "a": {"branchName": "First", "city": "Boston"},
            "b": {"branchName": "Second", "city": "Portland"},
        },
    )
    assert payload == {
        "data": {
            "firstCreate": {"result": {"name": "First", "city": "Boston"}, "errors": []},
            "secondCreate": {"result": {"name": "Second", "city": "Portland"}, "errors": []},
        },
    }
    assert list(library_models.Branch.objects.order_by("name").values_list("name", "city")) == [
        ("First", "Boston"),
        ("Second", "Portland"),
    ]


def _book_schema(
    *,
    operation: str = "create",
    raw_genres: bool = False,
    partial_input_override: type[object] | None = None,
    register_targets: bool = True,
    hide_secret: bool = False,
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType] | None, type[DjangoType] | None]:
    genre_type = shelf_type = None
    if register_targets:

        class GenreNode(DjangoType):
            class Meta:
                model = library_models.Genre
                fields = ("id", "name")
                interfaces = () if raw_genres else (relay.Node,)

            @classmethod
            @override
            def get_queryset(
                cls,
                queryset: QuerySet[library_models.Genre],
                info: strawberry.Info,
            ) -> QuerySet[library_models.Genre]:
                del cls, info
                return queryset.exclude(name="Secret") if hide_secret else queryset

        class ShelfNode(DjangoType):
            class Meta:
                model = library_models.Shelf
                fields = ("id", "code")
                interfaces = (relay.Node,)

        genre_type, shelf_type = GenreNode, ShelfNode

    class BookNode(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    selected_operation = operation

    class WriteBook(DjangoMutation):
        class Meta:
            model = library_models.Book
            operation = selected_operation
            permission_classes = []
            if partial_input_override is not None:
                partial_input_class = partial_input_override
            if register_targets and not raw_genres:
                fields = ("title", "shelf", "genres")

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(WriteBook)

    finalize_django_types()
    return _schema(Mutation), BookNode, genre_type, shelf_type


def _shelf() -> library_models.Shelf:
    branch = library_models.Branch.objects.create(name="Main")
    return library_models.Shelf.objects.create(code="S1", branch=branch)


def _write_book_with_genres(*names: str) -> JSONObject:
    """Create a book over a hook hiding the ``Secret`` genre, sending the genres ``names``."""
    shelf = _shelf()
    _ = library_models.Genre.objects.create(name="Visible")
    _ = library_models.Genre.objects.create(name="Secret")
    schema, _, genre_type, shelf_type = _book_schema(hide_secret=True)
    assert genre_type is not None
    assert shelf_type is not None
    members = [library_models.Genre.objects.get(name=name) for name in names]
    return _post(
        schema,
        "mutation($d: BookGenresShelfTitleInput!){ write(data:$d){ "
        "node{ title } errors{ field messages codes path } } }",
        {
            "d": {
                "title": "Requested",
                "shelfId": global_id_for(shelf_type, shelf.pk),
                "genres": [global_id_for(genre_type, row.pk) for row in members],
            },
        },
    )


@pytest.mark.django_db
def test_m2m_relay_members_the_target_shows_are_attached() -> None:
    """A Relay member set the target type's hook shows is attached to the created book."""
    payload = _write_book_with_genres("Visible")
    assert payload == {"data": {"write": {"node": {"title": "Requested"}, "errors": []}}}
    assert list(library_models.Book.objects.values_list("title", flat=True)) == ["Requested"]
    assert list(
        library_models.Book.genres.through.objects.values_list("genre__name", flat=True),
    ) == ["Visible"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "names",
    [
        pytest.param(("Secret",), id="hidden"),
        pytest.param(("Visible", "Secret"), id="mixed"),
    ],
)
def test_m2m_relay_members_are_checked_against_the_target_visibility(
    names: tuple[str, ...],
) -> None:
    """One hidden id refuses the entire client set: the ``genres`` error, no book, no member."""
    payload = _write_book_with_genres(*names)
    assert payload == {"data": {"write": {"node": None, "errors": [_error("genres")]}}}
    assert list(library_models.Book.objects.values_list("title", flat=True)) == []
    assert (
        list(library_models.Book.genres.through.objects.values_list("genre_id", flat=True)) == []
    )


@contextmanager
def _refuse_genres() -> Generator[None, None, None]:
    def refuse(action: str, **kwargs: object) -> None:
        del kwargs
        if action == "post_add":
            raise ValidationError(
                {
                    "genres": ValidationError("Genres are frozen.", code="frozen"),
                    "shelf_id": "Shelf rejected with the genres.",
                },
            )

    through = library_models.Book.genres.through
    m2m_changed.connect(refuse, sender=through, weak=False)
    try:
        yield
    finally:
        m2m_changed.disconnect(refuse, sender=through)


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
def test_m2m_signal_refusal_rekeys_errors_and_rolls_back_row_and_members(operation: str) -> None:
    """A post-add refusal rolls back the row write and restores an update's prior member set."""
    shelf = _shelf()
    stored = library_models.Genre.objects.create(name="Stored")
    frozen = library_models.Genre.objects.create(name="Frozen")
    schema, book_type, genre_type, shelf_type = _book_schema(operation=operation)
    assert genre_type is not None
    assert shelf_type is not None
    variables: dict[str, object]
    if operation == "create":
        book = None
        query = (
            "mutation($d: BookGenresShelfTitleInput!){ write(data:$d){ node{ id } errors{ "
            "field messages codes path } } }"
        )
        variables = {
            "d": {
                "title": "Refused",
                "shelfId": global_id_for(shelf_type, shelf.pk),
                "genres": [global_id_for(genre_type, frozen.pk)],
            },
        }
    else:
        book = library_models.Book.objects.create(title="Kept", shelf=shelf)
        book.genres.set([stored])
        query = (
            "mutation($id: ID!, $d: BookGenresShelfTitlePartialInput!){ write(id:$id, "
            "data:$d){ node{ id } errors{ field messages codes path } } }"
        )
        variables = {
            "id": global_id_for(book_type, book.pk),
            "d": {"title": "Refused", "genres": [global_id_for(genre_type, frozen.pk)]},
        }
    with _refuse_genres():
        payload = _post(schema, query, variables)
    assert payload == {
        "data": {
            "write": {
                "node": None,
                "errors": [
                    {
                        "field": "genres",
                        "messages": ["Genres are frozen."],
                        "codes": ["frozen"],
                        "path": ["genres"],
                    },
                    {
                        "field": "shelfId",
                        "messages": ["Shelf rejected with the genres."],
                        "codes": [],
                        "path": ["shelfId"],
                    },
                ],
            },
        },
    }
    assert list(library_models.Book.objects.values_list("title", flat=True)) == (
        [] if book is None else ["Kept"]
    )
    pairs = set(library_models.Book.genres.through.objects.values_list("book_id", "genre_id"))
    assert pairs == (set() if book is None else {(book.pk, stored.pk)})


@contextmanager
def _refuse_save(model: type[Model], field: str) -> Generator[None, None, None]:
    def refuse(**kwargs: object) -> None:
        del kwargs
        raise ValidationError({field: ValidationError("Refused at save.", code="refused")})

    pre_save.connect(refuse, sender=model, weak=False)
    try:
        yield
    finally:
        pre_save.disconnect(refuse, sender=model)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error_key", "field", "path"),
    [
        pytest.param("name", "itemName", ["itemName"], id="renamed-input"),
        pytest.param("category", "categoryId", ["categoryId"], id="relation-name"),
        pytest.param("category_id", "categoryId", ["categoryId"], id="relation-attname"),
        pytest.param("is_private", "isPrivate", ["isPrivate"], id="multi-word"),
        pytest.param("code", "code", ["code"], id="unknown-model-field"),
        pytest.param(
            "shelves.1.code",
            "shelves.1.code",
            ["shelves", "1", "code"],
            id="dotted-verbatim",
        ),
    ],
)
def test_model_save_errors_follow_the_model_to_input_wire_key_map(
    error_key: str,
    field: str,
    path: list[str],
) -> None:
    """Save-time names resolve through model fields, explicit input names and relation attnames."""
    seed_data(0)
    (category,) = categories_from_seed(("Save category", False))
    schema, category_type = _item_schema(input_override=_RenamedItemName)
    with _refuse_save(product_models.Item, error_key):
        payload = _post(
            schema,
            (
                "mutation($d: ItemInput!){ createItem(data:$d){ node{ id } errors{ field "
                "messages codes path } } }"
            ),
            {
                "d": {
                    "itemName": "Refused",
                    "categoryId": global_id_for(category_type, category.pk),
                },
            },
        )
    assert payload == {
        "data": {
            "createItem": {
                "node": None,
                "errors": [
                    {
                        "field": field,
                        "messages": ["Refused at save."],
                        "codes": ["refused"],
                        "path": path,
                    },
                ],
            },
        },
    }
    assert not product_models.Item.objects.exists()


class _UnderscorePrefixConverter(NameConverter):
    @override
    def apply_naming_config(self, name: str) -> str:
        base = super().apply_naming_config(name)
        return f"n_{base}" if "_" in name else base


@strawberry.input
class _EditionUnnamedFields:
    isbn_13: str
    isbn_10: str | None = strawberry.field(default=UNSET)
    publisher_2_id: int | None = strawberry.field(default=UNSET)


@strawberry.input
class _PrintingUnnamedBoundWith:
    bound_with: list[str] | None = strawberry.field(default=UNSET)


def _config(
    name: str,
) -> tuple[StrawberryConfig, tuple[str, str, str], str, tuple[str, str]]:
    """``(config, consumer names, consumer bound_with name, generated publisher / edition ids)``."""
    if name == "default":
        return (
            StrawberryConfig(),
            ("isbn13", "isbn10", "publisher2Id"),
            "boundWith",
            ("publisherId", "editionId"),
        )
    if name == "snake":
        return (
            StrawberryConfig(auto_camel_case=False),
            ("isbn_13", "isbn_10", "publisher_2_id"),
            "bound_with",
            ("publisher_id", "edition_id"),
        )
    assert name == "custom"
    return (
        StrawberryConfig(name_converter=_UnderscorePrefixConverter()),
        ("n_isbn13", "n_isbn10", "n_publisher2Id"),
        "n_boundWith",
        ("n_publisherId", "n_editionId"),
    )


def _edition_schema(config: StrawberryConfig) -> DjangoSchema:
    class PublisherNode(DjangoType):
        class Meta:
            model = library_models.Publisher
            fields = ("id", "name")

    class EditionNode(DjangoType):
        class Meta:
            model = library_models.Edition
            fields = ("isbn_13",)

    assert registry.get(library_models.Publisher) is PublisherNode
    assert registry.get(library_models.Edition) is EditionNode

    class CreateEdition(DjangoMutation):
        class Meta:
            model = library_models.Edition
            operation = "create"
            input_class = _EditionUnnamedFields
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(CreateEdition)

    finalize_django_types()
    return _schema(Mutation, config=config)


_EDITION_WRITE = (
    "mutation($d: EditionInput!){ write(data:$d){ result{ __typename } errors{ field "
    "path codes } } }"
)


def _edition_naming_schema(
    naming: str,
) -> tuple[DjangoSchema, library_models.Publisher, tuple[str, str, str], str]:
    """``(schema, publisher, consumer names, generated publisher id)`` under ``naming``.

    Stores the ``978-dup`` edition first and asserts ``EditionInput`` publishes the consumer
    fields and the generated ``publisher`` relation under the configuration's names.
    """
    publisher = library_models.Publisher.objects.create(name="P-Unnamed", house_code="PU")
    library_models.Edition.objects.create(isbn_13="978-dup", publisher=publisher)
    config, published, _, (publisher_id, _) = _config(naming)
    schema = _edition_schema(config)
    introspection = _post(schema, '{ __type(name: "EditionInput") { inputFields { name } } }')
    assert {
        json_at(field, "name")
        for field in json_list(introspection, "data", "__type", "inputFields")
    } == {*published, "imprint", publisher_id}
    return schema, publisher, published, publisher_id


@pytest.mark.django_db
@pytest.mark.parametrize("naming", ["default", "snake", "custom"])
def test_consumer_and_generated_fields_write_under_the_executing_schemas_names(
    naming: str,
) -> None:
    """A valid edition sent under the executing schema's names writes every named column.

    The generated ``publisher`` relation and the unnamed consumer ``isbn_10`` and
    ``publisher_2_id`` fields, sent under the names the converter published, are stored.
    """
    schema, publisher, published, publisher_id = _edition_naming_schema(naming)
    isbn_13, isbn_10, publisher_2_id = published
    payload = _post(
        schema,
        _EDITION_WRITE,
        {
            "d": {
                publisher_id: publisher.pk,
                isbn_13: "978-valid",
                isbn_10: "0-00",
                publisher_2_id: publisher.pk,
            },
        },
    )
    assert payload == {
        "data": {"write": {"result": {"__typename": "EditionNode"}, "errors": []}},
    }
    written = library_models.Edition.objects.get(pk="978-valid")
    assert (
        written.isbn_10,
        read_attr(written, "publisher_id"),
        read_attr(written, "publisher_2_id"),
    ) == ("0-00", publisher.pk, publisher.pk)
    assert list(
        library_models.Edition.objects.order_by("pk").values_list("isbn_13", flat=True),
    ) == ["978-dup", "978-valid"]


@pytest.mark.django_db
@pytest.mark.parametrize("naming", ["default", "snake", "custom"])
@pytest.mark.parametrize(
    "refusal",
    [
        "unique",
        "null",
        "relation",
        "save",
    ],
)
def test_consumer_and_generated_fields_key_each_refusal_to_the_executing_schema(
    naming: str,
    refusal: str,
) -> None:
    """Unnamed consumer fields and generated fields alike take the executing schema's names.

    The generated ``publisher`` relation is sent under the name the schema's converter
    published (``publisherId``, ``publisher_id``, ``n_publisherId``), and each decode,
    validation and save refusal is keyed to that schema's published input name, with no
    edition written. The explicit ``null`` on the ``blank=True`` ``isbn_10`` is held by two
    guards in series: the decode refusal
    (``django_strawberry_framework/mutations/resolvers.py::_explicit_null_error``) and, past
    it, the failed INSERT's naming
    (``django_strawberry_framework/utils/write_values.py::refused_as_prepared``).
    """
    schema, publisher, published, publisher_id = _edition_naming_schema(naming)
    isbn_13, isbn_10, publisher_2_id = published
    data, field, code = {
        "unique": ({isbn_13: "978-dup"}, isbn_13, "unique"),
        "null": ({isbn_13: "978-null", isbn_10: None}, isbn_10, "null"),
        "relation": ({isbn_13: "978-rel", publisher_2_id: 999999}, publisher_2_id, "invalid"),
        "save": ({isbn_13: "978-save", isbn_10: "0-00"}, isbn_10, "refused"),
    }[refusal]
    variables = {"d": {publisher_id: publisher.pk, **data}}
    # Setup only: the save refusal is a ``pre_save`` receiver connected around the post.
    if refusal == "save":
        with _refuse_save(library_models.Edition, "isbn_10"):
            payload = _post(schema, _EDITION_WRITE, variables)
    else:
        payload = _post(schema, _EDITION_WRITE, variables)
    assert payload == {
        "data": {
            "write": {
                "result": None,
                "errors": [{"field": field, "path": [field], "codes": [code]}],
            },
        },
    }
    assert list(
        library_models.Edition.objects.order_by("pk").values_list("isbn_13", flat=True),
    ) == ["978-dup"]


def _printing_schema(config: StrawberryConfig) -> DjangoSchema:
    class EditionNode(DjangoType):
        class Meta:
            model = library_models.Edition
            fields = ("isbn_13",)

    class PrintingNode(DjangoType):
        class Meta:
            model = library_models.Printing
            fields = ("id",)

    assert registry.get(library_models.Edition) is EditionNode
    assert registry.get(library_models.Printing) is PrintingNode

    class CreatePrinting(DjangoMutation):
        class Meta:
            model = library_models.Printing
            operation = "create"
            input_class = _PrintingUnnamedBoundWith
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(CreatePrinting)

    finalize_django_types()
    return _schema(
        Mutation,
        config=config,
        resource_policy=ResourcePolicy(max_relation_ids_per_mutation=1),
    )


def _post_bound_with(naming: str, bound_with: list[str]) -> tuple[JSONObject, list[str]]:
    """Create a printing over ``978-a`` binding ``bound_with`` under ``naming``.

    Returns the payload and the ``INSERT`` / ``UPDATE`` statements naming the printing table;
    the schema's ``max_relation_ids_per_mutation`` is 1.
    """
    publisher = library_models.Publisher.objects.create(name="P-Bound", house_code="PB")
    for isbn in ("978-a", "978-b"):
        library_models.Edition.objects.create(isbn_13=isbn, publisher=publisher)
    config, _, bound_with_name, (_, edition_id) = _config(naming)
    schema = _printing_schema(config)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($d: PrintingInput!){ write(data:$d){ result{ id } errors{ field } } }",
            {"d": {edition_id: "978-a", bound_with_name: bound_with}},
        )
    table = connection.ops.quote_name(library_models.Printing._meta.db_table)
    writes = [
        row["sql"]
        for row in captured
        if row["sql"].lstrip().upper().startswith(("INSERT ", "UPDATE ")) and table in row["sql"]
    ]
    return payload, writes


@pytest.mark.django_db
@pytest.mark.parametrize("naming", ["default", "snake", "custom"])
def test_unnamed_raw_relation_list_at_its_budget_is_written(naming: str) -> None:
    """A raw ISBN relation list at the relation budget is written under every naming configuration.

    The generated ``edition`` relation and the consumer ``bound_with`` list, sent under the
    executing schema's names, store one printing in one write.
    """
    payload, writes = _post_bound_with(naming, ["978-a"])
    written = library_models.Printing.objects.get()
    assert payload == {"data": {"write": {"result": {"id": written.pk}, "errors": []}}}
    assert written.edition_id == "978-a"
    assert list(written.bound_with.values_list("pk", flat=True)) == ["978-a"]
    assert len(writes) == 1, writes


@pytest.mark.django_db
@pytest.mark.parametrize("naming", ["default", "snake", "custom"])
def test_unnamed_raw_relation_list_is_charged_before_any_write(naming: str) -> None:
    """Raw ISBN relation lists keep their relation budget under every naming configuration.

    The generated ``edition`` relation and the consumer ``bound_with`` list are both
    sent under the executing schema's names; the budget charges the list by its input
    attr, so every configuration refuses the over-bound list before any write.
    """
    payload, writes = _post_bound_with(naming, ["978-a", "978-b"])
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Request exceeds the max_relation_ids_per_mutation resource bound: one mutation "
                    "field carries more relation ids than the policy allows (2 charged, 1 allowed)."
                ),
                "extensions": {
                    "code": "RESOURCE_LIMIT_EXCEEDED",
                    "bound": "max_relation_ids_per_mutation",
                    "limit": 1,
                    "charged": 2,
                },
            },
        ],
    }
    assert writes == [], writes
    assert not library_models.Printing.objects.exists()


@pytest.mark.django_db
def test_raw_pk_m2m_missing_member_preserves_the_stored_set() -> None:
    """A missing raw Genre key refuses the update and leaves the earlier relation set intact."""
    shelf = _shelf()
    book = library_models.Book.objects.create(title="Seeded", shelf=shelf)
    existing = library_models.Genre.objects.create(name="Stored")
    book.genres.set([existing])
    schema, book_type, _, _ = _book_schema(operation="update", raw_genres=True)
    assert existing.pk is not None
    payload = _post(
        schema,
        (
            "mutation($id: ID!, $d: BookPartialInput!){ write(id:$id, data:$d){ node{ id } "
            "errors{ field messages codes path } } }"
        ),
        {"id": global_id_for(book_type, book.pk), "d": {"genres": [existing.pk + 9999]}},
    )
    assert payload == {"data": {"write": {"node": None, "errors": [_error("genres")]}}}
    book.refresh_from_db()
    assert book.title == "Seeded"
    assert list(book.genres.values_list("pk", flat=True)) == [existing.pk]


@strawberry.input
class _JsonGenres:
    genres: JSON | None = strawberry.field(default=UNSET)


def _write_json_genres(shape: str) -> tuple[JSONObject, library_models.Book]:
    """Update a book holding ``Stored`` with ``genres`` sent as ``shape`` of ``Replacement``.

    The update's ``genres`` is a consumer ``JSON`` field over the raw-pk M2M; it also renames
    the book ``After``.
    """
    book = library_models.Book.objects.create(title="Before", shelf=_shelf())
    existing = library_models.Genre.objects.create(name="Stored")
    other = library_models.Genre.objects.create(name="Replacement")
    book.genres.set([existing])
    schema, book_type, _, _ = _book_schema(
        operation="update",
        raw_genres=True,
        partial_input_override=_JsonGenres,
    )
    value: object = {
        "number": other.pk,
        "string": str(other.pk),
        "object": {str(other.pk): True},
        "list": [other.pk],
        "empty-list": [],
    }[shape]
    payload = _post(
        schema,
        "mutation($id: ID!, $d: BookPartialInput!){ write(id:$id,data:$d){ node{ title } "
        "errors{ field messages codes path } } }",
        {"id": global_id_for(book_type, book.pk), "d": {"title": "After", "genres": value}},
    )
    book.refresh_from_db()
    return payload, book


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shape", "members"),
    [
        pytest.param("list", ["Replacement"], id="list"),
        pytest.param("empty-list", [], id="empty-list"),
    ],
)
def test_raw_pk_m2m_custom_input_binds_a_list(shape: str, members: list[str]) -> None:
    """An overridden JSON field binds an M2M list: it replaces the stored set, empty clears it."""
    payload, book = _write_json_genres(shape)
    assert payload == {"data": {"write": {"node": {"title": "After"}, "errors": []}}}
    assert book.title == "After"
    assert list(book.genres.values_list("name", flat=True)) == members


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["number", "string", "object"])
def test_raw_pk_m2m_custom_input_requires_a_list(shape: str) -> None:
    """An overridden JSON field refuses an atom or object before saving: the ``genres`` error."""
    payload, book = _write_json_genres(shape)
    assert payload == {"data": {"write": {"node": None, "errors": [_error("genres")]}}}
    assert book.title == "Before"
    assert list(book.genres.values_list("name", flat=True)) == ["Stored"]


def _write_unregistered_relations(
    shelf_offset: int,
    genre_offset: int,
) -> tuple[JSONObject, library_models.Shelf, library_models.Genre]:
    """Create a book over unregistered targets, its raw keys offset past the saved rows."""
    shelf = _shelf()
    genre = library_models.Genre.objects.create(name="Real")
    schema, _, _, _ = _book_schema(register_targets=False)
    assert registry.get(library_models.Shelf) is None
    assert registry.get(library_models.Genre) is None
    assert shelf.pk is not None
    assert genre.pk is not None
    payload = _post(
        schema,
        "mutation($d: BookInput!){ write(data:$d){ node{ title } errors{ field messages codes path } } }",
        {
            "d": {
                "title": "Requested",
                "shelfId": shelf.pk + shelf_offset,
                "genres": [genre.pk + genre_offset],
            },
        },
    )
    return payload, shelf, genre


@pytest.mark.django_db
def test_unregistered_raw_relations_accept_saved_keys_without_a_type_hook() -> None:
    """Unregistered targets accept a saved raw FK key and a saved raw M2M key."""
    payload, shelf, genre = _write_unregistered_relations(0, 0)
    assert payload == {"data": {"write": {"node": {"title": "Requested"}, "errors": []}}}
    assert list(library_models.Book.objects.values_list("title", "shelf_id")) == [
        ("Requested", shelf.pk),
    ]
    assert list(library_models.Book.genres.through.objects.values_list("genre_id", flat=True)) == [
        genre.pk,
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shelf_offset", "genre_offset", "field"),
    [
        pytest.param(9999, 0, "shelfId", id="missing-shelf"),
        pytest.param(0, 9999, "genres", id="missing-genre"),
    ],
)
def test_unregistered_raw_relations_validate_existence_without_a_type_hook(
    shelf_offset: int,
    genre_offset: int,
    field: str,
) -> None:
    """Unregistered targets refuse a missing FK or M2M key as that relation's error, no write."""
    payload, _, _ = _write_unregistered_relations(shelf_offset, genre_offset)
    assert payload == {"data": {"write": {"node": None, "errors": [_error(field)]}}}
    assert list(library_models.Book.objects.values_list("title", "shelf_id")) == []
    assert (
        list(library_models.Book.genres.through.objects.values_list("genre_id", flat=True)) == []
    )


def _update_object_id(
    object_id: int | None,
) -> tuple[JSONObject, library_models.TaggedItem, library_models.Branch, library_models.Branch]:
    """Update a tag on ``Scalar connector`` with ``objectId: object_id``.

    ``None`` sends the pk of the second branch, ``Alternate connector``. Returns the payload,
    the refreshed tag and the two branches.
    """
    branch = library_models.Branch.objects.create(name="Scalar connector")
    other = library_models.Branch.objects.create(name="Alternate connector")
    assert other.pk != branch.pk
    tagged = library_models.TaggedItem.objects.create(content_object=branch, tag="alpha")

    class TaggedItemNode(DjangoType):
        class Meta:
            model = library_models.TaggedItem
            fields = ("id", "tag", "object_id")
            interfaces = (relay.Node,)

    class UpdateTaggedItem(DjangoMutation):
        class Meta:
            model = library_models.TaggedItem
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(UpdateTaggedItem)

    finalize_django_types()
    schema = _schema(Mutation)
    payload = _post(
        schema,
        (
            "mutation($id: ID!, $d: TaggedItemPartialInput!){ write(id:$id, data:$d){ node{ "
            "tag } errors{ field messages codes path } } }"
        ),
        {
            "id": global_id_for(TaggedItemNode, tagged.pk),
            "d": {"objectId": other.pk if object_id is None else object_id},
        },
    )
    tagged.refresh_from_db()
    return payload, tagged, branch, other


@pytest.mark.django_db
def test_partial_update_writes_a_changed_scalar_column_whose_name_ends_in_id() -> None:
    """A scalar ``object_id`` accepts a changed positive value and stores it."""
    payload, tagged, branch, other = _update_object_id(None)
    assert payload == {"data": {"write": {"node": {"tag": "alpha"}, "errors": []}}}
    assert (tagged.tag, tagged.object_id) == ("alpha", other.pk)
    assert library_models.Branch.objects.get(pk=branch.pk).name == "Scalar connector"
    assert library_models.Branch.objects.get(pk=other.pk).name == "Alternate connector"


@pytest.mark.django_db
def test_partial_update_validates_a_scalar_column_whose_name_ends_in_id() -> None:
    """A scalar ``object_id`` refuses a negative value as its ``min_value`` error, row kept."""
    payload, tagged, branch, other = _update_object_id(-5)
    assert payload == {
        "data": {
            "write": {
                "node": None,
                "errors": [
                    {
                        "field": "objectId",
                        "messages": ["Ensure this value is greater than or equal to 0."],
                        "codes": ["min_value"],
                        "path": ["objectId"],
                    },
                ],
            },
        },
    }
    assert (tagged.tag, tagged.object_id) == ("alpha", branch.pk)
    assert library_models.Branch.objects.get(pk=branch.pk).name == "Scalar connector"
    assert library_models.Branch.objects.get(pk=other.pk).name == "Alternate connector"


def _update_imprint(
    sent: dict[str, object],
) -> tuple[library_models.Edition, library_models.Publisher, library_models.Publisher]:
    """Update an edition's ``imprint`` beside ``sent``; return the refreshed row and publishers.

    The edition links ``publisher`` and the nullable ``publisher_2``. Asserts the write
    succeeds and reads no publisher row.
    """
    publisher = library_models.Publisher.objects.create(name="Primary", house_code="PRIMARY")
    other = library_models.Publisher.objects.create(name="Second", house_code="SECOND")
    edition = library_models.Edition.objects.create(
        isbn_13="978-nullable",
        publisher=publisher,
        publisher_2=other,
    )

    class PublisherNode(DjangoType):
        class Meta:
            model = library_models.Publisher
            fields = ("id", "name")

    class EditionNode(DjangoType):
        class Meta:
            model = library_models.Edition
            fields = ("isbn_13", "imprint")

    assert registry.get(library_models.Publisher) is PublisherNode
    assert registry.get(library_models.Edition) is EditionNode

    class UpdateEdition(DjangoMutation):
        class Meta:
            model = library_models.Edition
            operation = "update"
            fields = ("imprint", "publisher_2")
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(UpdateEdition)

    finalize_django_types()
    schema = _schema(Mutation)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            (
                "mutation($id: ID!, $d: EditionImprintPublisher_u2PartialInput!){ write(id:$id, "
                "data:$d){ result{ imprint } errors{ field messages codes path } } }"
            ),
            {"id": edition.pk, "d": {"imprint": "updated", **sent}},
        )
    assert payload == {"data": {"write": {"result": {"imprint": "updated"}, "errors": []}}}
    publisher_table = connection.ops.quote_name(library_models.Publisher._meta.db_table)
    assert not [
        row["sql"]
        for row in captured
        if row["sql"].lstrip().upper().startswith("SELECT")
        and f"FROM {publisher_table}" in row["sql"]
    ]
    edition.refresh_from_db()
    assert edition.imprint == "updated"
    assert read_attr(edition, "publisher_id") == publisher.pk
    return edition, publisher, other


@pytest.mark.django_db
def test_explicit_null_on_a_nullable_foreign_key_clears_the_stored_relation() -> None:
    """A real nullable FK sent ``null`` clears its stored relation, the other FK kept."""
    edition, _, _ = _update_imprint({"publisher2Id": None})
    assert read_attr(edition, "publisher_2_id") is None


@pytest.mark.django_db
def test_a_scalar_update_omitting_a_nullable_foreign_key_keeps_the_stored_relation() -> None:
    """A real nullable FK a scalar update omits stays linked to its stored row."""
    edition, _, other = _update_imprint({})
    assert read_attr(edition, "publisher_2_id") == other.pk


def _lock_item_schema(*, select_for_update: bool) -> tuple[DjangoSchema, type[DjangoType]]:
    """A holder ``updateItem`` whose ``Meta.select_for_update`` is ``select_for_update``."""

    class CategoryNode(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class ItemNode(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            interfaces = (relay.Node,)

    lock = select_for_update

    class UpdateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "update"
            permission_classes = []
            select_for_update = lock

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)

    del CategoryNode
    finalize_django_types()
    return _schema(Mutation), ItemNode


@pytest.mark.django_db
@pytest.mark.parametrize("select_for_update", [True, False], ids=["locked", "unlocked"])
def test_update_locks_its_located_row_only_when_select_for_update_is_on(
    *,
    select_for_update: bool,
) -> None:
    """``Meta.select_for_update = False`` updates cleanly and drops only the row lock.

    The opt-out weakens concurrency, never the envelope: the rename commits with empty
    ``errors`` either way. On a backend with ``FOR UPDATE`` the located row's read carries it
    exactly when the mutation keeps the default lock; SQLite has none, so there both arms read
    alike. Both ids are controls on SQLite (no package line distinguishes them there); the
    ``FOR UPDATE`` clause is pinned on the Postgres tier only.
    """
    seed_data(1)
    item = product_models.Item.objects.earliest("pk")
    schema, item_type = _lock_item_schema(select_for_update=select_for_update)

    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($id: ID!, $d: ItemPartialInput!){ updateItem(id:$id, data:$d){ "
            "node{ name } errors{ field } } }",
            {"id": global_id_for(item_type, item.pk), "d": {"name": "Relocked"}},
        )

    assert payload == {"data": {"updateItem": {"node": {"name": "Relocked"}, "errors": []}}}
    assert product_models.Item.objects.get(pk=item.pk).name == "Relocked"
    item_table = connection.ops.quote_name(product_models.Item._meta.db_table)
    locked_reads = [
        row["sql"]
        for row in captured
        if row["sql"].startswith("SELECT")
        and f"FROM {item_table}" in row["sql"]
        and "FOR UPDATE" in row["sql"]
    ]
    assert bool(locked_reads) is (
        select_for_update and connection.features.has_select_for_update
    ), locked_reads


def _sibling_joined_item_schema(
    *,
    select_for_update: bool,
) -> tuple[DjangoSchema, type[DjangoType]]:
    """Holder ``updateItem`` / ``deleteItem`` over a hook that joins each item's siblings."""

    class CategoryNode(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class ItemNode(DjangoType):
        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[product_models.Item],
            info: strawberry.Info[object, object],
        ) -> QuerySet[product_models.Item]:
            # A to-many hop: an item is yielded once per item of its category.
            return queryset.filter(category__items__isnull=False)

        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            interfaces = (relay.Node,)

    lock = select_for_update

    class UpdateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "update"
            permission_classes = []
            select_for_update = lock

    class DeleteItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "delete"
            permission_classes = []
            select_for_update = lock

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)
        delete_item = DjangoMutationField(DeleteItem)

    del CategoryNode
    finalize_django_types()
    return _schema(Mutation), ItemNode


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "root",
        "document",
        "answered",
        "stored",
    ),
    [
        pytest.param(
            "updateItem",
            'mutation($id: ID!){ updateItem(id: $id, data: {name: "Renamed"}){ '
            "node{ name } errors{ field } } }",
            "Renamed",
            ["Renamed"],
            id="update",
        ),
        pytest.param(
            "deleteItem",
            "mutation($id: ID!){ deleteItem(id: $id){ node{ name } errors{ field } } }",
            "Located",
            [],
            id="delete",
        ),
    ],
)
@pytest.mark.parametrize("select_for_update", [True, False], ids=["locked", "unlocked"])
def test_a_row_the_hook_yields_twice_is_located_once(
    *,
    root: str,
    document: str,
    answered: str,
    stored: list[str],
    select_for_update: bool,
) -> None:
    """An update or delete locates a visible row however many times the hook's join yields it.

    ``ItemNode.get_queryset`` filters across the category's items, so an item sharing its
    category with a second item is yielded twice. The locate reads it as one row with the
    row lock on or off: the rename commits, and the delete removes the row and returns it.
    """
    seed_data(2)
    item = product_models.Item.objects.earliest("pk")
    assert product_models.Item.objects.filter(category_id=item.category_id).count() == 2
    product_models.Item.objects.filter(pk=item.pk).update(name="Located")
    schema, item_type = _sibling_joined_item_schema(select_for_update=select_for_update)

    payload = _post(schema, document, {"id": global_id_for(item_type, item.pk)})

    assert payload == {"data": {root: {"node": {"name": answered}, "errors": []}}}
    assert list(product_models.Item.objects.filter(pk=item.pk).values_list("name", flat=True)) == (
        stored
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_permission_and_write_hooks_share_the_request_mutation_instance(transport: str) -> None:
    """Public hooks can retain state on the mutation from authorization through saving."""
    calls: list[tuple[str, object]] = []

    class RequestState:
        city = "No request state"

        def check_permission(
            self,
            info: strawberry.Info[object, object],
            operation: str,
            data: object,
            instance: Model | None = None,
        ) -> bool:
            del info, operation, data, instance
            self.city = "Boston"
            calls.append(("permission", self))
            return True

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class BranchForm(forms.ModelForm[library_models.Branch]):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class PlainForm(forms.Form):
        name = forms.CharField()

    class BranchSerializer(ModelSerializerBase[library_models.Branch]):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class ModelFormWrite(RequestState, DjangoModelFormMutation):
        class Meta:
            form_class = BranchForm
            operation = "create"
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: Model | None = None,
        ) -> dict[str, object]:
            calls.append(("get_form_kwargs", self))
            return super().get_form_kwargs(
                info,
                data={**data, "city": self.city},
                files=files,
                instance=instance,
            )

    class PlainFormWrite(RequestState, DjangoFormMutation):
        class Meta:
            form_class = PlainForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            calls.append(("perform_mutate", self))
            _ = library_models.Branch.objects.create(
                name=form.cleaned_data["name"],
                city=self.city,
            )

    class SerializerWrite(RequestState, SerializerMutation):
        class Meta:
            serializer_class = BranchSerializer
            operation = "create"
            permission_classes = []

        @override
        def get_serializer_injected_data(
            self,
            info: strawberry.Info[object, object],
            *,
            data: Mapping[str, object],
            hook_context: SerializerHookContext,
        ) -> dict[str, object]:
            calls.append(("get_serializer_injected_data", self))
            return super().get_serializer_injected_data(info, data=data, hook_context=hook_context)

        @override
        def get_serializer_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: Mapping[str, object],
            hook_context: SerializerHookContext,
        ) -> dict[str, object]:
            calls.append(("get_serializer_kwargs", self))
            return super().get_serializer_kwargs(info, data=data, hook_context=hook_context)

        @override
        def get_serializer_save_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: Mapping[str, object],
            hook_context: SerializerHookContext,
        ) -> dict[str, object]:
            del info, data, hook_context
            calls.append(("get_serializer_save_kwargs", self))
            return {"city": self.city}

    @strawberry.type
    class Mutation:
        modelform = DjangoMutationField(ModelFormWrite)
        plain = DjangoMutationField(PlainFormWrite)
        serializer = DjangoMutationField(SerializerWrite)

    finalize_django_types()
    assert registry.get(library_models.Branch) is BranchType
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    document = """
        mutation {
          modelform(data:{name:"ModelForm"}){ result{ city } errors{ field } }
          plain(data:{name:"Plain"}){ ok errors{ field } }
          serializer(data:{name:"Serializer"}){ result{ city } errors{ field } }
        }
    """

    async def post_async() -> object:
        with _MOUNT.serving(schema):
            result = await AsyncTestClient().query(document, url="/graphql-model-flows-async/")
        return response_json(result.response)

    payload = (
        asyncio.run(post_async()) if transport == "async" else _MOUNT.payload(schema, document)
    )
    assert payload == {
        "data": {
            "modelform": {"result": {"city": "Boston"}, "errors": []},
            "plain": {"ok": True, "errors": []},
            "serializer": {"result": {"city": "Boston"}, "errors": []},
        },
    }
    cities = library_models.Branch.objects.order_by("name").values_list("city", flat=True)
    assert list(cities) == ["Boston"] * 3
    assert [name for name, _ in calls] == [
        "permission",
        "get_form_kwargs",
        "permission",
        "perform_mutate",
        "permission",
        "get_serializer_injected_data",
        "get_serializer_kwargs",
        "get_serializer_save_kwargs",
    ]
    holders = [holder for _, holder in calls]
    # Each call's index of the first call made on its own mutation instance.
    assert [next(i for i, seen in enumerate(holders) if seen is holder) for holder in holders] == [
        0,
        0,
        2,
        2,
        4,
        4,
        4,
        4,
    ]
    assert len({id(holder) for holder in holders}) == 3

"""Live GraphQL HTTP tests for the database a mutation's payload is read from.

Django asks the router again for every ``Prefetch`` it runs, whatever database the parent rows
came from. A write's payload is read inside the write's own transaction, so the package names
the write's database on each relation it plans there. Only a relation nothing planned (one read
while the response completes) is the router's to place.

The fakeshop schema publishes no write whose payload reaches every planned shape, so a holder
schema over the library models is mounted beside it. One database shows which reads the router
is asked to place; ``test_write_payload_routing_sharded_api.py`` has a replica holding other
rows and shows the rows served.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

import pytest
import strawberry
from apps.library.models import Book, Branch, CirculationDesk, Genre, Shelf, TaggedItem
from django import forms
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db import connection
from django.db.models import Model, Prefetch, QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import JSONObject, SchemaMount, captured_sql, json_object, response_json
from strategy_schemas import make_django_type
from strawberry.relay import to_base64
from test_prefetch_routing_api import seed_shelves, topics

from django_strawberry_framework import (
    DjangoListField,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    OptimizerHint,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import ModelSerializerBase

if TYPE_CHECKING:
    from collections.abc import Mapping

# Every test declares fresh ``DjangoType`` classes over the library models.
pytestmark = pytest.mark.usefixtures("private_registry")

_SYNC = "graphql-payload-routing/"
_ASYNC = "graphql-payload-routing-async/"
MOUNT = SchemaMount(__name__, _SYNC, async_route=_ASYNC)
urlpatterns = MOUNT.urlpatterns


class Case(NamedTuple):
    """One payload selection, with the hints of the types it reaches, if any.

    ``hint`` is the ``Prefetch`` a book hints for its genres, ``held`` a desk's hint for its
    generic key.

    ``handed_over`` is what Django asks the router for without reading: the model of a reverse
    foreign key, once for each parent it hands the rows of a list to.
    """

    selection: str
    hint: Prefetch[str] | None = None
    strategy: str = "windowed"
    handed_over: tuple[type[Model], ...] = ()
    held: OptimizerHint = OptimizerHint.SKIP


_PAGE = "booksConnection(first: 1) { edges { node { title genres { name } } } }"

#: A list beside an ordered page of the same relation: a reverse foreign key, a generic one.
LISTS_BESIDE_PAGES = {
    "books": "books { title } "
    "booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }",
    "generic": "branch { tags { tag } "
    "tagsConnection(orderBy: [{tag: ASC}]) { edges { node { tag } } } }",
}

#: Every way the optimizer plans a relation below the written row.
PLANNED = [
    pytest.param(Case("branch { name }"), id="join"),
    pytest.param(Case("books { title }", handed_over=(Book,)), id="list"),
    pytest.param(Case("books { title genres { name } }", handed_over=(Book,)), id="nested-list"),
    pytest.param(Case("circulationDesk { name genres { name } }"), id="list-below-a-join"),
    pytest.param(Case(_PAGE), id="window"),
    pytest.param(
        Case(LISTS_BESIDE_PAGES["books"], handed_over=(Book,)),
        id="ordered-page-beside-its-list",
    ),
    pytest.param(
        Case(LISTS_BESIDE_PAGES["generic"], handed_over=(TaggedItem,)),
        id="ordered-generic-page-beside-its-list",
    ),
    pytest.param(
        Case(f"branch {{ shelves {{ {_PAGE} }} }}", handed_over=(Shelf,)),
        id="window-of-many-parents",
    ),
    pytest.param(
        Case(f"branch {{ shelves {{ {_PAGE} }} }}", strategy="lateral", handed_over=(Shelf,)),
        id="lateral-window",
    ),
    pytest.param(
        Case(
            "books { title genres { name } }",
            hint=Prefetch("genres", Genre.objects.all()),
            handed_over=(Book,),
        ),
        id="hint",
    ),
    pytest.param(
        Case(
            "books { title genres { name } }",
            hint=Prefetch("genres", Genre.objects.using("default")),
            handed_over=(Book,),
        ),
        id="hint-naming-the-write-database",
    ),
    pytest.param(
        Case(
            "circulationDesk { name contentObject }",
            held=OptimizerHint.prefetch(
                GenericPrefetch("content_object", [Branch.objects.all()]),
            ),
        ),
        id="hint-of-a-generic-key",
    ),
]

#: One document that reaches both kinds of relation two levels down.
_DEEP = f"books {{ title genres {{ name }} }} {_PAGE}"

#: Each write of a shelf, by flavor. None sets a value another shelf could also hold.
WRITES = {
    "model": 'updateShelf(id: "{id}", data: {topic: "held"})',
    "form": 'updateShelfViaForm(id: "{id}", data: {topic: "held"})',
    "serializer": 'updateShelfViaSerializer(id: "{id}", data: {topic: "held"})',
    "delete": 'deleteShelf(id: "{id}")',
}


class _ShelfForm(forms.ModelForm[Shelf]):
    class Meta:
        model = Shelf
        fields = ("topic",)


class _ShelfSerializer(ModelSerializerBase[Shelf]):
    class Meta:
        model = Shelf
        fields = ("id", "topic")


def _held(root: strawberry.Parent[CirculationDesk]) -> str:
    """Name the row a desk's generic key holds, which no one ``DjangoType`` can publish."""
    return str(read_attr(root.content_object, "name", None))


def payload_schema(
    case: Case,
    *,
    optimizer: bool = True,
    hooks: Mapping[str, object] | None = None,
    alias: str | None = None,
) -> strawberry.Schema:
    """Build one write per flavor over ``Shelf``, and a ``shelves`` list beside them.

    ``alias`` is the database the list names, if any.

    The types have no visibility hook, whose rows the write pipeline pins by itself, unless
    ``hooks`` gives the ``get_queryset`` of one by the type's name.
    """
    hooked = {name: {"get_queryset": hook} for name, hook in (hooks or {}).items()}

    class BookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    class TagOrder(OrderSet):
        class Meta:
            model = TaggedItem
            fields = ["tag"]

    _ = make_django_type(
        "GenreNode",
        Genre,
        ("id", "name"),
        node=False,
        namespace_extra=hooked.get("GenreNode"),
    )
    hint = {} if case.hint is None else {"genres": OptimizerHint.prefetch(case.hint)}
    _ = make_django_type(
        "BookNode",
        Book,
        ("id", "title", "genres"),
        meta_extra={"orderset_class": BookOrder, "optimizer_hints": hint},
        namespace_extra=hooked.get("BookNode"),
    )
    _ = make_django_type(
        "DeskNode",
        CirculationDesk,
        (
            "id",
            "name",
            "genres",
            "content_object",
        ),
        meta_extra={"optimizer_hints": {"content_object": case.held}},
        namespace_extra={"content_object": strawberry.field(resolver=_held)},
    )
    _ = make_django_type(
        "TagNode",
        TaggedItem,
        ("id", "tag"),
        meta_extra={"orderset_class": TagOrder},
        namespace_extra=hooked.get("TagNode"),
    )
    _ = make_django_type(
        "BranchNode",
        Branch,
        (
            "id",
            "name",
            "shelves",
            "tags",
            "circulation_desks",
        ),
        meta_extra={"relation_shapes": {"shelves": "list", "tags": "both"}},
    )
    shelf_node = make_django_type(
        "ShelfNode",
        Shelf,
        (
            "id",
            "topic",
            "branch",
            "books",
            "circulation_desk",
        ),
        meta_extra={"relation_shapes": {"books": "both"}},
    )

    class UpdateShelf(DjangoMutation):
        class Meta:
            model = Shelf
            operation = "update"
            fields = ("topic",)
            permission_classes = []

    class DeleteShelf(DjangoMutation):
        class Meta:
            model = Shelf
            operation = "delete"
            permission_classes = []

    class UpdateShelfViaForm(DjangoModelFormMutation):
        class Meta:
            form_class = _ShelfForm
            operation = "update"
            permission_classes = []

    class UpdateShelfViaSerializer(SerializerMutation):
        class Meta:
            serializer_class = _ShelfSerializer
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_shelf = DjangoMutationField(UpdateShelf)
        delete_shelf = DjangoMutationField(DeleteShelf)
        update_shelf_via_form = DjangoMutationField(UpdateShelfViaForm)
        update_shelf_via_serializer = DjangoMutationField(UpdateShelfViaSerializer)

    def shelves(_root: object, _info: object) -> QuerySet[Shelf]:
        return Shelf.objects.using(alias).order_by("pk")

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"shelves": list[shelf_node]},
                "shelves": DjangoListField(shelf_node, resolver=shelves),
            },
        ),
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension(nested_connection_strategy=case.strategy)
    return DjangoSchema(
        query=query,
        mutation=Mutation,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


def post(document: str, mode: str) -> JSONObject:
    """Post ``document`` through the sync or the async view (``mode``) and return its answer."""
    if mode == "sync":
        return response_json(
            TestClient(path=f"/{_SYNC}").query(document, assert_no_errors=False).response,
        )
    answer = AsyncTestClient(path=f"/{_ASYNC}").query(document, assert_no_errors=False)
    return response_json(asyncio.run(answer).response)


def write(flavor: str, selection: str) -> str:
    """Return the ``flavor`` write of shelf 1 as a document selecting ``selection`` of its payload."""
    write = WRITES[flavor].replace("{id}", to_base64("library.shelf", 1))
    return f"mutation {{ write: {write} {{ node {{ {selection} }} }} }}"


@dataclass
class RecordsRelatedReads:
    """A ``DATABASE_ROUTERS`` entry with no opinion: it keeps the model of each related ask."""

    placed: list[type[Model]] = field(default_factory=list[type[Model]])

    def db_for_read(self, model: type[Model], **hints: object) -> None:
        if isinstance(hints.get("instance"), Model):
            self.placed.append(model)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("case", PLANNED)
def test_the_router_places_no_planned_read_of_a_payload(case: Case, mode: str) -> None:
    """A planned relation below the written row, at any depth, is not the router's to place."""
    seed_shelves("held", 2)
    router = RecordsRelatedReads()

    with MOUNT.serving(payload_schema(case), DATABASE_ROUTERS=[router]):
        answer = post(write("model", case.selection), mode)

    assert "errors" not in answer, answer
    assert topics(json_object(answer, "data", "write", "node")) == {"held"}
    assert tuple(router.placed) == case.handed_over


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_a_planned_page_of_a_payload_runs_the_lateral_statement() -> None:
    """Naming the write's database on a planned page leaves it the statement it was planned as."""
    seed_shelves("held", 2)
    selection = f"branch {{ shelves {{ {_PAGE} }} }}"
    router = RecordsRelatedReads()

    with (
        MOUNT.serving(
            payload_schema(Case(selection, strategy="lateral")),
            DATABASE_ROUTERS=[router],
        ),
        CaptureQueriesContext(connection) as captured,
    ):
        answer = post(write("model", selection), "sync")

    assert topics(json_object(answer, "data", "write", "node")) == {"held"}
    assert sum("CROSS JOIN LATERAL" in sql for sql in captured_sql(captured)) == 1
    assert router.placed == [Shelf]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("flavor", WRITES)
def test_the_router_places_no_planned_read_of_any_write(flavor: str, mode: str) -> None:
    """The three write flavors and a delete, whose payload is read before the row goes.

    The one ask hands the list of books over (``Case.handed_over``).
    """
    seed_shelves("held", 2)
    router = RecordsRelatedReads()

    with MOUNT.serving(payload_schema(Case(_DEEP)), DATABASE_ROUTERS=[router]):
        answer = post(write(flavor, _DEEP), mode)

    assert "errors" not in answer, answer
    assert topics(json_object(answer, "data", "write", "node")) == {"held"}
    assert router.placed == [Book]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("optimizer", [True, False], ids=["ordered-connection", "no-optimizer"])
def test_the_router_places_a_payload_read_nothing_planned(*, optimizer: bool) -> None:
    """An ordered connection, and any relation without the optimizer, is read as Django reads it."""
    seed_shelves("held", 2)
    router = RecordsRelatedReads()
    selection = "booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }"

    with MOUNT.serving(
        payload_schema(Case(selection), optimizer=optimizer),
        DATABASE_ROUTERS=[router],
    ):
        answer = post(write("model", selection if optimizer else "books { title }"), "sync")

    assert topics(json_object(answer, "data", "write", "node")) == {"held"}
    assert set(router.placed) == {Book}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_a_desk_holding_nothing_stands_beside_one_that_holds_a_branch(mode: str) -> None:
    """A planned generic key whose columns are null names no content type to read."""
    seed_shelves("held", 2)
    empty = CirculationDesk.objects.order_by("pk")[0]
    empty.content_object = None
    empty.save()
    case = Case("circulationDesk { contentObject }", held=OptimizerHint.prefetch_related())

    with MOUNT.serving(payload_schema(case)):
        answer = post(f"{{ shelves {{ {case.selection} }} }}", mode)

    assert answer == {
        "data": {
            "shelves": [
                {"circulationDesk": {"contentObject": "None"}},
                {"circulationDesk": {"contentObject": "held branch"}},
            ],
        },
    }


@pytest.mark.django_db(transaction=True)
def test_the_router_places_every_read_of_a_query() -> None:
    """The same selection outside a write asks the router for every relation it loads."""
    seed_shelves("held", 2)
    router = RecordsRelatedReads()

    with MOUNT.serving(payload_schema(Case(_DEEP)), DATABASE_ROUTERS=[router]):
        answer = post(f"{{ shelves {{ {_DEEP} }} }}", "sync")

    assert topics(json_object(answer, "data")) == {"held"}
    assert set(router.placed) == {Book, Genre}

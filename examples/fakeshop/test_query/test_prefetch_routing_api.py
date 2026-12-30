"""Live GraphQL HTTP tests for the rows two overlapping requests route their prefetches by.

Django hands a database router the parent row a related read starts from (the ``instance``
hint) and keeps it in the ``Prefetch`` queryset it runs. The optimizer keeps such querysets
beyond a request, in its plan cache and on a type's ``Meta.optimizer_hints``, so a request
that ran another's queryset would be routed by the other's rows.

The overlap needs no thread and no timing. ``RunsAnotherRequest`` is a router: at the named
read of the held request it posts the other request whole, then lets the held one go on. The
fakeshop schema publishes no list beside its own connection and no ``Prefetch`` hint, so a
holder schema over the library models is mounted beside it. One database shows which rows a
read is routed by; ``test_prefetch_routing_sharded_api.py`` reads two and shows the rows served.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple

import pytest
import strawberry
from apps.library.models import Book, Branch, CirculationDesk, Genre, Shelf, TaggedItem
from django.db.models import Model, Prefetch, QuerySet
from django.http import HttpRequest
from graphql_client import (
    JSONObject,
    SchemaMount,
    json_object,
    response_json,
)
from strategy_schemas import build_strategy_schema, make_django_type

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
)
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from tests._idioms import is_object_dict, is_object_list

# Every test declares fresh ``DjangoType`` classes over the library models.
pytestmark = pytest.mark.usefixtures("private_registry")

_SYNC = "graphql-prefetch-routing/"
_ASYNC = "graphql-prefetch-routing-async/"
MOUNT = SchemaMount(__name__, _SYNC, async_route=_ASYNC)
urlpatterns = MOUNT.urlpatterns


@dataclass
class RunsAnotherRequest:
    """A ``DATABASE_ROUTERS`` entry that runs ``other`` whole inside the held request's reads.

    It has no opinion on any read. ``other`` runs when the held request asks for the ``at``-th
    read of ``model``: after Django has read the hints of that read, before it reads those of
    the next. ``routed_by`` holds the row Django offered for each related read the held request
    made from then on, of any model.
    """

    model: type[Model]
    at: int
    other: Callable[[], object]
    routed_by: list[object] = field(default_factory=list[object])
    asked: int = 0
    other_runs: bool = False

    def db_for_read(self, model: type[Model], **hints: object) -> None:
        if self.other_runs:
            return
        if self.asked == self.at:
            self.routed_by += [hints["instance"]] if "instance" in hints else []
        elif model is self.model:
            self.asked += 1
            if self.asked == self.at:
                self.other_runs = True
                contextvars.Context().run(self.other)
                self.other_runs = False


class Case(NamedTuple):
    """One document, and the read of the held request the other request runs inside."""

    selection: str
    model: type[Model]
    at: int
    shelves: int = 2
    variant: str | None = None
    strategy: str = "windowed"


#: Django asks a router twice for each many-to-many prefetch and fetches by the second answer.
#: A connection beside its list, ordered, reads per parent from the queryset the list's prefetch
#: was built from, so the other request runs after that prefetch: in the desks' genres, planned
#: behind it.
CASES = [
    pytest.param(Case("books { title genres { name } }", Genre, 1), id="nested-list"),
    pytest.param(
        Case("booksConnection(first: 2) { edges { node { title genres { name } } } }", Genre, 1),
        id="window",
    ),
    pytest.param(
        Case(
            "booksConnection(first: 2) { edges { node { title genres { name } } } }",
            Genre,
            1,
            strategy="lateral",
        ),
        id="lateral-window",
    ),
    pytest.param(
        Case(
            "booksConnection(first: 2) { edges { node { title genres { name } } } }",
            Genre,
            1,
            shelves=1,
        ),
        id="single-parent-window",
    ),
    pytest.param(
        Case(
            "books { title } circulationDesk { genres { name } } "
            "booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }",
            Genre,
            2,
        ),
        id="connection-beside-list",
    ),
    pytest.param(
        Case("books { title genres { name } }", Genre, 1, variant="hint"),
        id="hint",
    ),
    pytest.param(
        Case("circulationDesk { genres { name } }", Genre, 1, variant="consumer-prefetch"),
        id="below-a-consumer-prefetch",
    ),
    pytest.param(
        Case(
            "books { title } circulationDesk { shelf { books { title genres { name } } } }",
            Genre,
            3,
            variant="hooked-hint",
        ),
        id="hint-read-as-another-type",
    ),
    pytest.param(
        Case(
            "circulationDesk { shelf { books { title genres { name } } } }",
            Genre,
            1,
            variant="way-back",
        ),
        id="way-back",
    ),
    pytest.param(
        Case(
            "circulationDesk { shelf { booksConnection(first: 2) "
            "{ edges { node { title genres { name } } } } } }",
            Genre,
            1,
            variant="way-back",
        ),
        id="window-on-the-way-back",
    ),
]


def prefetch_schema(variant: str | None, strategy: str | None) -> strawberry.Schema:
    """Build ``shelves`` over hook-free types, so its plans are cached.

    Each request names its database and its topic in headers, so all of them send one document.

    ``"hint"`` prefetches ``genres`` by a ``Prefetch`` on ``Meta``. ``"hooked-hint"`` puts one
    that nests another on ``books``, whose type has a visibility hook, and leads back to the
    shelf as a second type, which reads the hint's rows without that hook. Under
    ``"consumer-prefetch"`` the resolver brings a new ``Prefetch`` of the desk with each
    request, and the optimizer puts the plan's ``genres`` inside it. Under ``"way-back"`` a
    desk leads back to the shelf as the type its root lists, so what is selected there is
    planned on the listed shelf. ``strategy=None`` leaves the optimizer out.
    """
    genres = Prefetch("genres", Genre.objects.all())
    leaf, hooked = variant == "hint", variant == "hooked-hint"
    books = Prefetch("books", Book.objects.prefetch_related(genres))
    primary = {"primary": True}

    class BookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    def hides_nothing(
        _cls: type[DjangoType],
        queryset: QuerySet[Book],
        _info: object,
    ) -> QuerySet[Book]:
        return queryset.exclude(title="hidden")

    _ = make_django_type("GenreNode", Genre, ("id", "name"), node=False)
    _ = make_django_type(
        "BookNode",
        Book,
        ("id", "title", "genres"),
        meta_extra={
            **primary,
            "orderset_class": BookOrder,
            "optimizer_hints": {"genres": OptimizerHint.prefetch(genres)} if leaf else {},
        },
        namespace_extra={"get_queryset": classmethod(hides_nothing)} if hooked else None,
    )
    open_book = make_django_type("OpenBook", Book, ("id", "title", "genres"), node=False)
    open_shelf = make_django_type(
        "OpenShelf",
        Shelf,
        ("id", "books"),
        node=False,
        namespace_extra={"__annotations__": {"books": list[open_book]}},
    )
    _ = make_django_type(
        "DeskNode",
        CirculationDesk,
        ("id", "shelf", "genres"),
        node=False,
        namespace_extra=(
            None if variant == "way-back" else {"__annotations__": {"shelf": open_shelf}}
        ),
    )
    shelf_node = make_django_type(
        "ShelfNode",
        Shelf,
        (
            "id",
            "code",
            "books",
            "circulation_desk",
        ),
        meta_extra={
            **primary,
            "relation_shapes": {"books": "list" if hooked else "both"},
            "optimizer_hints": {"books": OptimizerHint.prefetch(books)} if hooked else {},
        },
    )

    def resolve_shelves(_root: object, info: object) -> QuerySet[Shelf]:
        request = require_instance(read_attr(read_attr(info, "context"), "request"), HttpRequest)
        alias, topic = request.headers["X-Alias"], request.headers["X-Topic"]
        shelves = Shelf.objects.using(alias).filter(topic=topic).order_by("code")
        if variant != "consumer-prefetch":
            return shelves
        desks = Prefetch("circulation_desk", CirculationDesk.objects.all())
        return shelves.prefetch_related(desks)

    shelves = DjangoListField(shelf_node, resolver=resolve_shelves)
    annotations = {"shelves": list[shelf_node]}
    query = strawberry.type(
        type("Query", (), {"__annotations__": annotations, "shelves": shelves}),
    )
    finalize_django_types()
    return build_strategy_schema(query, strategy, schema_class=DjangoSchema)


def seed_shelves(
    topic: str,
    count: int,
    alias: str = "default",
    first_pk: int = 1,
) -> None:
    """Create ``count`` shelves on ``alias``, each with a desk and two books of one genre.

    A desk holds its branch by the generic key, and so does the branch's one tag.

    Every row is named after ``topic``. ``first_pk`` numbers the branch, the shelves and the
    books, so the rows of two aliases can be told apart by nothing else.
    """
    genre = Genre.objects.using(alias).create(name=f"{topic} genre")
    branch = Branch.objects.using(alias).create(
        pk=first_pk,
        name=f"{topic} branch",
        city="Boston",
    )
    _ = TaggedItem.objects.using(alias).create(tag=topic, content_object=branch)
    for number in range(first_pk, first_pk + count):
        shelf = Shelf.objects.using(alias).create(
            pk=number,
            code=f"{topic} {number}",
            topic=topic,
            branch=branch,
        )
        desk = CirculationDesk.objects.using(alias).create(
            name=f"{topic} desk {number}",
            branch=branch,
            shelf=shelf,
            content_object=branch,
        )
        desk.genres.add(genre)
        for copy in range(2):
            book = Book.objects.using(alias).create(
                pk=number * 10 + copy,
                title=f"{topic} {number}.{copy}",
                shelf=shelf,
            )
            book.genres.add(genre)


def overlap(
    case: Case,
    mode: str,
    *,
    held: tuple[str, str],
    other: tuple[str, str],
    optimizer: bool = True,
) -> tuple[JSONObject, JSONObject, list[object]]:
    """Post the ``held`` request with the ``other`` one run whole inside it.

    Each is an ``(alias, topic)`` pair. The held request goes through the sync or the async
    view (``mode``). Returns both answers and the rows the held request's reads were routed by
    once the other had run.
    """
    answers: list[JSONObject] = []
    document = f"{{ shelves {{ code {case.selection} }} }}"

    def headers(request: tuple[str, str]) -> dict[str, object]:
        alias, topic = request
        return {"X-Alias": alias, "X-Topic": topic}

    def post(request: tuple[str, str]) -> JSONObject:
        result = TestClient(path=f"/{_SYNC}").query(document, headers=headers(request))
        return json_object(response_json(result.response), "data")

    async def post_async(request: tuple[str, str]) -> JSONObject:
        client = AsyncTestClient(path=f"/{_ASYNC}")
        result = await client.query(document, headers=headers(request))
        return json_object(response_json(result.response), "data")

    router = RunsAnotherRequest(case.model, case.at, lambda: answers.append(post(other)))
    schema = prefetch_schema(case.variant, case.strategy if optimizer else None)
    with MOUNT.serving(schema, DATABASE_ROUTERS=[router]):
        answers.append(asyncio.run(post_async(held)) if mode == "async" else post(held))
    others_answer, held_answer = answers
    return held_answer, others_answer, router.routed_by


def topics(value: object) -> set[str]:
    """Return the first word of every string ``value`` holds: the topic its row is named after."""
    if is_object_dict(value):
        return topics([*value.values()])
    if is_object_list(value):
        return set[str]().union(*map(topics, value))
    return {str(value).split()[0]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("case", CASES)
def test_a_request_routes_its_prefetches_by_its_own_rows(case: Case, mode: str) -> None:
    """Each related read is offered to the router with a row of the request that makes it.

    The other request runs the same cached plan, or the same hint, between two reads of the
    held one, and leaves the held one's hints alone.
    """
    seed_shelves("held", case.shelves)
    seed_shelves("other", case.shelves, first_pk=11)

    held, other, routed_by = overlap(
        case,
        mode,
        held=("default", "held"),
        other=("default", "other"),
    )

    assert topics(routed_by) == {"held"}
    assert topics(held) == {"held"}
    assert topics(other) == {"other"}


@pytest.mark.django_db(transaction=True)
def test_a_connection_beside_its_list_is_not_refused_for_another_request() -> None:
    """Another request, on one database, never makes a connection's order set look like it rerouted.

    The package compares the hints before and after the order set runs. The other request runs in
    between: as the order set's source is read, the fifth read of the books (one fetches the list,
    two attach it to the shelves, one starts the first shelf's page). Sync only: the async view
    makes that read on the event loop, which the other request would block.
    """
    selection = (
        "books { title } booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }"
    )
    seed_shelves("held", 2)
    seed_shelves("other", 2, first_pk=11)

    held, other, routed_by = overlap(
        Case(selection, Book, 5),
        "sync",
        held=("default", "held"),
        other=("default", "other"),
    )

    assert topics(routed_by) == {"held"}
    assert topics(held) == {"held"}
    assert topics(other) == {"other"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("strategy", ["windowed", None], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_a_filtered_page_keeps_its_parent_while_another_runs_the_same_prefetch(
    mode: str,
    strategy: str | None,
) -> None:
    """Every clone of a ``Prefetch`` queryset shares the hints Django writes each parent into.

    The page of books runs the resolver's nested ``Prefetch`` again while the pages of genres
    apply their filters, which refuse a set that changes the routing of the rows it is handed.
    """

    class GenreFilter(FilterSet):
        class Meta:
            model = Genre
            fields = {"name": ["icontains"]}

    class BookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    _ = make_django_type(
        "GenreNode",
        Genre,
        ("id", "name"),
        meta_extra={"filterset_class": GenreFilter},
    )
    _ = make_django_type(
        "BookNode",
        Book,
        ("id", "title", "genres"),
        meta_extra={"orderset_class": BookOrder},
    )
    shelf_node = make_django_type(
        "ShelfNode",
        Shelf,
        ("id", "code", "books"),
        meta_extra={"relation_shapes": {"books": "both"}},
    )

    def resolve_shelves(_root: object, _info: object) -> QuerySet[Shelf]:
        genres = Prefetch("genres", Genre.objects.filter(name__endswith="genre"))
        books = Prefetch("books", Book.objects.order_by("title").prefetch_related(genres))
        return Shelf.objects.order_by("code").prefetch_related(books)

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"shelves": list[shelf_node]},
                "shelves": DjangoListField(shelf_node, resolver=resolve_shelves),
            },
        ),
    )
    finalize_django_types()
    schema = build_strategy_schema(query, strategy, schema_class=DjangoSchema)
    seed_shelves("held", 6)
    genre_page = (
        'genresConnection(filter: {name: {iContains: "held"}}, first: 1) '
        "{ edges { node { name } } }"
    )
    document = (
        f"{{ shelves {{ books {{ {genre_page} }} "
        "booksConnection(orderBy: [{title: DESC}], last: 2) { edges { node { title } } } } }"
    )

    with MOUNT.serving(schema):
        if mode == "sync":
            result = TestClient(path=f"/{_SYNC}").query(document, assert_no_errors=False)
        else:
            client = AsyncTestClient(path=f"/{_ASYNC}")
            result = asyncio.run(client.query(document, assert_no_errors=False))
    genre = {"genresConnection": {"edges": [{"node": {"name": "held genre"}}]}}

    assert response_json(result.response) == {
        "data": {
            "shelves": [
                {
                    "books": [genre, genre],
                    "booksConnection": {
                        "edges": [{"node": {"title": f"held {number}.{copy}"}} for copy in (1, 0)],
                    },
                }
                for number in range(1, 7)
            ],
        },
    }

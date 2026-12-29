"""Live GraphQL HTTP tests for a ``get_queryset`` hook that keeps rows by a window or ``DISTINCT ON``.

A hook may keep rows by a filter on a window function
(``rows.annotate(rank=Window(RowNumber(), partition_by=..., order_by=...)).filter(rank=1)``,
the same under ``alias()``, or a ``Window`` compared inline). Django evaluates that
filter over the rows the query's other filters keep, so every filter a surface adds
(a Relay id, a filter argument, a cursor seek, a relation's batch, a walked relation)
would recompute the window and serve other rows. The visibility boundary refuses
such a result on every read and write surface with a ``ConfigurationError`` naming
the window and the remedy, one row per surface, sync with the optimizer installed
(the shipped ``/graphql/``) and without it (the library schema mounted at
``/graphql-test/`` with no extension), and async. The same seal refuses a windowed
``FilterSet.apply_sync`` result, a windowed source a consumer ``resolver=`` hands the
visibility boundary, a windowed cascade root or target, a windowed ``Prefetch`` child and a
windowed default manager's rows below a relation, a plain list or a connection, and a
``Meta.select_for_update = False`` update locates and decodes relation ids through it too. A
sliced windowed hook is refused as ``sliced`` where the seal refuses slices. A window the
hook selects but never compares, and a windowed ``union()`` branch, are served.
The remedy it names, ranking in a subquery
(``queryset.filter(pk__in=<ranked rows>.values("pk"))``), is served on each surface as the
ranked rows narrowed by the request, with and without the optimizer.

A hook may also keep one row per value with ``rows.order_by("shelf_id", "-pk")`` and
``.distinct("shelf_id")``. The database picks those rows after every ``WHERE``, so a filter a
surface adds would pick rows the hook hides. The boundary refuses that result on the same
surfaces, before any SQL reads the hooked rows, and names the same subquery remedy. It
compares the result with the source: a ``DISTINCT ON`` a consumer ``resolver=`` queryset
already carries passes through the hook and is served, and so are a plain ``distinct()`` and
a ``union()`` with a ``DISTINCT ON`` branch. SQLite has no ``DISTINCT ON``, so the rows that
execute one run on PostgreSQL alone.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

import pytest
import strawberry
from apps.library import models
from apps.library import schema as library_schema
from apps.library.filters_genre import GenreFilter
from asgiref.sync import sync_to_async
from config import schema as project_schema
from django.db import connection
from django.db.models import F, Manager, Model, Prefetch, QuerySet, Window
from django.db.models.functions import RowNumber, Substr
from django.db.models.lookups import Exact
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    is_json_list,
    is_json_object,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    order_free,
    post_graphql,
    read_attr,
    response_json,
)
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    apply_cascade_permissions,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import class_namespace, instance_state
from tests._idioms import PingQuery

#: Opens the error policy's pass-through gate so a refusal's message reaches the wire.
_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}
_M = TypeVar("_M", bound=Model)
_MOUNT = SchemaMount(__name__, "graphql-test/", async_route="graphql-test-async/")
urlpatterns = _MOUNT.urlpatterns


def _post(query: str, *, optimizer: bool, variables: JSONObject | None = None) -> JSONObject:
    """Post to the shipped ``/graphql/`` (optimizer) or the library schema with no extension."""
    if optimizer:
        with override_settings(**_ERROR_POLICY_PASS_THROUGH):
            response = post_graphql(query, variables=variables)
    else:
        schema = DjangoSchema(
            query=library_schema.Query,
            mutation=library_schema.Mutation,
            config=strawberry_config(),
            extensions=[],
        )
        with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
            response = post_graphql(query, variables=variables, url="/graphql-test/")
    assert response.status_code == 200
    return response_json(response)


def _post_editions(
    resolver: Callable[[], QuerySet[models.Edition]],
    query: str,
    *,
    optimizer: bool,
) -> JSONObject:
    """Post to a schema whose ``editions`` list field reads ``resolver``'s queryset."""

    def _resolve(_root: object, _info: strawberry.Info) -> QuerySet[models.Edition]:
        return resolver()

    @strawberry.type
    class Query:
        editions: list[library_schema.EditionType] = DjangoListField(
            library_schema.EditionType,
            resolver=_resolve,
        )

    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )
    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql(query, url="/graphql-test/")
    assert response.status_code == 200
    return response_json(response)


async def _post_async(
    query: str,
    variables: JSONObject | None,
    *,
    schema: DjangoSchema | None = None,
) -> JSONObject:
    """Post to ``schema``, or the shipped one, over the async view."""
    with _MOUNT.serving(schema or project_schema.schema, **_ERROR_POLICY_PASS_THROUGH):
        res = await AsyncTestClient().query(
            query,
            variables,
            assert_no_errors=False,
            url="/graphql-test-async/",
        )
    assert res.response.status_code == 200
    return response_json(res.response)


def _first_per_initial(rows: QuerySet[_M], column: str) -> QuerySet[_M]:
    """The first row of each initial letter of ``column``, its rank selected."""
    return rows.annotate(
        window_rank=Window(
            RowNumber(),
            partition_by=[Substr(column, 1, 1)],
            order_by=[F(column).asc()],
        ),
    ).filter(window_rank=1)


def _first_three(rows: QuerySet[_M], column: str) -> QuerySet[_M]:
    """The first three rows by ``column``, the rank aliased."""
    return rows.alias(window_rank=Window(RowNumber(), order_by=[F(column).asc()])).filter(
        window_rank__lte=3,
    )


def _first_overall(rows: QuerySet[_M], column: str) -> QuerySet[_M]:
    """The first row by ``column``, the window compared inline."""
    return rows.filter(Exact(Window(RowNumber(), order_by=[F(column).asc()]), 1))


def _ranked_but_compared_inline(rows: QuerySet[_M], column: str) -> QuerySet[_M]:
    """A selected window that is never compared, beside an inline ``Window`` that is."""
    window = Window(RowNumber(), order_by=[F(column).asc()])
    return rows.annotate(window_rank=window).filter(Exact(window, 1))


def _newest_per_value(rows: QuerySet[_M], column: str) -> QuerySet[_M]:
    """The newest row of each value of ``column``, picked by ``DISTINCT ON``."""
    return rows.order_by(column, "-pk").distinct(column)


@dataclass(frozen=True)
class _Shape:
    """A windowed hook body and the detail the refusal names for it."""

    body: Callable[[QuerySet[Model], str], QuerySet[Model]]
    detail: str


#: The detail a refusal gives for a query whose one window annotation is ``window_rank``.
_WINDOW_RANK = "its window annotations: 'window_rank'"

_SHAPES = {
    "annotated": _Shape(_first_per_initial, _WINDOW_RANK),
    "aliased": _Shape(_first_three, _WINDOW_RANK),
    "inline": _Shape(_first_overall, "an inline Window expression"),
    "selected-and-inline": _Shape(_ranked_but_compared_inline, _WINDOW_RANK),
}
_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])

_WORDS = (
    "Aurora",
    "Binti",
    "Zed",
    "Ancillary",
    "Circe",
    "Babel",
    "Quill",
)
_GENRE_NAMES = (
    "Arcana",
    "Biopunk",
    "Cozy",
    "Anime",
    "Mythic",
    "Baroque",
    "Quixotic",
)


def _refusal(subject: str, model: str, detail: str) -> str:
    """The ``windowed`` refusal text, after the surface's own ``subject``."""
    return (
        f"{subject} filters by a window function's value ({detail}), which Django evaluates "
        "over the rows the query's other filters keep, so each filter the surface adds (a "
        "Relay id, a filter argument, a cursor, a relation) would recompute the window and "
        f"serve other rows. Rank {model}.objects in a subquery instead: return "
        f'queryset.filter(pk__in=<{model}.objects ranked>.values("pk")), whose ranks no row a '
        "surface hands the hook can change."
    )


def _distinct_on_refusal(subject: str, model: str, column: str) -> str:
    """The ``distinct_on`` refusal text, after the surface's own ``subject``."""
    return (
        f"{subject} keeps one row per value of distinct('{column}'), a DISTINCT ON the database "
        "applies after the query's other filters, so each filter the surface adds (a Relay id, "
        "a filter argument, a cursor, a relation) would change which rows it keeps and serve "
        f"rows the hook hides. Pick the rows from {model}.objects in a subquery instead: return "
        f"queryset.filter(pk__in={model}.objects.order_by(...).distinct('{column}')"
        '.values("pk")). An annotation named in distinct(...) does not survive .values("pk"); '
        "keep the first row of a Window ranking in that subquery instead."
    )


class _Body(Protocol):
    """A hook body over the rows and column it is given."""

    def __call__(self, rows: QuerySet[_M], column: str, /) -> QuerySet[_M]: ...


@dataclass(frozen=True)
class _Refused:
    """A hook body no surface can narrow, and its refusal for a subject, model and column."""

    body: _Body
    refusal: Callable[[str, str, str], str]


_REFUSED = {
    "windowed": _Refused(
        _first_per_initial,
        lambda subject, model, _column: _refusal(subject, model, _WINDOW_RANK),
    ),
    "distinct-on": _Refused(_newest_per_value, _distinct_on_refusal),
}
_EACH_REFUSED = pytest.mark.parametrize("kind", list(_REFUSED))


def _messages(payload: JSONObject) -> set[str]:
    return {json_str(error, "message") for error in json_list(payload, "errors")}


def _install(
    monkeypatch: pytest.MonkeyPatch,
    type_name: str,
    body: Callable[[QuerySet[Model], strawberry.Info[object, object]], QuerySet[Model]],
    *,
    coroutine: bool = False,
) -> None:
    """Make ``type_name``'s ``get_queryset`` return ``body(queryset, info)``, or await to it."""

    def _hook(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: strawberry.Info[object, object],
        **kwargs: object,
    ) -> QuerySet[Model]:
        del cls, kwargs
        return body(queryset, info)

    async def _async_hook(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: strawberry.Info[object, object],
    ) -> QuerySet[Model]:
        return _hook(cls, queryset, info)

    monkeypatch.setattr(
        read_attr(library_schema, type_name),
        "get_queryset",
        classmethod(_async_hook if coroutine else _hook),
    )


def _install_shape(
    monkeypatch: pytest.MonkeyPatch,
    type_name: str,
    shape: str,
    column: str,
    *,
    remedied: bool = False,
) -> None:
    """Install ``shape`` over ``column`` on ``type_name``, or the remedy spelling of it."""
    window = _SHAPES[shape].body
    if remedied:
        _install(
            monkeypatch,
            type_name,
            lambda qs, _info: qs.filter(
                pk__in=window(qs.model._default_manager.all(), column).values("pk"),
            ),
        )
    else:
        _install(monkeypatch, type_name, lambda qs, _info: window(qs, column))


def _seed_genres() -> None:
    for name in _GENRE_NAMES:
        models.Genre.objects.create(name=name)


def _seed_books() -> None:
    """Books titled from ``_WORDS`` on shelves ``A-1`` / ``B-2`` / ``C-3``, in genres Spec and Myth."""
    branch = models.Branch.objects.create(name="Central", city="Boston")
    shelves = {
        code: models.Shelf.objects.create(code=code, topic="Fiction", branch=branch)
        for code in ("A-1", "B-2", "C-3")
    }
    shelf_for: dict[str, str] = {}
    for code, words in (("A-1", ("Aurora", "Binti", "Zed")), ("B-2", ("Ancillary", "Circe"))):
        shelf_for.update(dict.fromkeys(words, code))
    shelf_for.update(dict.fromkeys(("Babel", "Quill"), "C-3"))
    books = {w: models.Book.objects.create(title=w, shelf=shelves[shelf_for[w]]) for w in _WORDS}
    spec = models.Genre.objects.create(name="Spec")
    myth = models.Genre.objects.create(name="Myth")
    spec.books.add(
        *(
            books[w]
            for w in (
                "Aurora",
                "Binti",
                "Zed",
                "Ancillary",
                "Babel",
            )
        ),
    )
    myth.books.add(*(books[w] for w in ("Aurora", "Circe", "Quill")))


def _seed_issues() -> None:
    periodical = models.Periodical.objects.create(name="Monthly")
    for number, word in enumerate(_WORDS, start=1):
        models.Issue.objects.create(periodical=periodical, number=number, title=word)


def _seed_venues() -> None:
    for word in _WORDS:
        venue = models.Venue.objects.create(name=word)
        venue.lead_ticket = models.RepairTicket.objects.create(code=word, venue=venue)
        venue.save(update_fields=["lead_ticket"])


def _seed_branches() -> None:
    for word in _WORDS:
        branch = models.Branch.objects.create(name=word, city="Boston")
        shelf = models.Shelf.objects.create(code=word, topic="Fiction", branch=branch)
        shelf.alt_branches.add(branch)


def _seed_shelved_books() -> None:
    branch = models.Branch.objects.create(name="Central", city="Boston")
    for word in _WORDS:
        shelf = models.Shelf.objects.create(code=word, topic="Fiction", branch=branch)
        models.Book.objects.create(title=f"{word}-book", shelf=shelf)


def _seed_desks() -> None:
    branch = models.Branch.objects.create(name="Central", city="Boston")
    for word in _WORDS:
        shelf = models.Shelf.objects.create(code=word, topic="Fiction", branch=branch)
        models.CirculationDesk.objects.create(name=word, branch=branch, shelf=shelf)


def _seed_editions() -> None:
    for house, words in (("House", _WORDS[:4]), ("Annex", _WORDS[4:])):
        publisher = models.Publisher.objects.create(name=house, house_code=house)
        for word in words:
            models.Edition.objects.create(isbn_13=word, imprint=word, publisher=publisher)


def _written_state() -> list[object]:
    """What the surfaces' mutations could write."""
    return [
        sorted(models.Book.objects.values_list("title", flat=True)),
        sorted(models.Book.genres.through.objects.values_list("book_id", "genre_id")),
        sorted(models.Edition.objects.values_list("pk", flat=True)),
    ]


def _book_id(word: str) -> str:
    return global_id_for(library_schema.BookType, models.Book.objects.get(title=word).pk)


def _genre_id(name: str) -> str:
    return global_id_for(library_schema.GenreType, models.Genre.objects.get(name=name).pk)


@dataclass(frozen=True)
class _Surface:
    """One surface reading ``type_name``'s hook over ``column``: its seed and request.

    ``loads_by_key``: with no optimizer Django's descriptor loads the related row by its key
    before the hook is asked about it.
    """

    type_name: str
    model: str
    column: str
    seed: Callable[[], None]
    query: str
    variables: Callable[[], JSONObject] | None = None
    loads_by_key: bool = False


_SURFACES = {
    "root-list": _Surface(
        "GenreType",
        "Genre",
        "name",
        _seed_genres,
        "{ allLibraryGenresViaListField(limit: 2, orderBy: [{ name: DESC }]) { name } }",
    ),
    "connection-pages": _Surface(
        "GenreType",
        "Genre",
        "name",
        _seed_genres,
        "{ allLibraryGenresConnection(first: 2) { totalCount edges { node { name } } } }",
    ),
    "connection-filter": _Surface(
        "GenreType",
        "Genre",
        "name",
        _seed_genres,
        '{ allLibraryGenresConnection(filter: { name: { iContains: "r" } }) { totalCount } }',
    ),
    "keyset-connection": _Surface(
        "IssueType",
        "Issue",
        "title",
        _seed_issues,
        "{ allLibraryIssuesConnection(first: 2) { edges { node { title } } } }",
    ),
    "reverse-fk-child": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "{ allLibraryShelves { code books { title } } }",
    ),
    "many-to-many-child": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "{ allLibraryGenres { name books { title } } }",
    ),
    "nested-connection": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "{ allLibraryGenres { name booksConnection(first: 2) { edges { node { title } } } } }",
    ),
    "downgraded-to-one": _Surface(
        "RepairTicketType",
        "RepairTicket",
        "code",
        _seed_venues,
        "{ allLibraryVenues { name leadTicket { code } } }",
        loads_by_key=True,
    ),
    "node": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "query ($id: ID!) { node(id: $id) { ... on BookType { title } } }",
        lambda: {"id": _book_id("Aurora")},
    ),
    "nodes": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "query ($id: ID!) { nodes(ids: [$id]) { ... on BookType { title } } }",
        lambda: {"id": _book_id("Aurora")},
    ),
    "forward-fk": _Surface(
        "ShelfType",
        "Shelf",
        "code",
        _seed_shelved_books,
        "{ allLibraryBooks { shelf { code } } }",
        loads_by_key=True,
    ),
    "related-filter": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        '{ allLibraryShelves(filter: { books: { some: { title: { exact: "Zed" } } } }) { code } }',
    ),
    "walked-leaf": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        '{ allLibraryGenres(filter: { booksTitle: { exact: "Aurora" } }) { name } }',
    ),
    "relation-key": _Surface(
        "BranchType",
        "Branch",
        "name",
        _seed_branches,
        """query ($key: Int!) {
          allLibraryShelves(filter: { altBranches: { exact: [$key] } }) { code }
        }""",
        lambda: {"key": models.Branch.objects.get(name="Zed").pk},
    ),
    "related-order": _Surface(
        "ShelfType",
        "Shelf",
        "code",
        _seed_shelved_books,
        "{ allLibraryBooks(orderBy: [{ shelf: { code: DESC } }]) { title } }",
    ),
    "mutation-locate": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        """mutation ($id: ID!) {
          updateBookViaCustomInput(id: $id, data: { title: "Renamed" }) { node { title } }
        }""",
        lambda: {"id": _book_id("Zed")},
    ),
    "mutation-delete": _Surface(
        "EditionType",
        "Edition",
        "imprint",
        _seed_editions,
        'mutation { deleteEdition(id: "Zed") { result { imprint } } }',
    ),
    "mutation-relation": _Surface(
        "GenreType",
        "Genre",
        "name",
        _seed_books,
        """mutation ($shelf: Int!, $genres: [ID!]) {
          createBookViaCustomInput(
            data: { title: "New", subtitle: "", shelfId: $shelf, genres: $genres }
          ) { node { title } }
        }""",
        lambda: {"shelf": models.Shelf.objects.get(code="A-1").pk, "genres": [_genre_id("Myth")]},
    ),
}


@_OPTIMIZER
@pytest.mark.parametrize("surface", list(_SURFACES))
@_EACH_REFUSED
@pytest.mark.django_db
def test_a_hook_no_surface_can_narrow_is_refused_on_every_surface(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    surface: str,
    *,
    optimizer: bool,
) -> None:
    """Each surface refuses the hook by name, runs none of its rows' SQL and writes nothing."""
    refused = _REFUSED[kind]
    chosen = _SURFACES[surface]
    chosen.seed()
    before = _written_state()
    variables = chosen.variables() if chosen.variables is not None else None
    _install(monkeypatch, "VenueType", lambda queryset, _info: queryset)
    _install(monkeypatch, chosen.type_name, lambda qs, _info: refused.body(qs, chosen.column))

    with CaptureQueriesContext(connection) as captured:
        payload = _post(chosen.query, optimizer=optimizer, variables=variables)

    assert _messages(payload) == {
        refused.refusal(
            f"{chosen.type_name}.get_queryset returned a queryset that",
            chosen.model,
            chosen.column,
        ),
    }
    hooked = f'FROM "library_{chosen.model.lower()}"'
    reads = [entry["sql"] for entry in captured if hooked in entry["sql"]]
    assert bool(reads) is (chosen.loads_by_key and not optimizer), reads
    assert _written_state() == before


@pytest.mark.django_db
def test_a_distinct_on_refusal_is_masked_for_the_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under the default error policy the client reads the masked error, not the configuration."""
    _seed_books()
    _install(monkeypatch, "BookType", lambda qs, _info: _newest_per_value(qs, "shelf_id"))

    response = post_graphql(
        "query ($id: ID!) { node(id: $id) { ... on BookType { title } } }",
        variables={"id": _book_id("Aurora")},
    )

    payload = response_json(response)
    assert _messages(payload) == {"An unexpected error occurred."}
    assert json_at(payload, "data", "node") is None
    assert json_str(payload, "errors", 0, "extensions", "correlationId")


@_OPTIMIZER
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.django_db
def test_each_window_spelling_is_refused_naming_its_window(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    *,
    optimizer: bool,
) -> None:
    """An annotated, an aliased and an inline ``Window`` comparison are refused alike.

    The refusal names the window annotations the query carries, compared or not
    (a selected one beside an inline comparison included), and an inline
    ``Window`` compared inside ``filter()`` with no annotation as such.
    """
    _seed_genres()
    _install_shape(monkeypatch, "GenreType", shape, "name")

    payload = _post("{ allLibraryGenresViaListField { name } }", optimizer=optimizer)

    assert _messages(payload) == {
        _refusal(
            "GenreType.get_queryset returned a queryset that",
            "Genre",
            _SHAPES[shape].detail,
        ),
    }


#: The ``sliced`` refusal a sliced windowed hook gets where the seal checks slices first.
_SLICED_REFUSAL = (
    "GenreType.get_queryset returned a sliced queryset (rows 0:2); the surface composes "
    "further filters and ordering onto the hook result, and Django forbids refiltering or "
    "reordering a sliced query, so the next transform would raise a raw TypeError outside "
    "the visibility contract. Return the unsliced queryset and let the surface paginate."
)


@pytest.mark.parametrize(
    (
        "type_name",
        "column",
        "query",
        "expected",
    ),
    [
        pytest.param(
            "GenreType",
            "name",
            "{ allLibraryGenresViaListField { name } }",
            _SLICED_REFUSAL,
            id="root-list-sliced",
        ),
        pytest.param(
            "BookType",
            "title",
            "{ allLibraryGenres { booksConnection(first: 2) { edges { node { title } } } } }",
            _refusal("BookType.get_queryset returned a queryset that", "Book", _WINDOW_RANK),
            id="nested-connection-child-windowed",
        ),
    ],
)
@pytest.mark.django_db
def test_a_sliced_windowed_hook_is_sliced_where_slices_are_refused_else_windowed(
    monkeypatch: pytest.MonkeyPatch,
    type_name: str,
    column: str,
    query: str,
    expected: str,
) -> None:
    """``sliced`` wins where the seal refuses slices; the optimizer's nested-connection child is ``windowed``.

    That child's seal admits a slice (its gate degrades a sliced child to the
    per-parent fallback), so the window check is what refuses it.
    """
    _seed_books()
    _seed_genres()
    _install(monkeypatch, type_name, lambda qs, _info: _first_per_initial(qs, column)[:2])

    payload = _post(query, optimizer=True)

    assert _messages(payload) == {expected}


@_OPTIMIZER
@pytest.mark.django_db
def test_a_selected_window_annotation_no_filter_compares_is_served(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A window annotation the hook selects but never compares keeps every row; it is served."""
    _seed_genres()
    _install(
        monkeypatch,
        "GenreType",
        lambda qs, _info: qs.annotate(
            window_rank=Window(RowNumber(), order_by=[F("name").asc()]),
        ),
    )

    payload = _post(
        """{ allLibraryGenresConnection(filter: { name: { iContains: "r" } }) {
               edges { node { name } } } }""",
        optimizer=optimizer,
    )

    assert "errors" not in payload, payload
    edges = json_list(payload, "data", "allLibraryGenresConnection", "edges")
    assert sorted(json_str(edge, "node", "name") for edge in edges) == ["Arcana", "Baroque"]


@_OPTIMIZER
@_EACH_REFUSED
@pytest.mark.django_db
def test_a_cascade_target_no_surface_can_narrow_is_refused_naming_the_edge(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    *,
    optimizer: bool,
) -> None:
    """``CirculationDeskType``'s cascade over ``shelf`` refuses the ``ShelfType`` hook."""
    refused = _REFUSED[kind]
    _seed_desks()
    _install(monkeypatch, "ShelfType", lambda qs, _info: refused.body(qs, "code"))

    payload = _post("{ allLibraryCirculationDesks { name } }", optimizer=optimizer)

    assert _messages(payload) == {
        refused.refusal(
            "ShelfType.get_queryset returned a queryset for the cascade subquery on "
            "CirculationDesk.shelf that",
            "Shelf",
            "code",
        ),
    }


@_OPTIMIZER
@pytest.mark.parametrize("cascade_first", [True, False], ids=["cascade-first", "distinct-first"])
@pytest.mark.django_db
def test_a_cascading_hook_that_adds_distinct_on_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cascade_first: bool,
    optimizer: bool,
) -> None:
    """A hook that cascades and applies ``DISTINCT ON``, in either order, is refused by its result."""
    _seed_desks()

    def _body(queryset: QuerySet[Model], info: strawberry.Info[object, object]) -> QuerySet[Model]:
        rows = queryset if cascade_first else _newest_per_value(queryset, "branch_id")
        narrowed = apply_cascade_permissions(
            library_schema.CirculationDeskType,
            rows,
            info,
            fields=["branch", "shelf"],
        )
        return _newest_per_value(narrowed, "branch_id") if cascade_first else narrowed

    _install(monkeypatch, "CirculationDeskType", _body)

    payload = _post("{ allLibraryCirculationDesks { name } }", optimizer=optimizer)

    assert _messages(payload) == {
        _distinct_on_refusal(
            "CirculationDeskType.get_queryset returned a queryset that",
            "CirculationDesk",
            "branch_id",
        ),
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_cascade_root_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """``apply_cascade_permissions`` handed a windowed root refuses it before narrowing it."""
    _seed_desks()

    def _body(queryset: QuerySet[Model], info: strawberry.Info[object, object]) -> QuerySet[Model]:
        return apply_cascade_permissions(
            library_schema.CirculationDeskType,
            _first_per_initial(queryset, "name"),
            info,
            fields=["branch", "shelf"],
        )

    _install(monkeypatch, "CirculationDeskType", _body)

    payload = _post("{ allLibraryCirculationDesks { name } }", optimizer=optimizer)

    assert _messages(payload) == {
        _refusal(
            "apply_cascade_permissions for CirculationDeskType got a root queryset that",
            "CirculationDesk",
            _WINDOW_RANK,
        ),
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_consumer_prefetch_is_refused_naming_its_path(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A hook's ``Prefetch("books", queryset=<windowed>)`` is refused as a ``prefetch`` defect."""
    _seed_books()

    def _body(queryset: QuerySet[Model], info: strawberry.Info[object, object]) -> QuerySet[Model]:
        del info
        books = _first_per_initial(models.Book.objects.all(), "title")
        return queryset.prefetch_related(Prefetch("books", queryset=books))

    _install(monkeypatch, "GenreType", _body)

    payload = _post(
        "{ allLibraryGenresViaListField { name books { title } } }",
        optimizer=optimizer,
    )

    clause = _refusal("Genre prefetch 'books' queryset", "Book", _WINDOW_RANK)
    assert _messages(payload) == {f"GenreType.get_queryset was refused: its {clause}"}


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_union_branch_is_served_as_the_union_primary_key_set(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A union whose first branch ranks by an aliased window is narrowed as its key set.

    The union's outer query copies that branch's filter, which its compiler never
    reads; the branch is evaluated inside the union's own subquery, so a filter
    argument narrows the first three genres plus Quixotic.
    """
    _seed_genres()
    _install(
        monkeypatch,
        "GenreType",
        lambda qs, _info: _first_three(qs, "name").union(qs.filter(name="Quixotic")),
    )

    payload = _post(
        """{ allLibraryGenresConnection(filter: { name: { iContains: "r" } }) {
               edges { node { name } } } }""",
        optimizer=optimizer,
    )

    assert "errors" not in payload, payload
    edges = json_list(payload, "data", "allLibraryGenresConnection", "edges")
    assert sorted(json_str(edge, "node", "name") for edge in edges) == ["Arcana", "Baroque"]


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_filter_apply_sync_result_is_refused_naming_the_method(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A ``GenreFilter.apply_sync`` override that keeps rows by a window is refused by name."""
    _seed_genres()

    def _windowed(
        cls: type[GenreFilter],
        input_value: object,
        queryset: QuerySet[models.Genre],
        info: object,
    ) -> QuerySet[Model]:
        del cls, input_value, info
        return _first_three(queryset, "name")

    monkeypatch.setattr(GenreFilter, "apply_sync", classmethod(_windowed))

    payload = _post(
        '{ allLibraryGenresConnection(filter: { name: { iContains: "r" } }) { totalCount } }',
        optimizer=optimizer,
    )

    assert _messages(payload) == {
        _refusal("GenreFilter.apply_sync returned a queryset that", "Genre", _WINDOW_RANK),
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_resolver_source_is_refused_before_the_hook_runs(*, optimizer: bool) -> None:
    """The source a consumer resolver hands ``GenreType``'s visibility is sealed and refused."""
    _seed_editions()

    payload = _post_editions(
        lambda: _first_three(models.Edition.objects.all(), "imprint"),
        "{ editions { imprint } }",
        optimizer=optimizer,
    )

    assert _messages(payload) == {
        _refusal(
            "apply_type_visibility for EditionType got a source queryset that",
            "Edition",
            _WINDOW_RANK,
        ),
    }


#: What the refusal of a relation's own rows opens with.
_MANAGED_SUBJECT = "apply_type_visibility for ManagedBookType got a source queryset that"


def _managed_books_schema(
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[[QuerySet[models.Book]], QuerySet[models.Book]],
    *,
    optimizer: bool,
    shape: str = "list",
    shelves: Callable[[], QuerySet[models.Shelf]] = models.Shelf.objects.all,
) -> DjangoSchema:
    """A schema whose types declare no hook, over a ``Book`` default manager answering ``body``.

    ``shape`` is the form ``books`` is published in; ``shelves`` answers the root list.
    """

    class ManagedBooks(Manager[models.Book]):
        @override
        def get_queryset(self) -> QuerySet[models.Book]:
            return body(super().get_queryset())

    manager = ManagedBooks()
    manager.model = models.Book
    manager.name = "_default_manager"
    monkeypatch.setitem(vars(models.Book._meta), "default_manager", manager)
    # Django caches each relation's manager class, built over the default manager's class.
    for owner in (models.Shelf, models.Genre):
        cached = instance_state(class_namespace(owner)["books"])
        monkeypatch.setitem(cached, "related_manager_cls", None)
        del cached["related_manager_cls"]

    class ManagedBookType(DjangoType):
        class Meta:
            model = models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    class ManagedShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code", "books")
            interfaces = (relay.Node,)
            relation_shapes = {"books": shape}

    class ManagedGenreType(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name", "books")
            interfaces = (relay.Node,)
            relation_shapes = {"books": shape}

    def _resolve(_root: object, _info: strawberry.Info) -> QuerySet[models.Shelf]:
        return shelves()

    @strawberry.type
    class Query:
        shelves: list[ManagedShelfType] = DjangoListField(ManagedShelfType, resolver=_resolve)
        genres: list[ManagedGenreType] = DjangoListField(ManagedGenreType)

    assert registry.get(models.Book) is ManagedBookType
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _seed_owners(owners: int) -> None:
    """Three books on each of ``owners`` shelves, each shelf's books in a genre of its own."""
    branch = models.Branch.objects.create(name="Central", city="Boston")
    for owner in range(owners):
        shelf = models.Shelf.objects.create(code=f"S-{owner}", topic="Fiction", branch=branch)
        genre = models.Genre.objects.create(name=f"G-{owner}")
        for word in _WORDS[:3]:
            genre.books.add(models.Book.objects.create(title=f"{word}-{owner}", shelf=shelf))


_MANAGED_RELATIONS = pytest.mark.parametrize(
    ("relation", "owners"),
    [
        pytest.param("shelves", 1, id="fk-one-parent"),
        pytest.param("shelves", 2, id="fk-two-parents"),
        pytest.param("genres", 1, id="m2m-one-parent"),
        pytest.param("genres", 2, id="m2m-two-parents"),
    ],
)

#: What selects ``books`` in each form a relation is published in.
_BOOKS = {
    "list": "books { title }",
    "connection": "booksConnection(first: 2) { edges { node { title } } }",
}
_EACH_SHAPE = pytest.mark.parametrize("shape", list(_BOOKS))


@_OPTIMIZER
@_EACH_SHAPE
@_MANAGED_RELATIONS
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_a_windowed_default_manager_is_refused_below_a_relation(
    monkeypatch: pytest.MonkeyPatch,
    relation: str,
    owners: int,
    shape: str,
    *,
    optimizer: bool,
) -> None:
    """A manager that keeps rows by a window is refused, not ranked by parent or by batch."""
    _seed_owners(owners)
    schema = _managed_books_schema(
        monkeypatch,
        lambda rows: _first_overall(rows, "title"),
        optimizer=optimizer,
        shape=shape,
    )

    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql(f"{{ {relation} {{ {_BOOKS[shape]} }} }}", url="/graphql-test/")

    payload = response_json(response)
    assert "errors" in payload, payload
    assert _messages(payload) == {
        _refusal(_MANAGED_SUBJECT, "Book", "an inline Window expression"),
    }


@_OPTIMIZER
@_EACH_SHAPE
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
async def test_a_windowed_default_manager_is_refused_below_a_relation_over_the_async_view(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    *,
    optimizer: bool,
) -> None:
    """The async view refuses the same rows with the same text."""
    await sync_to_async(_seed_owners)(2)
    schema = _managed_books_schema(
        monkeypatch,
        lambda rows: _first_overall(rows, "title"),
        optimizer=optimizer,
        shape=shape,
    )

    payload = await _post_async(f"{{ shelves {{ {_BOOKS[shape]} }} }}", None, schema=schema)

    assert "errors" in payload, payload
    assert _messages(payload) == {
        _refusal(_MANAGED_SUBJECT, "Book", "an inline Window expression"),
    }


@_OPTIMIZER
@pytest.mark.parametrize(
    ("shape", "first", "empty"),
    [
        pytest.param("list", {"books": [{"title": "Aurora-0"}]}, {"books": []}, id="list"),
        pytest.param(
            "connection",
            {"booksConnection": {"edges": [{"node": {"title": "Aurora-0"}}]}},
            {"booksConnection": {"edges": []}},
            id="connection",
        ),
    ],
)
@_MANAGED_RELATIONS
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_the_named_remedy_in_a_default_manager_is_served_below_a_relation(
    monkeypatch: pytest.MonkeyPatch,
    relation: str,
    owners: int,
    shape: str,
    first: JSONObject,
    empty: JSONObject,
    *,
    optimizer: bool,
) -> None:
    """A manager that ranks in a ``pk__in`` subquery serves the one book it ranks first."""
    _seed_owners(owners)
    label, letter = ("code", "S") if relation == "shelves" else ("name", "G")
    schema = _managed_books_schema(
        monkeypatch,
        lambda rows: rows.filter(pk__in=_first_overall(rows, "title").values("pk")),
        optimizer=optimizer,
        shape=shape,
    )

    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql(
            f"{{ {relation} {{ owner: {label} {_BOOKS[shape]} }} }}",
            url="/graphql-test/",
        )

    rows = [
        {"owner": f"{letter}-{owner}", **(empty if owner else first)} for owner in range(owners)
    ]
    assert order_free(response_json(response)) == order_free({"data": {relation: rows}})


@_OPTIMIZER
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_a_consumer_prefetch_beside_a_windowed_default_manager_is_served(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A resolver's ``Prefetch`` that ranks nothing supplies the list in the manager's place."""
    _seed_owners(2)
    schema = _managed_books_schema(
        monkeypatch,
        lambda rows: _first_overall(rows, "title"),
        optimizer=optimizer,
        shelves=lambda: models.Shelf.objects.prefetch_related(
            Prefetch("books", queryset=models.Book._base_manager.filter(title__startswith="Zed")),
        ),
    )

    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql("{ shelves { code books { title } } }", url="/graphql-test/")

    assert order_free(response_json(response)) == {
        "data": {
            "shelves": [
                {"code": f"S-{owner}", "books": [{"title": f"Zed-{owner}"}]} for owner in range(2)
            ],
        },
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_a_hook_that_changes_its_sources_distinct_on_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A source's own ``DISTINCT ON`` does not cover other fields the hook puts in its place."""
    _seed_editions()
    _install(monkeypatch, "EditionType", lambda qs, _info: _newest_per_value(qs, "imprint"))

    payload = _post_editions(
        lambda: _newest_per_value(models.Edition.objects.all(), "publisher_id"),
        "{ editions { imprint } }",
        optimizer=optimizer,
    )

    assert _messages(payload) == {
        _distinct_on_refusal(
            "EditionType.get_queryset returned a queryset that",
            "Edition",
            "imprint",
        ),
    }


@_OPTIMIZER
@pytest.mark.pg
@pytest.mark.parametrize(
    ("hidden", "served"),
    [
        pytest.param(None, ["Quill", "Zed"], id="default-hook"),
        pytest.param("Quill", ["Circe", "Zed"], id="filtering-hook"),
    ],
)
@pytest.mark.django_db
def test_a_resolver_sources_own_distinct_on_is_served_through_the_hook(
    monkeypatch: pytest.MonkeyPatch,
    hidden: str | None,
    served: list[str],
    *,
    optimizer: bool,
) -> None:
    """A resolver's ``distinct("publisher_id")`` picks one edition per house from the rows the hook keeps."""
    _seed_editions()
    if hidden is not None:
        _install(monkeypatch, "EditionType", lambda qs, _info: qs.exclude(imprint=hidden))

    payload = _post_editions(
        lambda: _newest_per_value(models.Edition.objects.all(), "publisher_id"),
        "{ editions { imprint } }",
        optimizer=optimizer,
    )

    assert "errors" not in payload, payload
    names = [json_str(edition, "imprint") for edition in json_list(payload, "data", "editions")]
    assert sorted(names) == served


@_OPTIMIZER
@pytest.mark.django_db
def test_a_plain_distinct_hook_is_served(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """``distinct()`` with no field drops only equal rows, so a filter argument narrows it."""
    _seed_books()
    _install(
        monkeypatch,
        "GenreType",
        lambda qs, _info: qs.filter(books__title__in=["Aurora", "Binti", "Circe"]).distinct(),
    )

    payload = _post(
        """{ allLibraryGenresConnection(filter: { name: { iContains: "s" } }) {
               totalCount edges { node { name } } } }""",
        optimizer=optimizer,
    )

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allLibraryGenresConnection") == {
        "totalCount": 1,
        "edges": [{"node": {"name": "Spec"}}],
    }


@_OPTIMIZER
@pytest.mark.pg
@pytest.mark.django_db
def test_a_union_with_a_distinct_on_branch_is_served_as_its_primary_key_set(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """The branch picks its rows inside the union's own subquery, so a filter only narrows them."""
    _seed_books()
    _install(
        monkeypatch,
        "BookType",
        lambda qs, _info: qs.filter(title="Binti").union(_newest_per_value(qs, "shelf_id")),
    )

    payload = _post(
        """query ($hidden: ID!, $kept: ID!) {
          hidden: node(id: $hidden) { ... on BookType { title } }
          kept: node(id: $kept) { ... on BookType { title } }
        }""",
        optimizer=optimizer,
        variables={"hidden": _book_id("Aurora"), "kept": _book_id("Zed")},
    )

    assert "errors" not in payload, payload
    assert json_object(payload, "data") == {"hidden": None, "kept": {"title": "Zed"}}


def _unlocked_book_schema(
    hooked: str,
    body: _Body,
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    """A ``select_for_update = False`` book update; ``hooked`` names the type whose hook is ``body``."""

    class UnlockedGenreType(DjangoType):
        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Genre],
            info: strawberry.Info,
        ) -> QuerySet[models.Genre]:
            return body(queryset, "name") if hooked == "genre" else queryset

        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class UnlockedBookType(DjangoType):
        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Book],
            info: strawberry.Info,
        ) -> QuerySet[models.Book]:
            return body(queryset, "title") if hooked == "book" else queryset

        class Meta:
            model = models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    class UpdateUnlockedBook(DjangoMutation):
        class Meta:
            model = models.Book
            operation = "update"
            fields = ("title", "genres")
            permission_classes = []
            select_for_update = False

    @strawberry.type
    class Mutation:
        update_unlocked_book = DjangoMutationField(UpdateUnlockedBook)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, config=strawberry_config())
    return schema, UnlockedBookType, UnlockedGenreType


@_EACH_REFUSED
@pytest.mark.parametrize(
    ("hooked", "model", "column"),
    [
        pytest.param("book", "Book", "title", id="locate"),
        pytest.param("genre", "Genre", "name", id="relation-ids"),
    ],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_an_unlocked_update_refuses_a_hook_no_surface_can_narrow_and_writes_nothing(
    kind: str,
    hooked: str,
    model: str,
    column: str,
) -> None:
    """``Meta.select_for_update = False`` locates and decodes relation ids through the same seal."""
    _seed_books()
    before = _written_state()
    refused = _REFUSED[kind]
    schema, book_type, genre_type = _unlocked_book_schema(hooked, refused.body)
    variables: JSONObject = {
        "id": global_id_for(book_type, models.Book.objects.get(title="Zed").pk),
        "genres": [global_id_for(genre_type, models.Genre.objects.get(name="Myth").pk)],
    }

    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql(
            """mutation ($id: ID!, $genres: [ID!]) {
              updateUnlockedBook(id: $id, data: { title: "Renamed", genres: $genres }) {
                node { title } } }""",
            variables=variables,
            url="/graphql-test/",
        )

    assert _messages(response_json(response)) == {
        refused.refusal(
            f"Unlocked{model}Type.get_queryset returned a queryset that",
            model,
            column,
        ),
    }
    assert _written_state() == before


@pytest.mark.parametrize(
    ("surface", "coroutine"),
    [
        pytest.param("connection-filter", False, id="connection-filter-sync-hook"),
        pytest.param("node", False, id="node-sync-hook"),
        pytest.param("walked-leaf", False, id="walked-leaf-sync-hook"),
        pytest.param("connection-filter", True, id="connection-filter-async-hook"),
        pytest.param("node", True, id="node-async-hook"),
    ],
)
@_EACH_REFUSED
@pytest.mark.django_db(transaction=True)
async def test_a_hook_no_surface_can_narrow_is_refused_over_the_async_view(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    surface: str,
    *,
    coroutine: bool,
) -> None:
    """The async view refuses a sync and an ``async def`` hook with the same text."""
    refused = _REFUSED[kind]
    chosen = _SURFACES[surface]
    await sync_to_async(chosen.seed)()
    variables = await sync_to_async(chosen.variables)() if chosen.variables is not None else None
    _install(
        monkeypatch,
        chosen.type_name,
        lambda qs, _info: refused.body(qs, chosen.column),
        coroutine=coroutine,
    )

    payload = await _post_async(chosen.query, variables)

    assert _messages(payload) == {
        refused.refusal(
            f"{chosen.type_name}.get_queryset returned a queryset that",
            chosen.model,
            chosen.column,
        ),
    }


def _sorted(value: object) -> object:
    """``value`` with every list of rows sorted, for surfaces that do not order them."""
    if is_json_object(value):
        return {key: _sorted(item) for key, item in value.items()}
    if is_json_list(value):
        return sorted((_sorted(item) for item in value), key=repr)
    return value


@dataclass(frozen=True)
class _Remedied:
    """A surface the windowed hook answered wrongly, and what the remedy serves there."""

    type_name: str
    column: str
    seed: Callable[[], None]
    query: str
    expected: JSONObject


#: ``annotated`` keeps Ancillary, Babel, Circe, Quill and Zed (Aurora and Binti hidden)
#: and Anime, Baroque, Cozy, Mythic and Quixotic (Arcana and Biopunk hidden).
_REMEDIED = {
    "connection-filter": _Remedied(
        "GenreType",
        "name",
        _seed_genres,
        '{ allLibraryGenresConnection(filter: { name: { iContains: "r" } }) { totalCount } }',
        {"allLibraryGenresConnection": {"totalCount": 1}},
    ),
    "node": _Remedied(
        "BookType",
        "title",
        _seed_books,
        """query ($hidden: ID!, $kept: ID!) {
          hidden: node(id: $hidden) { ... on BookType { title } }
          kept: node(id: $kept) { ... on BookType { title } }
        }""",
        {"hidden": None, "kept": {"title": "Zed"}},
    ),
    "walked-leaf": _Remedied(
        "BookType",
        "title",
        _seed_books,
        """{ hidden: allLibraryGenres(filter: { booksTitle: { exact: "Aurora" } }) { name }
             kept: allLibraryGenres(filter: { booksTitle: { exact: "Zed" } }) { name } }""",
        {"hidden": [], "kept": [{"name": "Spec"}]},
    ),
    "filtered-parent-child": _Remedied(
        "BookType",
        "title",
        _seed_books,
        '{ allLibraryShelves(filter: { code: { exact: "A-1" } }) { books { title } } }',
        {"allLibraryShelves": [{"books": [{"title": "Zed"}]}]},
    ),
    "every-parent-child": _Remedied(
        "BookType",
        "title",
        _seed_books,
        "{ allLibraryShelves { code books { title } } }",
        {
            "allLibraryShelves": [
                {"code": "A-1", "books": [{"title": "Zed"}]},
                {"code": "B-2", "books": [{"title": "Ancillary"}, {"title": "Circe"}]},
                {"code": "C-3", "books": [{"title": "Babel"}, {"title": "Quill"}]},
            ],
        },
    ),
    "related-filter": _Remedied(
        "BookType",
        "title",
        _seed_books,
        '{ allLibraryShelves(filter: { books: { some: { title: { iContains: "r" } } } }) { code } }',
        {"allLibraryShelves": [{"code": "B-2"}]},
    ),
}


@_OPTIMIZER
@pytest.mark.parametrize("surface", list(_REMEDIED))
@pytest.mark.django_db
def test_the_named_remedy_serves_the_windowed_rows_narrowed_by_the_request(
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    *,
    optimizer: bool,
) -> None:
    """``queryset.filter(pk__in=<ranked rows>.values("pk"))`` narrows the ranked set itself."""
    chosen = _REMEDIED[surface]
    chosen.seed()
    _install_shape(monkeypatch, chosen.type_name, "annotated", chosen.column, remedied=True)
    variables: JSONObject | None = None
    if surface == "node":
        variables = {"hidden": _book_id("Aurora"), "kept": _book_id("Zed")}

    payload = _post(chosen.query, optimizer=optimizer, variables=variables)

    assert "errors" not in payload, payload
    assert _sorted(json_object(payload, "data")) == _sorted(chosen.expected)


@_OPTIMIZER
@pytest.mark.django_db
def test_the_named_remedy_pages_a_keyset_connection_through_the_windowed_rows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """The second keyset page seeks within the first three issues by title, newest first."""
    _seed_issues()
    _install_shape(monkeypatch, "IssueType", "aliased", "title", remedied=True)
    query = """query ($after: String) {
      allLibraryIssuesConnection(first: 2, after: $after) {
        edges { node { title } } pageInfo { endCursor } } }"""

    first = _post(query, optimizer=optimizer)
    cursor = json_at(first, "data", "allLibraryIssuesConnection", "pageInfo", "endCursor")
    second = _post(query, optimizer=optimizer, variables={"after": cursor})

    pages = [
        [
            json_at(edge, "node", "title")
            for edge in json_list(page, "data", "allLibraryIssuesConnection", "edges")
        ]
        for page in (first, second)
    ]
    assert pages == [["Babel", "Ancillary"], ["Aurora"]]


#: The newest book of each shelf is Zed, Circe or Quill; Aurora is an older one of Zed's shelf.
_NEWEST_BOOKS = {
    "node": _Remedied(
        "BookType",
        "shelf_id",
        _seed_books,
        _REMEDIED["node"].query,
        {"hidden": None, "kept": {"title": "Zed"}},
    ),
    "related-filter": _Remedied(
        "BookType",
        "shelf_id",
        _seed_books,
        """{ hidden: allLibraryShelves(filter: { books: { some: { title: { exact: "Aurora" } } } }) {
               code }
             kept: allLibraryShelves(filter: { books: { some: { title: { exact: "Zed" } } } }) {
               code } }""",
        {"hidden": [], "kept": [{"code": "A-1"}]},
    ),
    "connection-filter": _Remedied(
        "BookType",
        "shelf_id",
        _seed_books,
        """{ allLibraryGenres(filter: { name: { exact: "Spec" } }) {
               hidden: booksConnection(filter: { title: { exact: "Aurora" } }) {
                 edges { node { title } } }
               kept: booksConnection(filter: { title: { exact: "Zed" } }) {
                 edges { node { title } } } } }""",
        {
            "allLibraryGenres": [
                {"hidden": {"edges": []}, "kept": {"edges": [{"node": {"title": "Zed"}}]}},
            ],
        },
    ),
}


@_OPTIMIZER
@pytest.mark.pg
@pytest.mark.parametrize("surface", list(_NEWEST_BOOKS))
@pytest.mark.django_db
def test_the_named_remedy_keeps_the_rows_distinct_on_hides_out(
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    *,
    optimizer: bool,
) -> None:
    """The refusal's own spelling, ``DISTINCT ON`` in a ``pk__in`` subquery, hides the older rows."""
    chosen = _NEWEST_BOOKS[surface]
    chosen.seed()
    _install(
        monkeypatch,
        chosen.type_name,
        lambda qs, _info: qs.filter(
            pk__in=_newest_per_value(models.Book.objects.all(), chosen.column).values("pk"),
        ),
    )
    variables: JSONObject | None = None
    if surface == "node":
        variables = {"hidden": _book_id("Aurora"), "kept": _book_id("Zed")}

    payload = _post(chosen.query, optimizer=optimizer, variables=variables)

    assert "errors" not in payload, payload
    assert _sorted(json_object(payload, "data")) == _sorted(chosen.expected)

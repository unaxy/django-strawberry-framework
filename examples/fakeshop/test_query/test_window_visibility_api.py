"""Live GraphQL HTTP tests for a ``get_queryset`` hook whose rows a window function's value keeps.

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
visibility boundary, a windowed cascade root or target and a windowed ``Prefetch`` child,
and a ``Meta.select_for_update = False`` update locates and decodes relation ids through
it too. A sliced windowed hook is refused as ``sliced`` where the seal refuses slices. A
window the hook selects but never compares, and a windowed ``union()`` branch, are served.
The remedy it names, ranking in a subquery
(``queryset.filter(pk__in=<ranked rows>.values("pk"))``), is served on each surface as the
ranked rows narrowed by the request, with and without the optimizer.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

import pytest
import strawberry
from apps.library import models
from apps.library import schema as library_schema
from apps.library.filters_genre import GenreFilter
from asgiref.sync import sync_to_async
from config import schema as project_schema
from django.db.models import F, Model, Prefetch, QuerySet, Window
from django.db.models.functions import RowNumber, Substr
from django.db.models.lookups import Exact
from django.test import override_settings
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
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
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


async def _post_async(query: str, variables: JSONObject | None) -> JSONObject:
    """Post to the shipped schema over its async view."""
    with _MOUNT.serving(project_schema.schema, **_ERROR_POLICY_PASS_THROUGH):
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


def _messages(payload: JSONObject) -> set[str]:
    return {json_str(error, "message") for error in json_list(payload, "errors")}


def _install(
    monkeypatch: pytest.MonkeyPatch,
    type_name: str,
    body: Callable[[QuerySet[Model], strawberry.Info[object, object]], QuerySet[Model]],
) -> None:
    """Make ``type_name``'s ``get_queryset`` return ``body(queryset, info)``."""

    def _hook(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: strawberry.Info[object, object],
        **kwargs: object,
    ) -> QuerySet[Model]:
        del cls, kwargs
        return body(queryset, info)

    monkeypatch.setattr(read_attr(library_schema, type_name), "get_queryset", classmethod(_hook))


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


def _book_id(word: str) -> str:
    return global_id_for(library_schema.BookType, models.Book.objects.get(title=word).pk)


def _genre_id(name: str) -> str:
    return global_id_for(library_schema.GenreType, models.Genre.objects.get(name=name).pk)


@dataclass(frozen=True)
class _Surface:
    """One surface reading ``type_name``'s hook over ``column``: its seed and request."""

    type_name: str
    model: str
    column: str
    seed: Callable[[], None]
    query: str
    variables: Callable[[], JSONObject] | None = None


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
    ),
    "node": _Surface(
        "BookType",
        "Book",
        "title",
        _seed_books,
        "query ($id: ID!) { node(id: $id) { ... on BookType { title } } }",
        lambda: {"id": _book_id("Aurora")},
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
@pytest.mark.django_db
def test_windowed_hook_is_refused_on_every_surface(
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    *,
    optimizer: bool,
) -> None:
    """Each surface answers a windowed hook with the ``windowed`` refusal, and writes nothing."""
    chosen = _SURFACES[surface]
    chosen.seed()
    titles = sorted(models.Book.objects.values_list("title", flat=True))
    genres = sorted(models.Book.genres.through.objects.values_list("book_id", "genre_id"))
    _install(monkeypatch, "VenueType", lambda queryset, _info: queryset)
    _install_shape(monkeypatch, chosen.type_name, "annotated", chosen.column)

    payload = _post(
        chosen.query,
        optimizer=optimizer,
        variables=chosen.variables() if chosen.variables is not None else None,
    )

    assert _messages(payload) == {
        _refusal(
            f"{chosen.type_name}.get_queryset returned a queryset that",
            chosen.model,
            _WINDOW_RANK,
        ),
    }
    assert sorted(models.Book.objects.values_list("title", flat=True)) == titles
    assert sorted(models.Book.genres.through.objects.values_list("book_id", "genre_id")) == genres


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
@pytest.mark.django_db
def test_a_windowed_cascade_target_is_refused_naming_the_edge(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """``CirculationDeskType``'s cascade over ``shelf`` refuses a windowed ``ShelfType`` hook."""
    _seed_desks()
    _install_shape(monkeypatch, "ShelfType", "annotated", "code")

    payload = _post("{ allLibraryCirculationDesks { name } }", optimizer=optimizer)

    assert _messages(payload) == {
        _refusal(
            "ShelfType.get_queryset returned a queryset for the cascade subquery on "
            "CirculationDesk.shelf that",
            "Shelf",
            _WINDOW_RANK,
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


def _windowed_genres_resolver(_root: object, _info: strawberry.Info) -> QuerySet[Model]:
    return _first_three(models.Genre.objects.all(), "name")


@_OPTIMIZER
@pytest.mark.django_db
def test_a_windowed_resolver_source_is_refused_before_the_hook_runs(*, optimizer: bool) -> None:
    """The source a consumer resolver hands ``GenreType``'s visibility is sealed and refused."""
    _seed_genres()

    @strawberry.type
    class Query:
        genres: list[library_schema.GenreType] = DjangoListField(
            library_schema.GenreType,
            resolver=_windowed_genres_resolver,
        )

    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )

    with _MOUNT.serving(schema, **_ERROR_POLICY_PASS_THROUGH):
        response = post_graphql("{ genres { name } }", url="/graphql-test/")

    assert _messages(response_json(response)) == {
        _refusal(
            "apply_type_visibility for GenreType got a source queryset that",
            "Genre",
            _WINDOW_RANK,
        ),
    }


def _unlocked_book_schema(
    windowed: str,
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    """A ``Meta.select_for_update = False`` book update; ``windowed`` names the type whose hook ranks."""

    class UnlockedGenreType(DjangoType):
        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Genre],
            info: strawberry.Info,
        ) -> QuerySet[models.Genre]:
            return _first_three(queryset, "name") if windowed == "genre" else queryset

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
            return _first_per_initial(queryset, "title") if windowed == "book" else queryset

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


@pytest.mark.parametrize(
    ("windowed", "subject", "model"),
    [
        pytest.param("book", "UnlockedBookType.get_queryset", "Book", id="locate"),
        pytest.param("genre", "UnlockedGenreType.get_queryset", "Genre", id="relation-ids"),
    ],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_an_unlocked_update_refuses_a_windowed_hook_and_writes_nothing(
    windowed: str,
    subject: str,
    model: str,
) -> None:
    """``Meta.select_for_update = False`` locates and decodes relation ids through the same seal."""
    _seed_books()
    titles = sorted(models.Book.objects.values_list("title", flat=True))
    genres = sorted(models.Book.genres.through.objects.values_list("book_id", "genre_id"))
    schema, book_type, genre_type = _unlocked_book_schema(windowed)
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
        _refusal(f"{subject} returned a queryset that", model, _WINDOW_RANK),
    }
    assert sorted(models.Book.objects.values_list("title", flat=True)) == titles
    assert sorted(models.Book.genres.through.objects.values_list("book_id", "genre_id")) == genres


@pytest.mark.parametrize("surface", ["connection-filter", "node", "walked-leaf"])
@pytest.mark.django_db(transaction=True)
async def test_windowed_hook_is_refused_over_the_async_view(
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
) -> None:
    """The async view refuses a windowed hook with the same text."""
    chosen = _SURFACES[surface]
    await sync_to_async(chosen.seed)()
    variables = await sync_to_async(chosen.variables)() if chosen.variables is not None else None
    _install_shape(monkeypatch, chosen.type_name, "annotated", chosen.column)

    payload = await _post_async(chosen.query, variables)

    assert _messages(payload) == {
        _refusal(
            f"{chosen.type_name}.get_queryset returned a queryset that",
            chosen.model,
            _WINDOW_RANK,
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

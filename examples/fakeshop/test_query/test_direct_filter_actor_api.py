"""A set built outside the GraphQL pipeline scopes its hops as the request's actor sees them.

DRF's ``DjangoFilterBackend`` builds the package's ``FilterSet`` with ``request=`` its
``Request``, and django-filter's ``FilterView`` and a consumer's own view build one with
``request=`` Django's; none runs a resolver, so no Strawberry ``Info`` exists. Every
``DjangoType.get_queryset`` such a set reaches (a walked key's hop, a relation key's target, an
intermediate model, a logical arm's branch) reads the actor off ``info.context.request`` as it
does under GraphQL, so each answer here equals the same filter's answer over ``/graphql/`` for
the same session: the anonymous viewer never matches through the secret shelf
``ShelfType.get_queryset`` hides, staff do.

A ``RelatedFilter`` head the form data names (``shelf=<pk>``, a flat copy such as
``shelves__books__shelf=<pk>``), which GraphQL cannot name, walks its path as the relation key
does and validates its key against the rows its target type lets the actor see: a hidden row's
key is refused with the body a key naming no row gets, and every hop runs its hook once, none
for a request naming no head.

A declared ``ModelChoiceFilter`` / ``ModelMultipleChoiceFilter`` under a ``null_label``
(``ShelfFilter``'s ``*_or_none`` leaves, keyed by branch name) sent its null value answers its
relation's null test over the branches the actor may see, alone, beside branch names and
under ``exclude=True``, raw and over ``/graphql/`` alike.
"""

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, ClassVar, NamedTuple, Protocol

import pytest
from apps.library import models
from apps.library import schema as library_schema
from apps.library.filters import BookFilter, BranchFilter, CatalogueBookFilter, ShelfFilter
from apps.library.filters_genre import GenreFilter
from apps.products.services import create_users
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.db import connection
from django.db.models import Model, QuerySet
from django.http import HttpRequest, JsonResponse, QueryDict
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import path
from django_filters import CharFilter, Filter, ModelChoiceFilter
from django_filters.filterset import BaseFilterSet
from django_filters.rest_framework import DjangoFilterBackend
from django_filters.views import FilterView
from graphql_client import (
    JSONObject,
    captured_sql,
    graphql_payload,
    json_list,
    json_loads,
    json_object,
    json_str,
    read_attr,
    table_reads,
)
from rest_framework import generics
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from strawberry.django.context import StrawberryDjangoContext
from typing_extensions import override

from django_strawberry_framework import DjangoType
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.utils._narrowing import get_item, require_instance
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import ModelSerializerBase

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse


class _BookTitleSerializer(ModelSerializerBase[models.Book]):
    class Meta:
        model = models.Book
        fields = ("title",)


class _BranchNameSerializer(ModelSerializerBase[models.Branch]):
    class Meta:
        model = models.Branch
        fields = ("name",)


class _BookListView(generics.ListAPIView[models.Book]):
    """A session-authenticated DRF list of books filtered through ``DjangoFilterBackend``."""

    queryset = models.Book.objects.order_by("pk")
    serializer_class = _BookTitleSerializer
    filter_backends = (DjangoFilterBackend,)
    filterset_class: ClassVar[type[BaseFilterSet]] = BookFilter
    authentication_classes = (SessionAuthentication,)
    permission_classes = ()
    renderer_classes = (JSONRenderer,)
    pagination_class = None


class _CatalogueBookListView(_BookListView):
    filterset_class: ClassVar[type[BaseFilterSet]] = CatalogueBookFilter


class _BranchListView(generics.ListAPIView[models.Branch]):
    """The branch twin of ``_BookListView``."""

    queryset = models.Branch.objects.order_by("pk")
    serializer_class = _BranchNameSerializer
    filter_backends = (DjangoFilterBackend,)
    filterset_class: ClassVar[type[BaseFilterSet]] = BranchFilter
    authentication_classes = (SessionAuthentication,)
    permission_classes = ()
    renderer_classes = (JSONRenderer,)
    pagination_class = None


class _ShelfCodeSerializer(ModelSerializerBase[models.Shelf]):
    class Meta:
        model = models.Shelf
        fields = ("code",)


class _GenreNameSerializer(ModelSerializerBase[models.Genre]):
    class Meta:
        model = models.Genre
        fields = ("name",)


class _ShelfListView(generics.ListAPIView[models.Shelf]):
    """The shelf twin of ``_BookListView``."""

    queryset = models.Shelf.objects.order_by("pk")
    serializer_class = _ShelfCodeSerializer
    filter_backends = (DjangoFilterBackend,)
    filterset_class: ClassVar[type[BaseFilterSet]] = ShelfFilter
    authentication_classes = (SessionAuthentication,)
    permission_classes = ()
    renderer_classes = (JSONRenderer,)
    pagination_class = None


class _GenreListView(generics.ListAPIView[models.Genre]):
    """The genre twin of ``_BookListView``."""

    queryset = models.Genre.objects.order_by("pk")
    serializer_class = _GenreNameSerializer
    filter_backends = (DjangoFilterBackend,)
    filterset_class: ClassVar[type[BaseFilterSet]] = GenreFilter
    authentication_classes = (SessionAuthentication,)
    permission_classes = ()
    renderer_classes = (JSONRenderer,)
    pagination_class = None


class _ActorHeaderAuthentication(BaseAuthentication):
    """Authenticates the user the ``X-Actor`` header names; Django's middleware never sees it."""

    @override
    def authenticate(self, request: Request) -> tuple[AbstractBaseUser, None] | None:
        username = request.headers.get("X-Actor")
        if username is None:
            return None
        return get_user_model().objects.get(username=username), None


class _LazyActorBookListView(_BookListView):
    """Authenticates only when something reads ``request.user`` (DRF's lazy ``Request``)."""

    authentication_classes = (_ActorHeaderAuthentication,)

    @override
    def perform_authentication(self, request: Request) -> None:
        """Leave authentication to the first ``request.user`` read."""


class _ListedFilterView(FilterView):
    """django-filter's ``FilterView`` answering its filtered rows' ``column`` as JSON."""

    column = "title"

    @override
    def render_to_response(
        self,
        context: dict[str, object],
        **response_kwargs: object,
    ) -> JsonResponse:
        rows: QuerySet[Model] = self.object_list
        return JsonResponse(
            [{self.column: read_attr(row, self.column)} for row in rows],
            safe=False,
        )


class _CheckedFilterView(_ListedFilterView):
    """``_ListedFilterView`` answering a form that refuses the request with its errors, as 400."""

    @override
    def render_to_response(
        self,
        context: dict[str, object],
        **response_kwargs: object,
    ) -> JsonResponse:
        filterset = require_instance(context["filter"], BaseFilterSet)
        if not filterset.is_valid():
            return JsonResponse({"errors": filterset.form.errors.get_json_data()}, status=400)
        return super().render_to_response(context, **response_kwargs)


def _sees_all(request: HttpRequest | None) -> bool:
    return request is not None and read_attr(request.user, "is_staff") is True


def _staff_branches(request: HttpRequest | None) -> QuerySet[models.Branch]:
    rows = models.Branch.objects.all()
    return rows if _sees_all(request) else rows.none()


#: Made once, at import, for every request ``_InstalledShelfFilter`` serves.
_INSTALLED: dict[str, Filter] = {
    "topic": CharFilter(field_name="topic", method="for_staff"),
    "home": ModelChoiceFilter(
        field_name="branch",
        to_field_name="name",
        queryset=_staff_branches,
    ),
}


class _InstalledShelfFilter(FilterSet):
    """A set whose ``__init__`` puts the ``_INSTALLED`` filters on itself."""

    class Meta:
        model = models.Shelf
        fields = ("code",)

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
        self.filters.update(_INSTALLED)

    def for_staff(
        self,
        queryset: QuerySet[Model],
        name: str,
        value: str,
    ) -> QuerySet[Model]:
        """The rows ``value`` names, for staff alone."""
        return queryset.filter(**{name: value}) if _sees_all(self.request) else queryset.none()


class _InstalledShelfListView(_ShelfListView):
    filterset_class: ClassVar[type[BaseFilterSet]] = _InstalledShelfFilter


class _SelfCleaningForm(forms.Form):
    """A consumer's ``Meta.form`` that validates itself as it is built."""

    def __init__(
        self,
        data: Mapping[str, object] | QueryDict | None = None,
        *,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data=data, prefix=prefix)
        _ = self.is_valid()


class _SelfCleaningBookFilter(BookFilter):
    class Meta(BookFilter.Meta):
        form = _SelfCleaningForm


# Each set a head row filters: its class, the rows it filters, and the column a row answers.
_HEAD_SETS: dict[str, tuple[type[FilterSet], QuerySet[Model], str]] = {
    "books": (BookFilter, models.Book.objects.order_by("pk"), "title"),
    "self-cleaning-books": (_SelfCleaningBookFilter, models.Book.objects.order_by("pk"), "title"),
    "shelves": (ShelfFilter, models.Shelf.objects.order_by("pk"), "code"),
    "branches": (BranchFilter, models.Branch.objects.order_by("pk"), "name"),
    "genres": (GenreFilter, models.Genre.objects.order_by("pk"), "name"),
    "installed-shelves": (_InstalledShelfFilter, models.Shelf.objects.order_by("pk"), "code"),
}


def _consumer_rows(request: HttpRequest, route: str) -> JsonResponse:
    """A consumer view building a set over its query string with ``request=``."""
    filterset_class, queryset, column = _HEAD_SETS[route]
    filterset = filterset_class(request.GET, queryset=queryset, request=request)
    if not filterset.is_valid():
        return JsonResponse({"errors": filterset.form.errors.get_json_data()}, status=400)
    return JsonResponse(list(filterset.qs.values(column)), safe=False)


def _consumer_book_titles(request: HttpRequest) -> JsonResponse:
    """A consumer view building ``BookFilter`` over a JSON body, as its own code would."""
    return _consumer_answer(request, request)


def _consumer_book_titles_without_request(request: HttpRequest) -> JsonResponse:
    """The same view building its set with no ``request=``."""
    return _consumer_answer(request, None)


def _consumer_answer(request: HttpRequest, handed: HttpRequest | None) -> JsonResponse:
    filterset = BookFilter(
        data=json_object(json_loads(request.body)),
        queryset=models.Book.objects.order_by("pk"),
        request=handed,
    )
    if not filterset.is_valid():
        return JsonResponse({"errors": filterset.errors}, status=400)
    return JsonResponse({"titles": sorted(filterset.qs.values_list("title", flat=True))})


urlpatterns = [
    path("direct/books/", _BookListView.as_view()),
    path("direct/catalogue-books/", _CatalogueBookListView.as_view()),
    path("direct/branches/", _BranchListView.as_view()),
    path("direct/lazy-actor-books/", _LazyActorBookListView.as_view()),
    path(
        "direct/view-books/",
        _ListedFilterView.as_view(
            filterset_class=BookFilter,
            queryset=models.Book.objects.order_by("pk"),
        ),
    ),
    path(
        "direct/view-catalogue-books/",
        _ListedFilterView.as_view(
            filterset_class=CatalogueBookFilter,
            queryset=models.Book.objects.order_by("pk"),
        ),
    ),
    path(
        "direct/view-branches/",
        _ListedFilterView.as_view(
            filterset_class=BranchFilter,
            queryset=models.Branch.objects.order_by("pk"),
            column="name",
        ),
    ),
    path("direct/consumer-books/", _consumer_book_titles),
    path("direct/consumer-books-without-request/", _consumer_book_titles_without_request),
    path("direct/heads/backend/books/", _BookListView.as_view()),
    path("direct/heads/backend/shelves/", _ShelfListView.as_view()),
    path("direct/heads/backend/branches/", _BranchListView.as_view()),
    path("direct/heads/backend/genres/", _GenreListView.as_view()),
    path("direct/heads/backend/installed-shelves/", _InstalledShelfListView.as_view()),
    *(
        path(
            f"direct/heads/filter-view/{route}/",
            _CheckedFilterView.as_view(
                filterset_class=filterset_class,
                queryset=queryset,
                column=column,
            ),
        )
        for route, (filterset_class, queryset, column) in _HEAD_SETS.items()
    ),
    path("direct/heads/consumer/<str:route>/", _consumer_rows),
]


def _world() -> dict[str, int]:
    """An open branch's open and secret shelves (the secret one also a second branch's), a vault's."""
    home = models.Branch.objects.create(name="Home", city="Boston")
    annex = models.Branch.objects.create(name="Annex", city="Boston")
    vault = models.Branch.objects.create(name="Vault", city="restricted")
    open_shelf = models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    secret = models.Shelf.objects.create(code="S-secret", topic="secret", branch=home)
    vault_shelf = models.Shelf.objects.create(code="S-vault", topic="general", branch=vault)
    secret.alt_branches.add(annex)
    _ = models.Book.objects.create(title="b-open", shelf=open_shelf)
    _ = models.Book.objects.create(title="b-secret", shelf=secret)
    _ = models.Book.objects.create(title="b-vault", shelf=vault_shelf)
    return {"secret": require_instance(secret.pk, int)}


def _client(viewer: str) -> Client:
    client = Client()
    if viewer == "staff":
        client.force_login(get_user_model().objects.get(username="staff_1"))
    return client


def _listed_names(
    client: Client,
    route: str,
    query: dict[str, str],
    column: str,
) -> list[str]:
    with override_settings(ROOT_URLCONF=__name__):
        response = client.get(f"/direct/{route}/?{_query_string(query)}")
    assert response.status_code == 200, response.content
    return sorted(json_str(row, column) for row in json_list(json_loads(response.content)))


def _query_string(query: dict[str, str]) -> str:
    data = QueryDict(mutable=True)
    data.update(query)
    return data.urlencode()


def _graphql_names(client: Client, document: str) -> list[str]:
    payload = graphql_payload(document, client=client)
    rows = json_list(json_object(payload, "data"), "rows")
    return sorted(json_str(row, "k") for row in rows)


class _ViewerAnswers(Protocol):
    """A row's answer for each viewer."""

    @property
    def anonymous(self) -> list[str]: ...

    @property
    def staff(self) -> list[str]: ...


def _seen_by(row: _ViewerAnswers, viewer: str) -> list[str]:
    """The answer ``row`` gives ``viewer``."""
    return {"anonymous": row.anonymous, "staff": row.staff}[viewer]


class _BackendRow(NamedTuple):
    """A ``DjangoFilterBackend`` query and the same filter over fakeshop's ``/graphql/``."""

    route: str
    query: dict[str, str]
    column: str
    twin: str
    anonymous: list[str]
    staff: list[str]


_BACKEND_ROWS = {
    "forward-key-to-a-hidden-shelf": _BackendRow(
        "catalogue-books",
        {"shelf": "{secret}"},
        "title",
        "{{ rows: allLibraryCatalogueBooks(filter: {{shelf: {{exact: {secret}}}}}) {{ k: title }} }}",
        [],
        ["b-secret"],
    ),
    "walked-column-on-a-hidden-shelf": _BackendRow(
        "books",
        {"shelf__topic": "secret"},
        "title",
        '{{ rows: allLibraryBooks(filter: {{shelf: {{topic: {{exact: "secret"}}}}}}) {{ k: title }} }}',
        [],
        ["b-secret"],
    ),
    "walked-through-a-hidden-branch": _BackendRow(
        "books",
        {"shelf__branch__name": "Vault"},
        "title",
        (
            '{{ rows: allLibraryBooks(filter: {{shelf: {{branch: {{name: {{exact: "Vault"}}}}}}}}) '
            "{{ k: title }} }}"
        ),
        [],
        ["b-vault"],
    ),
    "to-many-key-naming-a-hidden-shelf": _BackendRow(
        "branches",
        {"alt_shelves": "{secret}"},
        "name",
        "{{ rows: allLibraryBranches(filter: {{altShelves: {{exact: [{secret}]}}}}) {{ k: name }} }}",
        [],
        ["Annex"],
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
@pytest.mark.parametrize("shape", sorted(_BACKEND_ROWS))
def test_django_filter_backend_scopes_each_hop_as_the_sessions_actor(
    shape: str,
    viewer: str,
) -> None:
    """``DjangoFilterBackend``'s set answers as the same filter over GraphQL for the viewer."""
    create_users(1)
    row = _BACKEND_ROWS[shape]
    pks = _world()
    client = _client(viewer)
    expected = _seen_by(row, viewer)
    query = {key: value.format(**pks) for key, value in row.query.items()}

    assert _listed_names(client, row.route, query, row.column) == expected
    assert _graphql_names(client, row.twin.format(**pks)) == expected


@pytest.mark.django_db
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
@pytest.mark.parametrize("shape", sorted(_BACKEND_ROWS))
def test_filter_view_scopes_each_hop_as_the_sessions_actor(shape: str, viewer: str) -> None:
    """django-filter's ``FilterView`` set answers as the same filter over GraphQL for the viewer."""
    create_users(1)
    row = _BACKEND_ROWS[shape]
    pks = _world()
    client = _client(viewer)
    expected = _seen_by(row, viewer)
    query = {key: value.format(**pks) for key, value in row.query.items()}

    assert _listed_names(client, f"view-{row.route}", query, row.column) == expected
    assert _graphql_names(client, row.twin.format(**pks)) == expected


# (consumer JSON data, the same filter over /graphql/)
_ARM_ROWS = {
    "flat-key-in-an-or-arm": (
        {"or": [{"shelf__code": "S-secret"}]},
        (
            '{ rows: allLibraryBooks(filter: {or: [{shelf: {code: {exact: "S-secret"}}}]}) '
            "{ k: title } }"
        ),
    ),
    "nested-branch-in-an-or-arm": (
        {"or": [{"shelf": {"code": {"exact": "S-secret"}}}]},
        (
            '{ rows: allLibraryBooks(filter: {or: [{shelf: {code: {exact: "S-secret"}}}]}) '
            "{ k: title } }"
        ),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("viewer", "expected"),
    [("anonymous", []), ("staff", ["b-secret"])],
    ids=["anonymous", "staff"],
)
@pytest.mark.parametrize("shape", sorted(_ARM_ROWS))
def test_a_consumer_built_set_scopes_its_logical_arms_as_the_requests_actor(
    shape: str,
    viewer: str,
    expected: list[str],
) -> None:
    """A set a consumer view builds with ``request=`` scopes every arm as GraphQL does."""
    create_users(1)
    data, document = _ARM_ROWS[shape]
    _ = _world()
    client = _client(viewer)

    assert _post_consumer(client, "consumer-books", data) == expected
    assert _graphql_names(client, document) == expected


def _post_consumer(client: Client, route: str, data: Mapping[str, object]) -> list[object]:
    with override_settings(ROOT_URLCONF=__name__):
        # raw-envelope exemption: a consumer's own non-GraphQL view (a DRF / django-filter
        # route), which no GraphQL client helper reaches.
        response = client.post(
            f"/direct/{route}/",
            data=json.dumps(data),
            content_type="application/json",
        )
    assert response.status_code == 200, response.content
    return json_list(json_loads(response.content), "titles")


# The consumer data each row sends: a walked key's hop and a logical arm's branch.
_HOOK_SHAPES: dict[str, dict[str, object]] = {
    "walked-key": {"shelf__topic": "secret"},
    "nested-branch-in-an-or-arm": {"or": [{"shelf": {"topic": {"exact": "secret"}}}]},
}

# How a hook reads the request off ``info.context``: Strawberry's context answers all three.
_CONTEXT_READS: dict[str, Callable[[StrawberryDjangoContext], object]] = {
    "attribute": lambda context: context.request,
    "item": lambda context: get_item(context, "request"),
    "get": lambda context: object_result(context.get, "request"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("read", sorted(_CONTEXT_READS))
@pytest.mark.parametrize("shape", sorted(_HOOK_SHAPES))
def test_a_consumer_built_sets_hooks_read_the_request_off_the_context(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    read: str,
) -> None:
    """Each hook reads the view's request off ``info.context`` as Strawberry's context spells it.

    The context holds no response (``None``): nothing would merge one into the view's reply.
    """
    create_users(1)
    _ = _world()
    seen: list[tuple[object, object]] = []

    def hook(
        _cls: type[library_schema.ShelfType],
        queryset: QuerySet[models.Shelf],
        info: object,
    ) -> QuerySet[models.Shelf]:
        context = require_instance(read_attr(info, "context"), StrawberryDjangoContext)
        request = require_instance(_CONTEXT_READS[read](context), HttpRequest)
        seen.append((request.user.get_username(), context.response))
        return queryset

    monkeypatch.setattr(library_schema.ShelfType, "get_queryset", classmethod(hook))
    client = _client("staff")

    assert _post_consumer(client, "consumer-books", _HOOK_SHAPES[shape]) == ["b-secret"]
    assert set(seen) == {("staff_1", None)}


# The same filters over /graphql/, for the memo rows.
_HOOK_TWINS = {
    "walked-key": '{ rows: allLibraryBooks(filter: {shelf: {topic: {exact: "secret"}}}) { k: title } }',
    "nested-branch-in-an-or-arm": (
        '{ rows: allLibraryBooks(filter: {or: [{shelf: {topic: {exact: "secret"}}}]}) '
        "{ k: title } }"
    ),
}

# The attribute a memoizing hook stores on ``info.context``.
_MEMO = "visible_shelf_memo"


# How each path sends a memo shape: the consumer view's raw data, or its ``/graphql/`` twin.
_MEMO_SURFACES: dict[str, Callable[[Client, str], Sequence[object]]] = {
    "direct": lambda client, shape: _post_consumer(client, "consumer-books", _HOOK_SHAPES[shape]),
    "graphql": lambda client, shape: _graphql_names(client, _HOOK_TWINS[shape]),
}


@pytest.mark.django_db
@pytest.mark.parametrize("surface", sorted(_MEMO_SURFACES))
@pytest.mark.parametrize("shape", sorted(_HOOK_SHAPES))
def test_a_hook_memoizes_on_the_context_on_either_path(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    surface: str,
) -> None:
    """A hook may store a value on ``info.context`` and read it back, as Strawberry's allows."""
    create_users(1)
    _ = _world()
    seen: list[object] = []

    def hook(
        _cls: type[library_schema.ShelfType],
        queryset: QuerySet[models.Shelf],
        info: object,
    ) -> QuerySet[models.Shelf]:
        context = read_attr(info, "context")
        setattr(context, _MEMO, len(seen))
        seen.append(read_attr(context, _MEMO))
        return queryset

    monkeypatch.setattr(library_schema.ShelfType, "get_queryset", classmethod(hook))
    client = _client("staff")

    assert _MEMO_SURFACES[surface](client, shape) == ["b-secret"]
    assert seen
    assert seen == list(range(len(seen)))


def _no_info_hook(
    seen: list[object],
) -> Callable[
    [type[library_schema.ShelfType], QuerySet[models.Shelf], object],
    QuerySet[models.Shelf],
]:
    """A ``ShelfType.get_queryset`` recording the ``info`` it receives and hiding ``secret``."""

    def hook(
        _cls: type[library_schema.ShelfType],
        queryset: QuerySet[models.Shelf],
        info: object,
    ) -> QuerySet[models.Shelf]:
        seen.append(info)
        return queryset.exclude(topic="secret")

    return hook


@pytest.mark.django_db
def test_a_walked_key_built_without_a_request_hands_its_hook_no_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no ``request=`` there is no actor to read: the walked key's hook receives ``None``.

    The hook still scopes the walk, so the ``secret`` shelf's book is not answered.
    """
    create_users(1)
    _ = _world()
    seen: list[object] = []
    monkeypatch.setattr(library_schema.ShelfType, "get_queryset", classmethod(_no_info_hook(seen)))
    client = _client("staff")

    rows = _post_consumer(client, "consumer-books-without-request", _HOOK_SHAPES["walked-key"])

    assert rows == []
    assert seen == [None]


@pytest.mark.django_db
def test_a_nested_branch_in_an_arm_built_without_a_request_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no ``request=`` a logical arm's nested branch has no request to apply its child set.

    The hook receives ``None``, and the shared request read refuses the branch while the
    consumer's view builds the set.
    """
    create_users(1)
    _ = _world()
    seen: list[object] = []
    monkeypatch.setattr(library_schema.ShelfType, "get_queryset", classmethod(_no_info_hook(seen)))
    client = _client("staff")

    with pytest.raises(ConfigurationError, match=r"requires `info\.context`"):
        _ = _post_consumer(
            client,
            "consumer-books-without-request",
            _HOOK_SHAPES["nested-branch-in-an-or-arm"],
        )
    assert seen == [None]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "viewer", "titles"),
    [
        pytest.param({"shelf__topic": "secret"}, "anonymous", [], id="anonymous-walked-key"),
        pytest.param({"shelf__topic": "secret"}, "staff", ["b-secret"], id="staff-walked-key"),
        pytest.param(
            {"shelf__branch__name": "Vault"},
            "anonymous",
            [],
            id="anonymous-walked-through-a-branch",
        ),
        pytest.param(
            {"shelf__branch__name": "Vault"},
            "staff",
            ["b-vault"],
            id="staff-walked-through-a-branch",
        ),
    ],
)
def test_a_backend_set_reads_the_user_drf_authenticates_not_djangos(
    query: dict[str, str],
    viewer: str,
    titles: list[str],
) -> None:
    """The context holds DRF's ``Request``, so a hook's ``request.user`` runs DRF authentication.

    The view authenticates from a header and only on the first ``request.user`` read, so the
    Django request under DRF's never learns the user: only DRF's ``Request`` names staff.
    """
    create_users(1)
    _ = _world()
    headers = {"X-Actor": "staff_1"} if viewer == "staff" else {}

    with override_settings(ROOT_URLCONF=__name__):
        response = Client().get(
            f"/direct/lazy-actor-books/?{_query_string(query)}",
            headers=headers,
        )

    assert response.status_code == 200, response.content
    answered = sorted(json_str(row, "title") for row in json_list(json_loads(response.content)))
    assert answered == titles


# A key naming no row: a raw head refuses it, its nested twin matches nothing.
_MISSING = 999999

# The answer of an entry point whose form refused the request (status 400).
_REFUSED = "refused"


def _head_world() -> dict[str, int]:
    """Branches, shelves, books and genres each with a row the anonymous viewer cannot see.

    ``ShelfType`` hides ``S-secret`` (topic ``secret``), ``BookType`` hides ``b-repair`` (in
    repair) and ``BranchType`` hides ``Vault`` (city ``restricted``) from anonymous viewers;
    staff see every row. ``BranchFilter.shelves`` declares ``queryset=`` the
    ``permanent collection`` shelves, so ``S-gen`` and ``S-secret`` are outside it for every
    viewer. No row a viewer's root type hides answers a row here, so each raw answer is
    comparable with its ``/graphql/`` twin, whose root runs that hook. Keys are explicit:
    ``Vault``'s equals the visible ``S-gen``'s and ``Home``'s no shelf's, so a copied head's
    key read against its first hop's rows instead of its last hop's answers otherwise.
    """
    home = models.Branch.objects.create(pk=1, name="Home", city="Boston")
    annex = models.Branch.objects.create(pk=2, name="Annex", city="Boston")
    vault = models.Branch.objects.create(pk=21, name="Vault", city="restricted")
    perm = models.Shelf.objects.create(
        pk=20,
        code="S-perm",
        topic="permanent collection",
        branch=home,
    )
    general = models.Shelf.objects.create(pk=21, code="S-gen", topic="general", branch=home)
    secret = models.Shelf.objects.create(pk=22, code="S-secret", topic="secret", branch=home)
    repairs = models.Shelf.objects.create(pk=23, code="S-repairs", topic="general", branch=annex)
    b_perm = models.Book.objects.create(pk=40, title="b-perm", shelf=perm)
    b_gen = models.Book.objects.create(pk=41, title="b-gen", shelf=general)
    _ = models.Book.objects.create(pk=42, title="b-secret", shelf=secret)
    b_repair = models.Book.objects.create(
        pk=43,
        title="b-repair",
        shelf=repairs,
        circulation_status=models.Book.CirculationStatus.REPAIR,
    )
    g_open = models.Genre.objects.create(pk=60, name="G-open")
    g_repair = models.Genre.objects.create(pk=61, name="G-repair")
    g_open.books.add(b_perm, b_gen)
    g_repair.books.add(b_repair)
    return {
        "home": require_instance(home.pk, int),
        "vault": require_instance(vault.pk, int),
        "perm": require_instance(perm.pk, int),
        "general": require_instance(general.pk, int),
        "secret": require_instance(secret.pk, int),
        "b_perm": require_instance(b_perm.pk, int),
        "b_gen": require_instance(b_gen.pk, int),
        "b_repair": require_instance(b_repair.pk, int),
        "g_open": require_instance(g_open.pk, int),
        "missing": _MISSING,
    }


class _HeadRow(NamedTuple):
    """A raw query naming a ``RelatedFilter`` head, its ``/graphql/`` nested twin, the answers.

    An answer is the matched rows' column, or ``_REFUSED`` where the form refuses the key
    (the twin, which cannot name a head, matches nothing there).
    """

    route: str
    query: dict[str, list[str]]
    twin: str
    anonymous: list[str] | str
    staff: list[str] | str


_HEAD_ROWS = {
    "own-forward-head-visible": _HeadRow(
        "books",
        {"shelf": ["{perm}"]},
        '{{ rows: allLibraryBooks(filter: {{shelf: {{code: {{exact: "S-perm"}}}}}}) {{ k: title }} }}',
        ["b-perm"],
        ["b-perm"],
    ),
    "own-forward-head-hidden": _HeadRow(
        "books",
        {"shelf": ["{secret}"]},
        '{{ rows: allLibraryBooks(filter: {{shelf: {{code: {{exact: "S-secret"}}}}}}) {{ k: title }} }}',
        _REFUSED,
        ["b-secret"],
    ),
    "own-forward-head-missing": _HeadRow(
        "books",
        {"shelf": ["{missing}"]},
        '{{ rows: allLibraryBooks(filter: {{shelf: {{code: {{exact: "none"}}}}}}) {{ k: title }} }}',
        _REFUSED,
        _REFUSED,
    ),
    "own-reverse-foreign-key-head-hidden": _HeadRow(
        "shelves",
        {"books": ["{b_repair}"]},
        (
            "{{ rows: allLibraryShelves(filter: {{books: {{ some: "
            '{{title: {{exact: "b-repair"}}}} }}}}) {{ k: code }} }}'
        ),
        _REFUSED,
        ["S-repairs"],
    ),
    "own-scoped-to-many-head-hidden": _HeadRow(
        "branches",
        {"shelves": ["{secret}"]},
        (
            "{{ rows: allLibraryBranches(filter: {{shelves: {{ some: "
            '{{code: {{exact: "S-secret"}}}} }}}}) {{ k: name }} }}'
        ),
        _REFUSED,
        _REFUSED,
    ),
    "own-scoped-to-many-head-out-of-scope": _HeadRow(
        "branches",
        {"shelves": ["{general}"]},
        (
            "{{ rows: allLibraryBranches(filter: {{shelves: {{ some: "
            '{{code: {{exact: "S-gen"}}}} }}}}) {{ k: name }} }}'
        ),
        _REFUSED,
        _REFUSED,
    ),
    "own-reverse-many-to-many-head-hidden": _HeadRow(
        "genres",
        {"books": ["{b_repair}"]},
        (
            "{{ rows: allLibraryGenres(filter: {{books: {{ some: "
            '{{title: {{exact: "b-repair"}}}} }}}}) {{ k: name }} }}'
        ),
        _REFUSED,
        ["G-repair"],
    ),
    "own-many-to-many-head-visible": _HeadRow(
        "books",
        {"genres": ["{g_open}"]},
        (
            "{{ rows: allLibraryBooks(filter: {{genres: {{ some: "
            '{{name: {{exact: "G-open"}}}} }}}}) {{ k: title }} }}'
        ),
        ["b-gen", "b-perm"],
        ["b-gen", "b-perm"],
    ),
    "own-many-to-many-head-missing": _HeadRow(
        "books",
        {"genres": ["{missing}"]},
        (
            "{{ rows: allLibraryBooks(filter: {{genres: {{ some: "
            '{{name: {{exact: "none"}}}} }}}}) {{ k: title }} }}'
        ),
        _REFUSED,
        _REFUSED,
    ),
    "copied-head-visible-through-a-hidden-shelf": _HeadRow(
        "books",
        {"shelf__branch": ["{home}"]},
        (
            '{{ rows: allLibraryBooks(filter: {{shelf: {{branch: {{name: {{exact: "Home"}}}}}}}}) '
            "{{ k: title }} }}"
        ),
        ["b-gen", "b-perm"],
        ["b-gen", "b-perm", "b-secret"],
    ),
    "copied-head-hidden": _HeadRow(
        "books",
        {"shelf__branch": ["{vault}"]},
        (
            '{{ rows: allLibraryBooks(filter: {{shelf: {{branch: {{name: {{exact: "Vault"}}}}}}}}) '
            "{{ k: title }} }}"
        ),
        _REFUSED,
        [],
    ),
    "copied-head-two-hops-down-hidden": _HeadRow(
        "branches",
        {"shelves__books__shelf": ["{secret}"]},
        (
            "{{ rows: allLibraryBranches(filter: {{shelves: {{ some: {{books: {{ some: {{shelf: "
            '{{code: {{exact: "S-secret"}}}}}} }}}} }}}}) {{ k: name }} }}'
        ),
        _REFUSED,
        [],
    ),
    "copied-head-two-hops-down-out-of-scope": _HeadRow(
        "branches",
        {"shelves__books__shelf": ["{general}"]},
        (
            "{{ rows: allLibraryBranches(filter: {{shelves: {{ some: {{books: {{ some: {{shelf: "
            '{{code: {{exact: "S-gen"}}}}}} }}}} }}}}) {{ k: name }} }}'
        ),
        [],
        [],
    ),
    "copied-head-two-hops-down-in-scope": _HeadRow(
        "branches",
        {"shelves__books__shelf": ["{perm}"]},
        (
            "{{ rows: allLibraryBranches(filter: {{shelves: {{ some: {{books: {{ some: {{shelf: "
            '{{code: {{exact: "S-perm"}}}}}} }}}} }}}}) {{ k: name }} }}'
        ),
        ["Home"],
        ["Home"],
    ),
    "to-many-head-reads-its-last-value": _HeadRow(
        "shelves",
        {"books": ["{b_gen}", "{b_perm}"]},
        (
            "{{ rows: allLibraryShelves(filter: {{books: {{ some: "
            '{{title: {{exact: "b-perm"}}}} }}}}) {{ k: code }} }}'
        ),
        ["S-perm"],
        ["S-perm"],
    ),
}

# Every entry point building the package's set outside the GraphQL pipeline.
_ENTRY_POINTS = ("backend", "filter-view", "consumer")


def _head_response(
    client: Client,
    entry: str,
    route: str,
    query: dict[str, list[str]],
) -> "_MonkeyPatchedWSGIResponse":
    data = QueryDict(mutable=True)
    for key, values in query.items():
        data.setlist(key, values)
    with override_settings(ROOT_URLCONF=__name__):
        return client.get(f"/direct/heads/{entry}/{route}/?{data.urlencode()}")


def _head_answer(response: "_MonkeyPatchedWSGIResponse", column: str) -> list[str] | str:
    if response.status_code == 400:
        return _REFUSED
    assert response.status_code == 200, response.content
    return sorted(json_str(row, column) for row in json_list(json_loads(response.content)))


_NOT_A_CHOICE = "Select a valid choice. That choice is not one of the available choices."


def _form_refusal(key: str) -> JSONObject:
    return {"errors": {key: [{"message": _NOT_A_CHOICE, "code": "invalid_choice"}]}}


# The 400 body each entry point refuses a head's key with: DRF's own shape, or the form's
# JSON errors.
_HEAD_REFUSALS: dict[str, Callable[[str], JSONObject]] = {
    "backend": lambda key: {key: [_NOT_A_CHOICE]},
    "filter-view": _form_refusal,
    "consumer": _form_refusal,
}


def _head_refusal(entry: str, query: dict[str, list[str]]) -> JSONObject:
    """The 400 body ``entry`` refuses ``query``'s one head with."""
    (key,) = query
    return _HEAD_REFUSALS[entry](key)


def _formatted(query: dict[str, list[str]], pks: dict[str, int]) -> dict[str, list[str]]:
    return {key: [value.format(**pks) for value in values] for key, values in query.items()}


# Each (shape, viewer) a head row answers, and that viewer's answer.
_HEAD_ANSWERS = [
    (shape, viewer, answer)
    for shape, row in sorted(_HEAD_ROWS.items())
    for viewer, answer in (("anonymous", row.anonymous), ("staff", row.staff))
]


@pytest.mark.django_db
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize(
    ("query", "anonymous"),
    [({"topic": ["secret"]}, []), ({"home": ["Home"], "code": ["S-secret"]}, _REFUSED)],
    ids=["method", "queryset"],
)
def test_a_filter_installed_by_the_constructor_runs_as_each_requests_actor(
    query: dict[str, list[str]],
    anonymous: list[str] | str,
    entry: str,
) -> None:
    """One filter object serves every request, and each reads its own request through a copy."""
    create_users(1)
    _ = _world()

    answers = [
        _head_answer(_head_response(_client(viewer), entry, "installed-shelves", query), "code")
        for viewer in ("staff", "anonymous", "staff")
    ]

    assert answers == [["S-secret"], anonymous, ["S-secret"]]


@pytest.mark.django_db
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize(
    ("shape", "viewer", "expected"),
    [
        pytest.param(shape, viewer, answer, id=f"{shape}-{viewer}")
        for shape, viewer, answer in _HEAD_ANSWERS
        if answer != _REFUSED
    ],
)
def test_a_raw_head_reads_its_relation_as_the_walked_key_does(
    shape: str,
    entry: str,
    viewer: str,
    expected: list[str],
) -> None:
    """A ``RelatedFilter`` head the raw form names matches through the rows its nested twin sees.

    The head walks its path as a relation key: each hop's target ``get_queryset`` for the
    request's actor and each declaration's ``queryset=`` scope it, a copied head's
    intermediate hops included. A to-many head's ``Select`` reads the last value it is sent.
    A key the viewer may not see is
    ``test_a_raw_head_refuses_a_key_its_relation_hides_as_a_missing_one``.
    """
    create_users(1)
    row = _HEAD_ROWS[shape]
    pks = _head_world()
    client = _client(viewer)
    column = _HEAD_SETS[row.route][2]

    response = _head_response(client, entry, row.route, _formatted(row.query, pks))

    assert _head_answer(response, column) == expected
    assert _graphql_names(client, row.twin.format(**pks)) == expected


@pytest.mark.django_db
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize(
    ("shape", "viewer"),
    [
        pytest.param(shape, viewer, id=f"{shape}-{viewer}")
        for shape, viewer, answer in _HEAD_ANSWERS
        if answer == _REFUSED and not shape.endswith("-missing")
    ],
)
def test_a_raw_head_refuses_a_key_its_relation_hides_as_a_missing_one(
    shape: str,
    entry: str,
    viewer: str,
) -> None:
    """A head's key is validated against the visible rows of its relation's target.

    A hidden or out-of-scope row is refused, with the form's own ``invalid_choice`` error
    under the head's key, while its nested twin, which cannot name a head, matches nothing.
    A row both hidden and outside the declaration's ``queryset=`` is held by two guards in
    series: the visible-rows narrowing in ``FilterSet._scope_supplied_heads`` and
    ``RelatedFilter.get_queryset``'s declared scope. A key naming no row is Django's own
    ``ModelChoiceField`` refusal, which no package line decides;
    ``test_a_raw_head_refuses_a_hidden_key_as_a_missing_one`` holds a hidden key's body to a
    missing one's.
    """
    create_users(1)
    row = _HEAD_ROWS[shape]
    pks = _head_world()
    client = _client(viewer)
    query = _formatted(row.query, pks)

    response = _head_response(client, entry, row.route, query)

    assert response.status_code == 400, response.content
    assert json_loads(response.content) == _head_refusal(entry, query), response.content
    assert _graphql_names(client, row.twin.format(**pks)) == []


# (route, head, the hidden row's key, a key naming no row)
_ORACLE_ROWS = {
    "own-forward-head": ("books", "shelf", "secret"),
    "own-reverse-foreign-key-head": ("shelves", "books", "b_repair"),
    "own-reverse-many-to-many-head": ("genres", "books", "b_repair"),
    "copied-head": ("books", "shelf__branch", "vault"),
    "copied-head-two-hops-down": ("branches", "shelves__books__shelf", "secret"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize("shape", sorted(_ORACLE_ROWS))
def test_a_raw_head_refuses_a_hidden_key_as_a_missing_one(shape: str, entry: str) -> None:
    """The anonymous viewer cannot tell a hidden row's key from one naming no row.

    Both are refused with the same body, the form's ``invalid_choice`` for the head.
    """
    create_users(1)
    route, head, hidden = _ORACLE_ROWS[shape]
    pks = _head_world()
    client = _client("anonymous")

    hidden_response = _head_response(client, entry, route, {head: [str(pks[hidden])]})
    missing_response = _head_response(client, entry, route, {head: [str(_MISSING)]})

    assert hidden_response.status_code == 400, hidden_response.content
    assert hidden_response.content == missing_response.content
    assert missing_response.status_code == 400
    assert b"Select a valid choice" in hidden_response.content


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["filter-view", "consumer"])
@pytest.mark.parametrize(
    ("query", "status", "cost"),
    [
        pytest.param({"shelf": ["{perm}"]}, 200, {"ShelfType": 1}, id="visible-head"),
        pytest.param({"shelf": ["{secret}"]}, 400, {"ShelfType": 1}, id="hidden-head"),
        pytest.param({"shelf": [str(_MISSING)]}, 400, {"ShelfType": 1}, id="missing-head"),
        pytest.param({"title": ["b-gen"]}, 200, {}, id="no-head"),
    ],
)
def test_a_form_that_cleans_itself_as_it_is_built_answers_as_a_plain_one(
    monkeypatch: pytest.MonkeyPatch,
    query: dict[str, list[str]],
    status: int,
    cost: dict[str, int],
    entry: str,
) -> None:
    """A ``Meta.form`` whose ``__init__`` calls ``is_valid()`` changes no answer.

    Its clean runs before the set holds the form, and still validates a head against the
    visible rows, each hop's hook running once: the body is the one ``BookFilter``'s own form
    gives, which refuses a hidden key as a missing one.
    """
    create_users(1)
    sent = _formatted(query, _head_world())
    client = _client("anonymous")
    plain = _head_response(client, entry, "books", sent)
    calls = _count_visibility_hooks(monkeypatch)

    response = _head_response(client, entry, "self-cleaning-books", sent)

    assert (response.status_code, dict(calls)) == (status, cost)
    assert (plain.status_code, plain.content) == (status, response.content)


def _count_visibility_hooks(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Count each ``get_queryset`` run of the library types that hide rows, by type."""
    calls: Counter[str] = Counter()

    def count(scope: type[DjangoType]) -> None:
        hook: Callable[..., object] = scope.get_queryset
        name = scope.__name__

        def counting(_cls: type[DjangoType], queryset: QuerySet[Model], info: object) -> object:
            calls[name] += 1
            return hook(queryset, info)

        monkeypatch.setattr(scope, "get_queryset", classmethod(counting))

    for scope in (library_schema.BookType, library_schema.ShelfType, library_schema.BranchType):
        count(scope)
    return calls


# (route, raw query, the hook runs it costs by type)
_RAW_COST_ROWS: dict[str, tuple[str, dict[str, list[str]], dict[str, int]]] = {
    "books-naming-no-head": ("books", {"title": ["b-perm"]}, {}),
    "branches-naming-no-head": ("branches", {"name": ["Home"]}, {}),
    "own-head": ("books", {"shelf": ["{perm}"]}, {"ShelfType": 1}),
    "own-head-and-its-walked-key": (
        "books",
        {"shelf": ["{perm}"], "shelf__code": ["S-perm"]},
        {"ShelfType": 1},
    ),
    "copied-head-two-hops-down": (
        "branches",
        {"shelves__books__shelf": ["{perm}"]},
        {"BookType": 1, "ShelfType": 2},
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize("shape", sorted(_RAW_COST_ROWS))
def test_a_raw_head_runs_each_hops_hook_once_and_an_absent_one_none(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    entry: str,
) -> None:
    """A named head runs each hop's ``get_queryset`` once, for its walk and its choices alike.

    A request naming no head runs none: an absent head is neither walked nor scoped.
    """
    create_users(1)
    route, query, cost = _RAW_COST_ROWS[shape]
    pks = _head_world()
    calls = _count_visibility_hooks(monkeypatch)

    response = _head_response(_client("anonymous"), entry, route, _formatted(query, pks))

    assert response.status_code == 200, response.content
    assert dict(calls) == cost


# (a /graphql/ document, the hook runs it costs by type, the sets it builds by class)
_GRAPHQL_COST_ROWS: dict[str, tuple[str, dict[str, int], dict[str, int]]] = {
    "column": (
        '{ rows: allLibraryBooks(filter: {title: {exact: "b-perm"}}) { k: title } }',
        {"BookType": 1},
        {"BookFilter": 1},
    ),
    "nested-branch": (
        '{ rows: allLibraryBooks(filter: {shelf: {code: {exact: "S-perm"}}}) { k: title } }',
        {"BookType": 1, "ShelfType": 1},
        {"BookFilter": 1, "BranchFilter": 1, "ShelfFilter": 1},
    ),
    # ``BranchFilter.shelf_codes`` walks ``shelves``: its absent-leaf probe builds ``ShelfFilter``.
    "branches-column": (
        '{ rows: allLibraryBranches(filter: {name: {exact: "Home"}}) { k: name } }',
        {"BranchType": 1},
        {"BranchFilter": 1, "ShelfFilter": 1},
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_GRAPHQL_COST_ROWS))
def test_graphql_sets_walk_and_scope_no_head(monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    """A set the GraphQL pipeline builds names no head: no head adds a hook run or a set.

    An absent walked leaf's probe builds its hop's target set once and runs no hook.
    """
    create_users(1)
    document, cost, built = _GRAPHQL_COST_ROWS[shape]
    _ = _head_world()
    calls = _count_visibility_hooks(monkeypatch)
    sets: Counter[str] = Counter()
    original_init = FilterSet.__init__

    def counting_init(
        self: FilterSet,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        sets[type(self).__name__] += 1
        original_init(self, data, queryset, request=request, prefix=prefix)

    monkeypatch.setattr(FilterSet, "__init__", counting_init)

    assert _graphql_names(Client(), document)
    assert dict(calls) == cost
    assert dict(sets) == built


def _null_label_world() -> None:
    """Shelves reaching a visible, a hidden and no branch, forward and over ``alt_branches``.

    ``BranchType`` hides ``Vault`` (city ``restricted``) from anonymous viewers. ``S-home``
    sits on ``Home`` with no alternate branch, ``S-vault`` on ``Vault`` with ``Vault`` its only
    alternate, ``S-annex`` on ``Annex`` with ``Home`` and ``Vault``. Every shelf is visible.
    """
    home = models.Branch.objects.create(name="Home", city="Boston")
    annex = models.Branch.objects.create(name="Annex", city="Boston")
    vault = models.Branch.objects.create(name="Vault", city="restricted")
    _ = models.Shelf.objects.create(code="S-home", topic="general", branch=home)
    s_vault = models.Shelf.objects.create(code="S-vault", topic="general", branch=vault)
    s_annex = models.Shelf.objects.create(code="S-annex", topic="general", branch=annex)
    s_vault.alt_branches.add(vault)
    s_annex.alt_branches.add(home, vault)


class _NullLabelRow(NamedTuple):
    """A ``ShelfFilter`` null-label leaf, the names it is sent, and the shelves each viewer gets."""

    leaf: str
    names: tuple[str, ...]
    anonymous: list[str]
    staff: list[str]


_NULL_LABEL_ROWS = {
    "forward-sentinel": _NullLabelRow("branch_named_or_none", ("null",), ["S-vault"], []),
    "forward-visible-key": _NullLabelRow(
        "branch_named_or_none",
        ("Home",),
        ["S-home"],
        ["S-home"],
    ),
    "forward-hidden-key": _NullLabelRow("branch_named_or_none", ("Vault",), [], ["S-vault"]),
    "to-many-multiple-sentinel": _NullLabelRow(
        "alt_branches_named_or_none",
        ("null",),
        ["S-home", "S-vault"],
        ["S-home"],
    ),
    "to-many-multiple-sentinel-and-visible-key": _NullLabelRow(
        "alt_branches_named_or_none",
        ("null", "Home"),
        ["S-annex", "S-home", "S-vault"],
        ["S-annex", "S-home"],
    ),
    "to-many-multiple-sentinel-and-hidden-key": _NullLabelRow(
        "alt_branches_named_or_none",
        ("null", "Vault"),
        ["S-home", "S-vault"],
        ["S-annex", "S-home", "S-vault"],
    ),
    "to-many-excluded-sentinel": _NullLabelRow(
        "alt_branches_named_not_none",
        ("null",),
        ["S-annex"],
        ["S-annex", "S-vault"],
    ),
    "to-many-excluded-sentinel-and-visible-key": _NullLabelRow(
        "alt_branches_named_not_none",
        ("null", "Home"),
        [],
        ["S-vault"],
    ),
    "to-many-excluded-sentinel-and-hidden-key": _NullLabelRow(
        "alt_branches_named_not_none",
        ("null", "Vault"),
        ["S-annex"],
        [],
    ),
}


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.title() for part in rest)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("viewer", "auth_reads"),
    [("anonymous", 0), ("staff", 1)],
    ids=["anonymous", "staff"],
)
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
@pytest.mark.parametrize("shape", sorted(_NULL_LABEL_ROWS))
def test_a_model_choice_null_label_reads_its_null_value_as_the_visible_relations_null_test(
    shape: str,
    entry: str,
    viewer: str,
    auth_reads: int,
) -> None:
    """A declared model-choice leaf's ``null_value`` is its relation's null test over visible rows.

    django-filter sends the value its ``null_label`` cleans to as ``<relation>=None``, which
    Django builds as ``<relation>__isnull=True``: a shelf whose related branches the request
    may not see matches as one with none, and beside branch names the null test is ORed with
    them (``exclude=True`` negating both), on every raw entry point and over ``/graphql/``,
    each in the statements the same leaf sent only branch names runs.
    """
    create_users(1)
    row = _NULL_LABEL_ROWS[shape]
    _null_label_world()
    client = _client(viewer)
    expected = _seen_by(row, viewer)
    sent = json.dumps(list(row.names) if "branches" in row.leaf else row.names[0])

    with CaptureQueriesContext(connection) as raw:
        response = _head_response(client, entry, "shelves", {row.leaf: list(row.names)})
    with CaptureQueriesContext(connection) as served:
        names = _graphql_names(
            client,
            f"{{ rows: allLibraryShelves(filter: {{{_camel(row.leaf)}: {{exact: {sent}}}}}) "
            "{ k: code } }",
        )

    assert _head_answer(response, "code") == expected
    assert names == expected
    # One shelf statement for the rows, one branch statement validating any branch name the
    # leaf is sent (never one for the null value alone), a session and a user read for staff.
    reads = {
        "library_shelf": 1,
        "library_branch": int(row.names != ("null",)),
        "django_session": auth_reads,
        "auth_user": auth_reads,
    }
    raw_sql = captured_sql(raw)
    served_sql = captured_sql(served)
    assert table_reads(raw_sql, *reads) == reads, raw_sql
    assert table_reads(served_sql, *reads) == reads, served_sql

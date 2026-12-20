"""A class-level ``filter`` override on a walked relation key runs as declared, over visible rows.

A consumer ``Filter`` subclass overriding ``filter`` on a relation key (a to-many key at any
hop count, a to-one key two or more hops away) receives the ``field_name`` it was declared
with, the value its form cleaned and the rows of the set declaring it, exactly as when no
hop is walked; a supplied value runs it once per request (a leaf the request leaves out is
first asked whether it constrains, then applied). The parents it keeps must also reach,
through each hop's visible rows, a visible last-hop row (on a to-many key one its value
names), so a row a target type hides matches nothing. On a to-many key a value naming no row
of the relation's target (an empty or absent choice, instances or a key of another model, a
value the key's own comparison skips or refuses) runs the override as declared over the rows
of the set declaring it, its ``field_name`` an alias of its relation that joins only the
related rows the walk keeps visible (a many-to-many's through rows included; a first
non-null forward key the database enforces joined round its target, so a parent whose
related row is hidden is kept, any other first key joined as Django joins it) and its
``lookup_expr`` the walked lookup: a default it reads (a key, model instances, a queryset,
one instance, a GlobalID, through a crossing ``lookup_expr`` too), a path it continues past
the relation (``__pk__in``, ``__code``, ``__isnull``), ``exclude``, ``conjoined`` and
Django's own refusal answer as unwalked, over visible rows, through every relation a
declared hop crosses and its ``RelatedFilter(queryset=...)``, and under a connection's
count, order and pages; a relation the override's own Python names reads every row, its own
scoping. Each request reaches the leaf over HTTP through ``FilterSet.apply_sync`` /
``apply_async`` or the set's own form. A many-to-many whose through model reaches an endpoint
by a ``ForeignObject`` is refused where a walk under a hiding target correlates a value naming
a row;
that walk's view joins a one-column ``ForeignObject`` key and refuses one of several columns.
One whose key onto the walk's source is declared on a multi-table-inheritance ancestor of the
model declaring the key onto the target is refused only where a walk under a hiding target
correlates or joins its through rows. A declared model-choice filter whose ``queryset`` is a
multi-table ancestor's rows across a key on a column the child declares is refused when its
set publishes unless its own ``get_queryset`` or its set's ``__init__`` gives the rows; the
target's, a descendant's, on a primary key the ancestor's, and a chained key's target rows answer.
A stock ``ModelMultipleChoiceFilter`` on a to-many key compares, at the root and walked, what
django-filter's ``get_filter_predicate`` builds from each cleaned row (its ``to_field_name``
value against the relation's key) on a reverse key, a many-to-many, a self-referential one and
one keyed on a ``to_field``, as a stock ``django_filters.FilterSet`` does. A nested connection
over a through model holding its two keys on different multi-table-inheritance levels, one on
an ancestor of the model declaring the other, pages under the ``lateral`` and ``auto``
strategies as windowed does.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db import models as db_models
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.test.utils import CaptureQueriesContext, isolate_apps
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy
from django_filters import CharFilter, Filter, ModelChoiceFilter, ModelMultipleChoiceFilter
from django_filters import FilterSet as StockFilterSet
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    response_json,
    table_reads,
)
from strategy_schemas import build_strategy_schema, make_django_type
from strawberry import relay
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, GlobalIDFilter, RelatedFilter
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import (
    call_method,
    list_of,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.relations import is_model_class
from tests._idioms import model_tables, respelled_filter, rows_node

_M = TypeVar("_M", bound=Model)
if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = pytest.mark.usefixtures("private_registry")
_CALLS: list[tuple[str, str, str]] = []


_MOUNT = SchemaMount(
    __name__,
    "graphql-key-overrides/",
    async_route="graphql-key-overrides-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _record(field_name: object, value: object, qs: QuerySet[_M]) -> None:
    _CALLS.append((str(field_name), type(value).__name__, qs.model.__name__))


class _PkReader(ModelMultipleChoiceFilter):
    """Reads each chosen row's ``pk``, as a model-choice override may."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs
        pks = [read_attr(row, "pk") for row in list_of(value)]
        return qs.filter(**{f"{self.field_name}__pk__in": pks}).distinct()


class _Recorded(ModelMultipleChoiceFilter):
    """Records its call, then answers as django-filter does."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value)


class _RecordedChoice(ModelChoiceFilter):
    """Records its call, then answers as django-filter's single-choice filter does."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value)


class _RecordedGlobalID(GlobalIDFilter):
    """Records its call, then answers as the package's GlobalID filter does."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value)


class _RecordedText(CharFilter):
    """Records its call, then compares the raw text as django-filter does."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value)


@dataclass(frozen=True)
class _Key:
    """One relation key, the source model holding it and the walks that cross its hops."""

    model: type[Model]
    label: str
    first: str
    first_target: type[Model]
    hidden: Callable[[QuerySet[Model]], QuerySet[Model]]
    hidden_model: type[Model]


_SHELVES = _Key(
    models.Branch,
    "name",
    "shelves",
    models.Shelf,
    lambda rows: rows.exclude(topic="secret"),
    models.Shelf,
)
_GENRES = _Key(
    models.Book,
    "title",
    "genres",
    models.Genre,
    lambda rows: rows.exclude(name="secret"),
    models.Genre,
)
_SHELF_BRANCH = _Key(
    models.Book,
    "title",
    "shelf",
    models.Shelf,
    lambda rows: rows.exclude(topic="secret"),
    models.Shelf,
)
_SHELF_ALT_BRANCHES = _Key(
    models.Book,
    "title",
    "shelf",
    models.Shelf,
    lambda rows: rows.exclude(topic="secret"),
    models.Shelf,
)
_SIGNAGE_SHELVES = _Key(
    models.BranchSignage,
    "code",
    "branch",
    models.VisibleBranch,
    lambda rows: rows.exclude(name="beta"),
    models.VisibleBranch,
)
_FAVORITE_GENRE = _Key(
    models.Patron,
    "name",
    "profile",
    models.PatronProfile,
    lambda rows: rows.exclude(name="secret"),
    models.Genre,
)


@dataclass(frozen=True)
class _Case:
    """A declared override, its form value, the rows each walk answers and each table's statements."""

    key: _Key
    declare: Callable[[], Filter]
    value: Callable[[], object]
    visible: Sequence[str]
    hiding: Sequence[str]
    received: tuple[str, str, str] | None
    reads: Mapping[str, int]


def _pks(model: type[Model], field: str, *names: str) -> list[str]:
    return [str(read_attr(model._default_manager.get(**{field: name}), "pk")) for name in names]


def _shelf_gid(code: str) -> str:
    return str(relay.GlobalID("library.shelf", _pks(models.Shelf, "code", code)[0]))


def _genres() -> QuerySet[models.Genre]:
    return models.Genre.objects.all()


_CASES: dict[str, _Case] = {
    "reverse-fk-pk-reader": _Case(
        _SHELVES,
        lambda: _PkReader(field_name="shelves", queryset=models.Shelf.objects.all()),
        lambda: _pks(models.Shelf, "code", "open", "secret"),
        ["alpha", "beta"],
        ["alpha"],
        ("shelves", "list", "Branch"),
        {"library_branch": 1, "library_shelf": 1},
    ),
    "reverse-fk-super": _Case(
        _SHELVES,
        lambda: _Recorded(field_name="shelves", queryset=models.Shelf.objects.all()),
        lambda: _pks(models.Shelf, "code", "open", "secret"),
        ["alpha", "beta"],
        ["alpha"],
        ("shelves", "list", "Branch"),
        {"library_branch": 1, "library_shelf": 1},
    ),
    "reverse-fk-exclude": _Case(
        _SHELVES,
        lambda: _Recorded(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            exclude=True,
        ),
        lambda: _pks(models.Shelf, "code", "open", "secret"),
        ["delta", "gamma"],
        ["beta", "delta", "gamma"],
        ("shelves", "list", "Branch"),
        {"library_branch": 1, "library_shelf": 1},
    ),
    "reverse-fk-conjoined": _Case(
        _SHELVES,
        lambda: _Recorded(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            conjoined=True,
        ),
        lambda: _pks(models.Shelf, "code", "delta-open", "delta-secret"),
        ["delta"],
        [],
        ("shelves", "list", "Branch"),
        {"library_branch": 1, "library_shelf": 1},
    ),
    "reverse-fk-lazy-field-name": _Case(
        _SHELVES,
        lambda: respelled_filter(
            _PkReader(queryset=models.Shelf.objects.all()),
            field_name=SimpleLazyObject(lambda: "shelves"),
        ),
        lambda: _pks(models.Shelf, "code", "open", "secret"),
        ["alpha", "beta"],
        ["alpha"],
        ("shelves", "list", "Branch"),
        {"library_branch": 1, "library_shelf": 1},
    ),
    "reverse-fk-global-id": _Case(
        _SHELVES,
        lambda: _RecordedGlobalID(field_name="shelves"),
        lambda: _shelf_gid("secret"),
        ["beta"],
        [],
        ("shelves", "str", "Branch"),
        {"library_branch": 1, "library_shelf": 0},
    ),
    "m2m-super": _Case(
        _GENRES,
        lambda: _Recorded(field_name="genres", queryset=_genres()),
        lambda: _pks(models.Genre, "name", "drama", "secret"),
        ["mixed-book", "open-book", "secret-book"],
        ["mixed-book", "open-book"],
        ("genres", "list", "Book"),
        {"library_book": 1, "library_genre": 1},
    ),
    "m2m-conjoined": _Case(
        _GENRES,
        lambda: _Recorded(field_name="genres", queryset=_genres(), conjoined=True),
        lambda: _pks(models.Genre, "name", "drama", "secret"),
        ["mixed-book"],
        [],
        ("genres", "list", "Book"),
        {"library_book": 1, "library_genre": 1},
    ),
    "two-hop-to-many-pk-reader": _Case(
        _SHELVES,
        lambda: _PkReader(field_name="shelves__books", queryset=models.Book.objects.all()),
        lambda: _pks(models.Book, "title", "open-book", "secret-book"),
        ["alpha", "beta"],
        ["alpha"],
        ("shelves__books", "list", "Branch"),
        {"library_branch": 1, "library_book": 1},
    ),
    "two-hop-to-many-conjoined": _Case(
        _SHELVES,
        lambda: _Recorded(
            field_name="shelves__books",
            queryset=models.Book.objects.all(),
            conjoined=True,
        ),
        lambda: _pks(models.Book, "title", "delta-open-book", "delta-secret-book"),
        ["delta"],
        [],
        ("shelves__books", "list", "Branch"),
        {"library_branch": 1, "library_book": 1},
    ),
    "two-hop-to-one-pk-reader": _Case(
        _SHELF_BRANCH,
        lambda: _PkReader(field_name="shelf__branch", queryset=models.Branch.objects.all()),
        lambda: _pks(models.Branch, "name", "alpha", "beta"),
        ["mixed-book", "open-book", "secret-book"],
        ["mixed-book", "open-book"],
        ("shelf__branch", "list", "Book"),
        {"library_book": 1, "library_branch": 1},
    ),
    "two-hop-to-one-shipped": _Case(
        _SHELF_BRANCH,
        lambda: ModelMultipleChoiceFilter(
            field_name="shelf__branch",
            queryset=models.Branch.objects.all(),
        ),
        lambda: _pks(models.Branch, "name", "alpha", "beta"),
        ["mixed-book", "open-book", "secret-book"],
        ["mixed-book", "open-book"],
        None,
        {"library_book": 1, "library_branch": 1},
    ),
    "two-hop-to-one-single-choice": _Case(
        _SHELF_BRANCH,
        lambda: _RecordedChoice(field_name="shelf__branch", queryset=models.Branch.objects.all()),
        lambda: _pks(models.Branch, "name", "beta")[0],
        ["secret-book"],
        [],
        ("shelf__branch", "Branch", "Book"),
        {"library_book": 1, "library_branch": 1},
    ),
    "two-hop-to-field-raw-text": _Case(
        _FAVORITE_GENRE,
        lambda: _RecordedText(field_name="profile__favorite_genre"),
        lambda: "secret",
        ["bob"],
        [],
        ("profile__favorite_genre", "str", "Patron"),
        {"library_patron": 1, "library_genre": 0},
    ),
    "two-hop-to-field-lazy-lookup": _Case(
        _FAVORITE_GENRE,
        lambda: respelled_filter(
            _RecordedText(field_name="profile__favorite_genre"),
            lookup_expr=gettext_lazy("exact"),
        ),
        lambda: "drama",
        ["ann"],
        ["ann"],
        ("profile__favorite_genre", "str", "Patron"),
        {"library_patron": 1, "library_genre": 0},
    ),
}


def _world() -> None:
    alpha = models.Branch.objects.create(name="alpha")
    beta = models.Branch.objects.create(name="beta")
    delta = models.Branch.objects.create(name="delta")
    models.Branch.objects.create(name="gamma")
    open_shelf = models.Shelf.objects.create(branch=alpha, code="open", topic="open")
    secret_shelf = models.Shelf.objects.create(branch=beta, code="secret", topic="secret")
    models.Shelf.objects.create(branch=beta, code="beta-open", topic="open")
    delta_open = models.Shelf.objects.create(branch=delta, code="delta-open", topic="open")
    delta_secret = models.Shelf.objects.create(branch=delta, code="delta-secret", topic="secret")
    open_shelf.alt_branches.add(alpha)
    secret_shelf.alt_branches.add(beta)
    # Signage reaches its branch through the ``VisibleBranch`` proxy, whose manager keeps
    # only branches with a city.
    models.Branch.objects.update(city="here")
    for branch in (alpha, beta, models.Branch.objects.get(name="gamma")):
        models.BranchSignage.objects.create(code=f"s-{branch.name}", branch_id=branch.pk)
    drama = models.Genre.objects.create(name="drama")
    secret = models.Genre.objects.create(name="secret")
    models.Book.objects.create(title="open-book", shelf=open_shelf).genres.add(drama)
    models.Book.objects.create(title="secret-book", shelf=secret_shelf).genres.add(secret)
    models.Book.objects.create(title="mixed-book", shelf=open_shelf).genres.add(drama, secret)
    models.Book.objects.create(title="delta-open-book", shelf=delta_open)
    models.Book.objects.create(title="delta-secret-book", shelf=delta_secret)
    for name, genre in (("ann", drama), ("bob", secret)):
        patron = models.Patron.objects.create(name=name)
        models.PatronProfile.objects.create(patron=patron, favorite_genre=genre)
    models.Patron.objects.create(name="cy")


def _filterset(case: _Case, walk: str) -> type[FilterSet]:
    key = case.key
    attrs: dict[str, object] = {
        "probe": case.declare(),
        "Meta": type("Meta", (), {"model": key.model, "fields": [key.label]}),
    }
    if walk == "related-filter":
        child = type(
            "HopChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": key.first_target, "fields": []})},
        )
        attrs["hop"] = RelatedFilter(child, field_name=key.first)
    filterset = type("KeyOverrides", (FilterSet,), attrs)
    if walk == "hiding":
        rows_node(key.hidden_model, key.hidden)
    else:
        rows_node(key.hidden_model)
    if walk == "related-filter" and key.first_target is not key.hidden_model:
        rows_node(key.first_target)
    return filterset


def _schema(
    filterset: type[FilterSet],
    model: type[Model],
    label: str,
    *,
    transport: str = "sync",
    direct: bool = False,
) -> DjangoSchema:
    filterset.get_filters()
    output = type(
        "KeyRoot",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model, "fields": (label,)})},
    )

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[Model]:
        del root
        queryset = model._default_manager.order_by(label)
        if direct:
            request = require_instance(read_attr(info.context, "request"), HttpRequest)
            return filterset(data=json_object(where), queryset=queryset, request=request).qs
        return filterset.apply_sync(where, queryset, info)

    async def resolve_async_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> list[Model]:
        del root
        queryset = await filterset.apply_async(where, model._default_manager.order_by(label), info)
        return await sync_to_async(list)(queryset)

    @strawberry.type
    class Query:
        rows: QuerySet[Model] | Awaitable[list[Model]] = strawberry.field(
            resolver=resolve_async_rows if transport == "async" else resolve_rows,
            graphql_type=list[output],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


async def _async_post(document: str, variables: JSONObject) -> JSONObject:
    response = await AsyncTestClient().query(
        document,
        variables,
        url="/graphql-key-overrides-async/",
        assert_no_errors=False,
    )
    assert response.response.status_code == 200
    return response_json(response.response)


def _post(
    schema: DjangoSchema,
    label: str,
    variables: JSONObject,
    *,
    transport: str = "sync",
) -> JSONObject:
    document = f"query($where: JSON!) {{ rows(where: $where) {{ name: {label} }} }}"
    with _MOUNT.serving(schema):
        if transport == "async":
            return asyncio.run(_async_post(document, variables))
        return graphql_payload(document, variables=variables, url="/graphql-key-overrides/")


def _received(case: _Case) -> list[tuple[str, str, str]]:
    """The one call a consumer override records; a shipped filter records none."""
    return [] if case.received is None else [case.received]


def _rows(names: Sequence[str]) -> JSONObject:
    return {"data": {"rows": [{"name": name} for name in names]}}


def _visible_rows(case: _Case) -> Sequence[str]:
    return case.visible


def _hiding_rows(case: _Case) -> Sequence[str]:
    return case.hiding


#: ``(walk, the rows a _CASES row answers on it)``: unwalked and through a ``RelatedFilter``
#: hop its ``visible`` rows, under a type hiding the named row its ``hiding`` rows.
_UNWALKED = pytest.param("unwalked", _visible_rows, id="unwalked")
_RELATED_FILTER = pytest.param("related-filter", _visible_rows, id="related-filter")
_HIDING = pytest.param("hiding", _hiding_rows, id="hiding")


@pytest.mark.django_db
@pytest.mark.parametrize(("walk", "rows_of"), [_UNWALKED, _RELATED_FILTER, _HIDING])
@pytest.mark.parametrize("direct", [False, True], ids=["apply-sync", "form"])
@pytest.mark.parametrize("name", list(_CASES))
def test_a_key_override_runs_once_as_declared_and_matches_only_visible_named_rows(
    name: str,
    walk: str,
    rows_of: Callable[[_Case], Sequence[str]],
    *,
    direct: bool,
) -> None:
    """The override answers its unwalked rows, minus a parent reaching only a hidden named row.

    A shipped filter on the two-hop forward key, which keeps comparing the stored key, answers
    the same rows.
    """
    _world()
    case = _CASES[name]
    schema = _schema(_filterset(case, walk), case.key.model, case.key.label, direct=direct)
    variables: JSONObject = {"where": {"probe": case.value()}}
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, case.key.label, variables)
    assert payload == _rows(rows_of(case)), payload
    assert _received(case) == _CALLS
    sql = captured_sql(queries)
    assert table_reads(sql, *case.reads) == case.reads, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("walk", "rows_of"), [_UNWALKED, _HIDING])
@pytest.mark.parametrize(
    "name",
    [
        "reverse-fk-pk-reader",
        "reverse-fk-conjoined",
        "two-hop-to-one-pk-reader",
        "two-hop-to-field-raw-text",
    ],
)
def test_an_async_key_override_runs_once_as_declared_and_matches_only_visible_named_rows(
    name: str,
    walk: str,
    rows_of: Callable[[_Case], Sequence[str]],
) -> None:
    """``apply_async`` answers as ``apply_sync`` does, the override called once."""
    _world()
    case = _CASES[name]
    schema = _schema(_filterset(case, walk), case.key.model, case.key.label, transport="async")
    variables: JSONObject = {"where": {"probe": case.value()}}
    _CALLS.clear()
    payload = _post(schema, case.key.label, variables, transport="async")
    assert payload == _rows(rows_of(case)), payload
    assert _received(case) == _CALLS


#: ``(spelling, value, walk) -> (rows, the call recorded)`` for a child set's override on
#: ``Shelf.books``: a value naming books runs as declared; an empty choice the override
#: reads as the hidden ``secret-book`` names no book and runs as declared with its relation
#: joined to the visible books. The flat copy walks the declared ``shelves`` hop on every
#: walk.
_CHILD_ANSWERS: dict[tuple[str, str, str], tuple[list[str], tuple[str, str, str]]] = {
    ("nested", "named", "unwalked"): (["alpha", "beta"], ("books", "list", "Shelf")),
    ("nested", "named", "hiding"): (["alpha"], ("books", "list", "Shelf")),
    ("flat", "named", "unwalked"): (["alpha", "beta"], ("shelves__books", "list", "Branch")),
    ("flat", "named", "hiding"): (["alpha"], ("shelves__books", "list", "Branch")),
    ("projected", "named", "unwalked"): (["alpha", "beta"], ("books", "list", "Shelf")),
    ("projected", "named", "hiding"): (["alpha"], ("books", "list", "Shelf")),
    ("nested", "hidden-default", "unwalked"): (["beta"], ("books", "QuerySet", "Shelf")),
    ("nested", "hidden-default", "hiding"): ([], ("books_visible", "QuerySet", "Shelf")),
    ("flat", "hidden-default", "unwalked"): (["beta"], ("books_visible", "QuerySet", "Branch")),
    ("flat", "hidden-default", "hiding"): ([], ("books_visible", "QuerySet", "Branch")),
    ("projected", "hidden-default", "unwalked"): (["beta"], ("books", "QuerySet", "Shelf")),
    ("projected", "hidden-default", "hiding"): ([], ("books_visible", "QuerySet", "Shelf")),
}


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["named", "hidden-default"])
@pytest.mark.parametrize("spelling", ["nested", "flat", "projected"])
@pytest.mark.parametrize("walk", ["unwalked", "hiding"])
def test_a_key_override_on_a_related_filter_child_runs_as_its_child_declares_it(
    walk: str,
    spelling: str,
    value: str,
) -> None:
    """The child's override runs once as its set declares it, or as its flat copy on the parent is.

    Nested, or projected (a child set with its own ``__init__``), it runs over the child
    set's rows; spelled flat, the parent's copy of it runs over the parent's rows with the
    path the copy carries there. Either way a parent reaching only a hidden named book
    matches nothing, and a value naming no book runs over the visible books.
    """
    _world()

    class ShelfChild(FilterSet):
        probe = (
            _PkReader(field_name="books", queryset=models.Book.objects.all())
            if value == "named"
            else _DefaultChoices(
                field_name="books",
                queryset=models.Book.objects.all(),
                default=(models.Book, "title", "secret-book"),
            )
        )

        class Meta:
            model = models.Shelf
            fields = ["code"]

    child: type[FilterSet] = ShelfChild
    if spelling == "projected":

        class OwnedShelf(ShelfChild):
            @override
            def __init__(
                self,
                data: Mapping[str, object] | None = None,
                queryset: QuerySet[Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = OwnedShelf

    class BranchParent(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = ["name"]

    rows_node(models.Shelf)
    rows_node(
        models.Book,
        (lambda rows: rows.exclude(title="secret-book")) if walk == "hiding" else None,
    )
    schema = _schema(BranchParent, models.Branch, "name")
    named = _pks(models.Book, "title", "open-book", "secret-book") if value == "named" else []
    where: JSONObject = (
        {"shelves": {"probe": named}} if spelling == "nested" else {"shelves__probe": named}
    )
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, "name", {"where": where})
    rows, received = _CHILD_ANSWERS[spelling, value, walk]
    assert payload == _rows(rows), payload
    assert [received] == _CALLS
    # A named value's choices are read while the form cleans; an empty one's default row is
    # read when the override runs. Then the root query.
    sql = captured_sql(queries)
    assert table_reads(sql, "library_book", "library_branch", "library_shelf") == {
        "library_book": 1,
        "library_branch": 1,
        "library_shelf": 0,
    }, sql


class _DefaultChoice(ModelChoiceFilter):
    """Reads an empty choice as the key of its ``default`` row, as a consumer default may."""

    def __init__(
        self,
        *,
        field_name: str,
        queryset: QuerySet[Model],
        default: tuple[type[Model], str, str],
    ) -> None:
        super().__init__(field_name=field_name, queryset=queryset)
        self.default = default

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if value is None:
            value = _default_pk(self.default)
        return super().filter(qs, value)


class _DefaultChoices(ModelMultipleChoiceFilter):
    """Reads an empty or absent selection as its ``default`` row's key, as a consumer may."""

    def __init__(
        self,
        *,
        field_name: str,
        queryset: QuerySet[Model],
        default: tuple[type[Model], str, str],
    ) -> None:
        super().__init__(field_name=field_name, queryset=queryset)
        self.default = default

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value or [_default_pk(self.default)])


class _RawPkGlobalID(GlobalIDFilter):
    """Also reads a bare primary key, which the GlobalID comparison refuses."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if isinstance(value, str) and value.isdigit():
            return qs.filter(**{str(self.field_name): int(value)}).distinct()
        return super().filter(qs, value)


class _TolerantGlobalID(GlobalIDFilter):
    """Answers no row for an id the GlobalID comparison refuses."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        try:
            return super().filter(qs, value)
        except GraphQLError:
            return qs.none()


class _CodeText(CharFilter):
    """Reads its text as a shelf code, which the key column's comparison refuses."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs
        return qs.filter(**{f"{self.field_name}__code": value}).distinct()


class _BookPicker(ModelMultipleChoiceFilter):
    """Picks books on a shelves key: its instances are not rows of the relation's target."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs
        return qs.filter(**{f"{self.field_name}__books__in": list_of(value)}).distinct()


def _default_pk(default: tuple[type[Model], str, str]) -> object:
    model, field, name = default
    return read_attr(model._default_manager.get(**{field: name}), "pk")


def _default_rows(default: tuple[type[Model], str, str], *more: str) -> QuerySet[Model]:
    model, field, name = default
    return model._default_manager.filter(**{f"{field}__in": [name, *more]}).order_by("pk")


class _InstanceDefaults(ModelMultipleChoiceFilter):
    """Reads an empty or absent selection as its ``default`` rows, model instances."""

    def __init__(
        self,
        *,
        field_name: str,
        queryset: QuerySet[Model],
        default: tuple[type[Model], str, str],
        more: tuple[str, ...] = (),
        exclude: bool = False,
        conjoined: bool = False,
        lookup_expr: str = "exact",
    ) -> None:
        super().__init__(
            field_name=field_name,
            queryset=queryset,
            exclude=exclude,
            conjoined=conjoined,
            lookup_expr=lookup_expr,
        )
        self.default = default
        self.more = more

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value or list(_default_rows(self.default, *self.more)))


class _PkDefaults(_InstanceDefaults):
    """Reads an empty or absent selection as its ``default`` rows' keys."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        pks = [read_attr(row, "pk") for row in _default_rows(self.default, *self.more)]
        return ModelMultipleChoiceFilter.filter(self, qs, value or pks)


class _QuerySetDefault(_InstanceDefaults):
    """Reads an empty selection as a queryset of its ``default`` rows."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return ModelMultipleChoiceFilter.filter(self, qs, value or _default_rows(self.default))


class _PkInDefault(_InstanceDefaults):
    """Compares its rows' keys past the relation, ``<field_name>__pk__in``, a default for none."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        rows = list_of(value) or list(_default_rows(self.default))
        pks = [read_attr(row, "pk") for row in rows]
        return qs.filter(**{f"{self.field_name}__pk__in": pks}).distinct()


class _DistinctWhenEmpty(ModelMultipleChoiceFilter):
    """Constrains nothing for an empty selection, returning a new queryset as it does so."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs.distinct()
        return super().filter(qs, value)


class _NoneRelatedWhenEmpty(ModelMultipleChoiceFilter):
    """Reads an empty selection as "no related row", ``<field_name>__isnull=True``."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs.filter(**{f"{self.field_name}__isnull": True}).distinct()
        return super().filter(qs, value)


class _NamesItsRelation(_InstanceDefaults):
    """Names ``shelves`` in its own Python, not through ``field_name``: its own scoping."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        rows = list_of(value) or list(_default_rows(self.default))
        return qs.filter(shelves__in=rows).distinct()


class _InstanceDefault(ModelChoiceFilter):
    """Reads an empty choice as its ``default`` row, one model instance."""

    def __init__(
        self,
        *,
        field_name: str,
        queryset: QuerySet[Model],
        default: tuple[type[Model], str, str],
    ) -> None:
        super().__init__(field_name=field_name, queryset=queryset)
        self.default = default

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value or _default_rows(self.default).get())


class _GlobalIDDefault(GlobalIDFilter):
    """Reads an empty id as the GlobalID of its ``default`` shelf, as a consumer default may."""

    def __init__(self, *, field_name: str, node_id: Callable[[], str]) -> None:
        super().__init__(field_name=field_name)
        self.node_id = node_id

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        return super().filter(qs, value or str(relay.GlobalID("library.shelf", self.node_id())))


#: The value a request leaves out of its input.
_ABSENT = object()


@dataclass(frozen=True)
class _Unnamed:
    """An override whose value names no row of the relation's target, and the parent's answer.

    ``walked`` is what the walked leaf answers (its rows, or the error Django raises for its
    value), as unwalked over the visible related rows; ``received`` / ``walked_received`` are
    the calls it records unwalked and walked (walked, its ``field_name`` is the alias of its
    relation, ``<relation>_visible``). A request runs one statement per call when the
    override reads its default row (``reads``) and ``cleans`` for its form's choices, each on
    the table ``_UNNAMED_READ_TABLE`` names, and one root statement on the key's model
    unless the leaf raises or, ``runs_root=False``, answers no row by an empty queryset.
    """

    key: _Key
    declare: Callable[[], Filter]
    value: Callable[[], object]
    unwalked: Sequence[str] | str
    walked: Sequence[str] | str
    hiding: Sequence[str] | str
    received: tuple[str, str, str]
    walked_received: tuple[str, str, str]
    reads: int = 1
    cleans: int = 0
    runs_root: bool = True


_SHELF = (models.Shelf, "code", "open")
_HIDDEN_SHELF = (models.Shelf, "code", "secret")
_DRAMA = (models.Genre, "name", "drama")
_HIDDEN_GENRE = (models.Genre, "name", "secret")
_HIDDEN_BOOK = (models.Book, "title", "secret-book")
_DELTA_SHELF = (models.Shelf, "code", "delta-open")
_ALT_BETA = (models.Branch, "name", "beta")
#: Django's refusal of a book compared on the shelves relation, walked as unwalked.
_NOT_A_SHELF = 'Cannot query "open-book": Must be "Shelf" instance.'
_UNNAMED: dict[str, _Unnamed] = {
    "single-null-visible": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoice(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_SHELF,
        ),
        lambda: None,
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "NoneType", "Branch"),
        ("shelves_visible", "NoneType", "Branch"),
    ),
    "single-null-hidden": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoice(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        lambda: None,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "NoneType", "Branch"),
        ("shelves_visible", "NoneType", "Branch"),
    ),
    "multi-empty-visible": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoices(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_SHELF,
        ),
        list,
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "multi-empty-hidden": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoices(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "multi-absent-visible": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoices(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_SHELF,
        ),
        lambda: _ABSENT,
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "multi-absent-hidden": _Unnamed(
        _SHELVES,
        lambda: _DefaultChoices(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        lambda: _ABSENT,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "m2m-empty-visible": _Unnamed(
        _GENRES,
        lambda: _DefaultChoices(field_name="genres", queryset=_genres(), default=_DRAMA),
        list,
        ["mixed-book", "open-book"],
        ["mixed-book", "open-book"],
        ["mixed-book", "open-book"],
        ("genres", "QuerySet", "Book"),
        ("genres_visible", "QuerySet", "Book"),
    ),
    "m2m-empty-hidden": _Unnamed(
        _GENRES,
        lambda: _DefaultChoices(field_name="genres", queryset=_genres(), default=_HIDDEN_GENRE),
        list,
        ["mixed-book", "secret-book"],
        ["mixed-book", "secret-book"],
        [],
        ("genres", "QuerySet", "Book"),
        ("genres_visible", "QuerySet", "Book"),
    ),
    "instances-of-another-model": _Unnamed(
        _SHELVES,
        lambda: _BookPicker(field_name="shelves", queryset=models.Book.objects.all()),
        lambda: _pks(models.Book, "title", "open-book"),
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "list", "Branch"),
        ("shelves_visible", "list", "Branch"),
        reads=0,
        cleans=1,
    ),
    "raw-pk-the-global-id-refuses": _Unnamed(
        _SHELVES,
        lambda: _RawPkGlobalID(field_name="shelves"),
        lambda: _pks(models.Shelf, "code", "open")[0],
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
    ),
    "hidden-raw-pk-the-global-id-refuses": _Unnamed(
        _SHELVES,
        lambda: _RawPkGlobalID(field_name="shelves"),
        lambda: _pks(models.Shelf, "code", "secret")[0],
        ["beta"],
        ["beta"],
        [],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
    ),
    "malformed-id-a-tolerant-override-reads": _Unnamed(
        _SHELVES,
        lambda: _TolerantGlobalID(field_name="shelves"),
        lambda: "garbage",
        [],
        [],
        [],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
        runs_root=False,
    ),
    "mistyped-id-a-tolerant-override-reads": _Unnamed(
        _SHELVES,
        lambda: _TolerantGlobalID(field_name="shelves"),
        lambda: str(relay.GlobalID("library.book", _pks(models.Shelf, "code", "open")[0])),
        [],
        [],
        [],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
        runs_root=False,
    ),
    "text-the-key-column-refuses": _Unnamed(
        _SHELVES,
        lambda: _CodeText(field_name="shelves"),
        lambda: "open",
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
    ),
    "instances-default-visible": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_SHELF,
        ),
        list,
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "instances-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "lazy-field-name-pk-in-default-hidden": _Unnamed(
        _SHELVES,
        lambda: respelled_filter(
            _PkInDefault(
                field_name="shelves",
                queryset=models.Shelf.objects.all(),
                default=_HIDDEN_SHELF,
            ),
            field_name=SimpleLazyObject(lambda: "shelves"),
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "queryset-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _QuerySetDefault(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "instance-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefault(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        lambda: None,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "NoneType", "Branch"),
        ("shelves_visible", "NoneType", "Branch"),
    ),
    "pk-in-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _PkInDefault(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "hidden-text-the-key-column-refuses": _Unnamed(
        _SHELVES,
        lambda: _CodeText(field_name="shelves"),
        lambda: "secret",
        ["beta"],
        ["beta"],
        [],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
        reads=0,
    ),
    "exclude-instances-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
            exclude=True,
        ),
        list,
        ["alpha", "delta", "gamma"],
        ["alpha", "delta", "gamma"],
        [
            "alpha",
            "beta",
            "delta",
            "gamma",
        ],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "conjoined-instances-default-hidden-member": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_DELTA_SHELF,
            more=("delta-secret",),
            conjoined=True,
        ),
        list,
        ["delta"],
        ["delta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "m2m-instances-default-hidden": _Unnamed(
        _GENRES,
        lambda: _InstanceDefaults(
            field_name="genres",
            queryset=_genres(),
            default=_HIDDEN_GENRE,
        ),
        list,
        ["mixed-book", "secret-book"],
        ["mixed-book", "secret-book"],
        [],
        ("genres", "QuerySet", "Book"),
        ("genres_visible", "QuerySet", "Book"),
    ),
    "two-hop-instances-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves__books",
            queryset=models.Book.objects.all(),
            default=_HIDDEN_BOOK,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves__books", "QuerySet", "Branch"),
        ("books_visible", "QuerySet", "Branch"),
    ),
    "global-id-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _GlobalIDDefault(
            field_name="shelves",
            node_id=lambda: str(_default_pk(_HIDDEN_SHELF)),
        ),
        lambda: "",
        ["beta"],
        ["beta"],
        [],
        ("shelves", "str", "Branch"),
        ("shelves_visible", "str", "Branch"),
    ),
    "empty-the-override-skips-by-a-new-queryset": _Unnamed(
        _SHELVES,
        lambda: _DistinctWhenEmpty(field_name="shelves", queryset=models.Shelf.objects.all()),
        list,
        [
            "alpha",
            "beta",
            "delta",
            "gamma",
        ],
        [
            "alpha",
            "beta",
            "delta",
            "gamma",
        ],
        [
            "alpha",
            "beta",
            "delta",
            "gamma",
        ],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
        reads=0,
    ),
    "crossing-lookup-pk-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _PkDefaults(
            field_name="shelves",
            lookup_expr="books",
            queryset=models.Book.objects.all(),
            default=_HIDDEN_BOOK,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("books_visible", "QuerySet", "Branch"),
    ),
    "crossing-lookup-instances-default-visible": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            lookup_expr="books",
            queryset=models.Book.objects.all(),
            default=(models.Book, "title", "open-book"),
        ),
        list,
        ["alpha"],
        ["alpha"],
        ["alpha"],
        ("shelves", "QuerySet", "Branch"),
        ("books_visible", "QuerySet", "Branch"),
    ),
    "crossing-lookup-instances-default-hidden": _Unnamed(
        _SHELVES,
        lambda: _InstanceDefaults(
            field_name="shelves",
            lookup_expr="books",
            queryset=models.Book.objects.all(),
            default=_HIDDEN_BOOK,
        ),
        list,
        ["beta"],
        ["beta"],
        [],
        ("shelves", "QuerySet", "Branch"),
        ("books_visible", "QuerySet", "Branch"),
    ),
    "m2m-no-related-row-when-empty": _Unnamed(
        _GENRES,
        lambda: _NoneRelatedWhenEmpty(field_name="genres", queryset=_genres()),
        list,
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book", "secret-book"],
        ("genres", "QuerySet", "Book"),
        ("genres_visible", "QuerySet", "Book"),
        reads=0,
    ),
    "forward-then-m2m-no-related-row-when-empty": _Unnamed(
        _SHELF_ALT_BRANCHES,
        lambda: _NoneRelatedWhenEmpty(
            field_name="shelf__alt_branches",
            queryset=models.Branch.objects.all(),
        ),
        list,
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book", "secret-book"],
        ("shelf__alt_branches", "QuerySet", "Book"),
        ("alt_branches_visible", "QuerySet", "Book"),
        reads=0,
    ),
    "proxy-then-to-many-no-related-row-when-empty": _Unnamed(
        _SIGNAGE_SHELVES,
        lambda: _NoneRelatedWhenEmpty(
            field_name="branch__shelves",
            queryset=models.Shelf.objects.all(),
        ),
        list,
        ["s-gamma"],
        ["s-gamma"],
        ["s-beta", "s-gamma"],
        ("branch__shelves", "QuerySet", "BranchSignage"),
        ("shelves_visible", "QuerySet", "BranchSignage"),
        reads=0,
    ),
    "forward-then-m2m-no-related-row-when-absent": _Unnamed(
        _SHELF_ALT_BRANCHES,
        lambda: _NoneRelatedWhenEmpty(
            field_name="shelf__alt_branches",
            queryset=models.Branch.objects.all(),
        ),
        lambda: _ABSENT,
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book"],
        ["delta-open-book", "delta-secret-book", "secret-book"],
        ("shelf__alt_branches", "QuerySet", "Book"),
        ("alt_branches_visible", "QuerySet", "Book"),
        reads=0,
    ),
    "forward-then-m2m-instances-default-hidden": _Unnamed(
        _SHELF_ALT_BRANCHES,
        lambda: _InstanceDefaults(
            field_name="shelf__alt_branches",
            queryset=models.Branch.objects.all(),
            default=_ALT_BETA,
        ),
        list,
        ["secret-book"],
        ["secret-book"],
        [],
        ("shelf__alt_branches", "QuerySet", "Book"),
        ("alt_branches_visible", "QuerySet", "Book"),
    ),
    "forward-then-m2m-pk-in-default-hidden": _Unnamed(
        _SHELF_ALT_BRANCHES,
        lambda: _PkInDefault(
            field_name="shelf__alt_branches",
            queryset=models.Branch.objects.all(),
            default=_ALT_BETA,
        ),
        list,
        ["secret-book"],
        ["secret-book"],
        [],
        ("shelf__alt_branches", "QuerySet", "Book"),
        ("alt_branches_visible", "QuerySet", "Book"),
    ),
    "reverse-fk-no-related-row-when-empty": _Unnamed(
        _SHELVES,
        lambda: _NoneRelatedWhenEmpty(field_name="shelves", queryset=models.Shelf.objects.all()),
        list,
        ["gamma"],
        ["gamma"],
        ["gamma"],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
        reads=0,
    ),
    "a-relation-its-own-python-names-reads-every-row": _Unnamed(
        _SHELVES,
        lambda: _NamesItsRelation(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_HIDDEN_SHELF,
        ),
        list,
        ["beta"],
        ["beta"],
        ["beta"],
        ("shelves", "QuerySet", "Branch"),
        ("shelves_visible", "QuerySet", "Branch"),
    ),
    "a-key-of-another-model": _Unnamed(
        _SHELVES,
        lambda: _Recorded(field_name="shelves", queryset=models.Book.objects.all()),
        lambda: _pks(models.Book, "title", "open-book"),
        _NOT_A_SHELF,
        _NOT_A_SHELF,
        _NOT_A_SHELF,
        ("shelves", "list", "Branch"),
        ("shelves_visible", "list", "Branch"),
        reads=0,
        cleans=1,
    ),
}


#: The table each ``_UNNAMED`` override's default-row and choice reads run on; one it never
#: reads (no default row, no form choices) names its relation's target, read zero times.
_UNNAMED_READ_TABLE: dict[str, str] = {
    "single-null-visible": "library_shelf",
    "single-null-hidden": "library_shelf",
    "multi-empty-visible": "library_shelf",
    "multi-empty-hidden": "library_shelf",
    "multi-absent-visible": "library_shelf",
    "multi-absent-hidden": "library_shelf",
    "m2m-empty-visible": "library_genre",
    "m2m-empty-hidden": "library_genre",
    "instances-of-another-model": "library_book",
    "raw-pk-the-global-id-refuses": "library_shelf",
    "hidden-raw-pk-the-global-id-refuses": "library_shelf",
    "malformed-id-a-tolerant-override-reads": "library_shelf",
    "mistyped-id-a-tolerant-override-reads": "library_shelf",
    "text-the-key-column-refuses": "library_shelf",
    "instances-default-visible": "library_shelf",
    "instances-default-hidden": "library_shelf",
    "lazy-field-name-pk-in-default-hidden": "library_shelf",
    "queryset-default-hidden": "library_shelf",
    "instance-default-hidden": "library_shelf",
    "pk-in-default-hidden": "library_shelf",
    "hidden-text-the-key-column-refuses": "library_shelf",
    "exclude-instances-default-hidden": "library_shelf",
    "conjoined-instances-default-hidden-member": "library_shelf",
    "m2m-instances-default-hidden": "library_genre",
    "two-hop-instances-default-hidden": "library_book",
    "global-id-default-hidden": "library_shelf",
    "empty-the-override-skips-by-a-new-queryset": "library_shelf",
    "crossing-lookup-pk-default-hidden": "library_book",
    "crossing-lookup-instances-default-visible": "library_book",
    "crossing-lookup-instances-default-hidden": "library_book",
    "m2m-no-related-row-when-empty": "library_genre",
    "forward-then-m2m-no-related-row-when-empty": "library_branch",
    "proxy-then-to-many-no-related-row-when-empty": "library_shelf",
    "forward-then-m2m-no-related-row-when-absent": "library_branch",
    "forward-then-m2m-instances-default-hidden": "library_branch",
    "forward-then-m2m-pk-in-default-hidden": "library_branch",
    "reverse-fk-no-related-row-when-empty": "library_shelf",
    "a-relation-its-own-python-names-reads-every-row": "library_shelf",
    "a-key-of-another-model": "library_book",
}


def _unnamed_case(shape: _Unnamed) -> _Case:
    return _Case(shape.key, shape.declare, shape.value, [], [], None, {})


def _answer(payload: JSONObject) -> Sequence[str] | str:
    errors = payload.get("errors")
    if errors:
        return str(json_at(payload, "errors", 0, "message"))
    return [str(json_at(row, "name")) for row in json_list(payload, "data", "rows")]


def _refusal(message: str) -> JSONObject:
    """The envelope a refused ``rows`` field answers: its own message, located and pathed."""
    return {
        "data": None,
        "errors": [
            {"message": message, "locations": [{"line": 1, "column": 24}], "path": ["rows"]},
        ],
    }


def _unwalked_answer(shape: _Unnamed) -> Sequence[str] | str:
    return shape.unwalked


def _walked_answer(shape: _Unnamed) -> Sequence[str] | str:
    return shape.walked


def _hiding_answer(shape: _Unnamed) -> Sequence[str] | str:
    return shape.hiding


def _unwalked_call(shape: _Unnamed) -> tuple[str, str, str]:
    return shape.received


def _walked_call(shape: _Unnamed) -> tuple[str, str, str]:
    return shape.walked_received


#: ``(walk, the answer an _UNNAMED row gives on it, the call it records, whether it walks)``.
_UNNAMED_UNWALKED = pytest.param(
    "unwalked",
    _unwalked_answer,
    _unwalked_call,
    False,
    id="unwalked",
)
_UNNAMED_RELATED_FILTER = pytest.param(
    "related-filter",
    _walked_answer,
    _walked_call,
    True,
    id="related-filter",
)
_UNNAMED_HIDING = pytest.param("hiding", _hiding_answer, _walked_call, True, id="hiding")


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "walk",
        "answer_of",
        "call_of",
        "walked",
    ),
    [_UNNAMED_UNWALKED, _UNNAMED_RELATED_FILTER, _UNNAMED_HIDING],
)
@pytest.mark.parametrize("direct", [False, True], ids=["apply-sync", "form"])
@pytest.mark.parametrize("name", list(_UNNAMED))
def test_a_key_override_whose_value_names_no_row_runs_over_the_visible_related_rows(
    name: str,
    walk: str,
    answer_of: Callable[[_Unnamed], Sequence[str] | str],
    call_of: Callable[[_Unnamed], tuple[str, str, str]],
    *,
    walked: bool,
    direct: bool,
) -> None:
    """A value naming no row of the target runs as declared through the visible related rows.

    An empty or absent choice the override reads as a default, or instances or a key of
    another model, name no row of the relation's target: walked, the override runs over its
    own set's rows with its relation joined only to the visible related rows, so a visible
    default answers its parents as unwalked, a hidden one matches nothing, and a value
    Django refuses raises Django's own error.
    """
    _world()
    shape = _UNNAMED[name]
    schema = _schema(
        _filterset(_unnamed_case(shape), walk),
        shape.key.model,
        shape.key.label,
        direct=direct,
    )
    value = shape.value()
    where: JSONObject = {} if value is _ABSENT else {"probe": value}
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, shape.key.label, {"where": where})
    answer = answer_of(shape)
    assert _answer(payload) == answer, payload
    # A walked leaf the request leaves out is asked first whether it constrains
    # (``FilterSet._absent_leaf_applies``), then applied; ``apply_sync`` reads a ``null``
    # as left out.
    absent = value is _ABSENT or (value is None and not direct)
    assert [call_of(shape)] * (1 + int(absent and walked)) == _CALLS
    root_table, read_table = shape.key.model._meta.db_table, _UNNAMED_READ_TABLE[name]
    sql = captured_sql(queries)
    assert table_reads(sql, root_table, read_table) == {
        root_table: int(shape.runs_root and not isinstance(answer, str)),
        read_table: shape.reads * len(_CALLS) + shape.cleans,
    }, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "walk",
        "answer_of",
        "call_of",
        "walked",
    ),
    [_UNNAMED_UNWALKED, _UNNAMED_HIDING],
)
@pytest.mark.parametrize(
    "name",
    [
        "single-null-hidden",
        "multi-absent-hidden",
        "multi-empty-visible",
        "hidden-raw-pk-the-global-id-refuses",
        "malformed-id-a-tolerant-override-reads",
        "mistyped-id-a-tolerant-override-reads",
        "instances-default-hidden",
        "queryset-default-hidden",
        "exclude-instances-default-hidden",
        "m2m-instances-default-hidden",
        "two-hop-instances-default-hidden",
        "crossing-lookup-pk-default-hidden",
        "crossing-lookup-instances-default-hidden",
        "m2m-no-related-row-when-empty",
        "forward-then-m2m-no-related-row-when-empty",
        "forward-then-m2m-no-related-row-when-absent",
        "proxy-then-to-many-no-related-row-when-empty",
        "a-key-of-another-model",
    ],
)
def test_an_async_key_override_whose_value_names_no_row_runs_over_the_visible_related_rows(
    name: str,
    walk: str,
    answer_of: Callable[[_Unnamed], Sequence[str] | str],
    call_of: Callable[[_Unnamed], tuple[str, str, str]],
    *,
    walked: bool,
) -> None:
    """``apply_async`` runs a value naming no row as ``apply_sync`` does."""
    _world()
    shape = _UNNAMED[name]
    schema = _schema(
        _filterset(_unnamed_case(shape), walk),
        shape.key.model,
        shape.key.label,
        transport="async",
    )
    value = shape.value()
    where: JSONObject = {} if value is _ABSENT else {"probe": value}
    _CALLS.clear()
    payload = _post(schema, shape.key.label, {"where": where}, transport="async")
    assert _answer(payload) == answer_of(shape), payload
    absent = value is _ABSENT or value is None
    assert [call_of(shape)] * (1 + int(absent and walked)) == _CALLS


def _visible_shelf_node(walk: str) -> None:
    """A ``Shelf`` Relay type whose GlobalID carries its ``code``, hiding secret shelves."""
    attrs: dict[str, object] = {
        "__annotations__": {"code": relay.NodeID[str]},
        "Meta": type(
            "Meta",
            (),
            {"model": models.Shelf, "fields": ("id", "code"), "interfaces": (relay.Node,)},
        ),
    }
    if walk == "hiding":

        def get_queryset(
            _cls: type[DjangoType],
            queryset: QuerySet[Model],
            _info: object,
        ) -> QuerySet[Model]:
            return queryset.exclude(topic="secret")

        attrs["get_queryset"] = classmethod(get_queryset)
    type("ShelfRows", (DjangoType,), attrs)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("walk", "rows", "received"),
    [
        pytest.param("unwalked", ["beta"], "shelves", id="unwalked"),
        pytest.param("related-filter", ["beta"], "shelves_visible", id="related-filter"),
        pytest.param("hiding", [], "shelves_visible", id="hiding"),
    ],
)
@pytest.mark.parametrize("direct", [False, True], ids=["apply-sync", "form"])
def test_a_global_id_default_compares_an_off_key_node_id_through_the_visible_relation(
    walk: str,
    rows: list[str],
    received: str,
    *,
    direct: bool,
) -> None:
    """A default naming a shelf by the ``code`` its GlobalID carries compares through the relation.

    The shelves' type publishes ``code`` as its Relay ``NodeID``: walked, the override's own
    GlobalID default compares that column on the shelves its relation joins, visible only.
    """
    _world()
    attrs: dict[str, object] = {
        "probe": _GlobalIDDefault(field_name="shelves", node_id=lambda: "secret"),
        "Meta": type("Meta", (), {"model": models.Branch, "fields": ["name"]}),
    }
    if walk == "related-filter":
        child = type(
            "HopChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": models.Shelf, "fields": []})},
        )
        attrs["hop"] = RelatedFilter(child, field_name="shelves")
    _visible_shelf_node(walk)
    schema = _schema(type("Shelves", (FilterSet,), attrs), models.Branch, "name", direct=direct)
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, "name", {"where": {"probe": ""}})
    assert _answer(payload) == rows, payload
    assert [(received, "str", "Branch")] == _CALLS
    sql = captured_sql(queries)
    assert table_reads(sql, "library_branch", "library_shelf") == {
        "library_branch": 1,
        "library_shelf": 0,
    }, sql


#: ``scope -> rows`` a declared hop over two relations (``Branch`` through its shelves to
#: their books) answers for a book override reading an empty selection as the secret genre:
#: the mixed book (an open shelf) and the secret book (a secret shelf) carry it.
_THROUGH_SHELVES: dict[str, list[str]] = {
    "open": ["alpha", "beta"],
    "hidden-shelves": ["alpha"],
    "hidden-genres": [],
    "admitted-books": ["beta"],
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("arm", "aliases"),
    [
        pytest.param(False, ["genres_visible"], id="flat"),
        pytest.param(True, ["genres_visible", "genres_visible_2"], id="and-arm"),
    ],
)
@pytest.mark.parametrize("scope", list(_THROUGH_SHELVES))
def test_a_key_override_default_through_a_declared_hop_over_two_relations_reads_visible_rows(
    scope: str,
    aliases: list[str],
    *,
    arm: bool,
) -> None:
    """Every relation the walk crosses joins only the rows the request may see.

    The intermediate shelves its type hides, the genres its type hides and the books the
    ``RelatedFilter(queryset=...)`` leaves out each drop a parent the default reaches only
    through them. A second leaf in an ``and_`` arm joins the relation again under a name of
    its own.
    """
    _world()

    class BookChild(FilterSet):
        probe = _InstanceDefaults(
            field_name="genres",
            queryset=_genres(),
            default=_HIDDEN_GENRE,
        )

        class Meta:
            model = models.Book
            fields = ["title"]

    admitted = (
        models.Book.objects.exclude(title="mixed-book")
        if scope == "admitted-books"
        else models.Book.objects.all()
    )

    class Branches(FilterSet):
        books = RelatedFilter(BookChild, field_name="shelves__books", queryset=admitted)

        class Meta:
            model = models.Branch
            fields = ["name"]

    rows_node(
        models.Shelf,
        (lambda rows: rows.exclude(topic="secret")) if scope == "hidden-shelves" else None,
    )
    rows_node(models.Book)
    rows_node(
        models.Genre,
        (lambda rows: rows.exclude(name="secret")) if scope == "hidden-genres" else None,
    )
    schema = _schema(Branches, models.Branch, "name")
    where: JSONObject = {"books__probe": []}
    if arm:
        where["and_"] = [{"books__probe": []}]
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, "name", {"where": where})
    assert _answer(payload) == _THROUGH_SHELVES[scope], payload
    assert [(alias, "QuerySet", "Branch") for alias in aliases] == _CALLS
    # Each call reads its default rows; then the root query.
    sql = captured_sql(queries)
    assert table_reads(
        sql,
        "library_genre",
        "library_branch",
        "library_shelf",
        "library_book",
    ) == {
        "library_genre": len(aliases),
        "library_branch": 1,
        "library_shelf": 0,
        "library_book": 0,
    }, sql


#: The parents the override's default keeps, in ``name DESC`` page order, per walk.
_PAGED_PARENTS = {"unwalked": ["delta", "beta", "alpha"], "hiding": ["beta", "alpha"]}
#: The relation alias the override's one call receives, per walk.
_PAGED_RECEIVED = {"unwalked": "shelves", "hiding": "shelves_visible"}
_PAGED_DOCUMENT = (
    "query { rows(filter: {probe: {exact: []}}, orderBy: [{name: DESC}], first: 1%s) "
    "{ totalCount edges { cursor node { name } } pageInfo { hasNextPage } } }"
)


def _paged_parents_schema(walk: str) -> DjangoSchema:
    """A connection over branches whose override default names open and secret shelves."""

    class Shelves(FilterSet):
        probe = _InstanceDefaults(
            field_name="shelves",
            queryset=models.Shelf.objects.all(),
            default=_SHELF,
            more=("beta-open", "secret", "delta-secret"),
        )

        class Meta:
            model = models.Branch
            fields = ["name"]

    class Names(OrderSet):
        class Meta:
            model = models.Branch
            fields = ["name"]

    rows_node(models.Shelf, _SHELVES.hidden if walk == "hiding" else None)
    root = type(
        "BranchPages",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": models.Branch,
                    "fields": ("id", "name"),
                    "interfaces": (relay.Node,),
                    "filterset_class": Shelves,
                    "orderset_class": Names,
                    "connection": {"total_count": True},
                },
            ),
        },
    )

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(root)

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _after_page(schema: DjangoSchema, index: int) -> str:
    """The ``after:`` argument of page ``index``: the cursor the page before it served."""
    after = ""
    with _MOUNT.serving(schema):
        for _ in range(index):
            payload = graphql_payload(_PAGED_DOCUMENT % after, url="/graphql-key-overrides/")
            after = f', after: "{json_at(payload, "data", "rows", "edges", 0, "cursor")}"'
    return after


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("walk", "index"),
    [(walk, index) for walk, names in _PAGED_PARENTS.items() for index in range(len(names))],
    ids=[
        "unwalked-page-1",
        "unwalked-page-2",
        "unwalked-page-3",
        "hiding-page-1",
        "hiding-page-2",
    ],
)
def test_a_key_override_default_pages_counts_and_orders_its_visible_parents(
    walk: str,
    index: int,
) -> None:
    """A connection over the parents the override's default keeps counts and pages only them.

    The default names the open shelves and two secret ones; walked under a type hiding the
    secret shelves, the delta branch, reaching only a secret one, drops out of the count, the
    order and each page.
    """
    _world()
    schema = _paged_parents_schema(walk)
    expected = _PAGED_PARENTS[walk]
    after = _after_page(schema, index)
    _CALLS.clear()
    with (
        _MOUNT.serving(schema),
        CaptureQueriesContext(connection) as queries,
    ):
        payload = graphql_payload(_PAGED_DOCUMENT % after, url="/graphql-key-overrides/")
    page = json_object(json_at(payload, "data", "rows"))
    assert json_at(page, "totalCount") == len(expected), payload
    edge = json_object(json_at(page, "edges", 0))
    assert json_at(edge, "node", "name") == expected[index], payload
    assert json_at(page, "pageInfo", "hasNextPage") == (index < len(expected) - 1), payload
    assert [(_PAGED_RECEIVED[walk], "QuerySet", "Branch")] == _CALLS
    # The default rows, then the count and the page.
    sql = captured_sql(queries)
    assert table_reads(sql, "library_shelf", "library_branch") == {
        "library_shelf": 1,
        "library_branch": 2,
    }, sql


#: ``first hop -> (model, label, field_name, target, rows walked under a type hiding the
#: secret shelf or desk)`` for a to-many view whose first relation the round trip cannot reach.
_INNER_FIRST: dict[str, tuple[type[Model], str, str, type[Model], Sequence[str]]] = {
    "foreign-object": (
        models.ShelfLabel,
        "text",
        "shelf__books",
        models.Book,
        ["l-beta-open"],
    ),
    "inheritance-child": (
        models.KioskFault,
        "note",
        "kiosk__repairticket",
        models.RepairTicket,
        ["f-bare"],
    ),
}


def _inner_first_world() -> None:
    """``_world``, four shelf labels (one naming no shelf) and three faulted kiosk desks."""
    _world()
    branches = {branch.name: branch for branch in models.Branch.objects.all()}
    for text, branch, code in (
        ("l-open", "alpha", "open"),
        ("l-secret", "beta", "secret"),
        ("l-beta-open", "beta", "beta-open"),
        ("l-dangling", "gamma", "none"),
    ):
        models.ShelfLabel.objects.create(text=text, branch=branches[branch], shelf_code=code)
    for name in ("open", "secret", "bare"):
        desk = models.SelfServeDesk.objects.create(name=name, kiosk_code=name)
        models.KioskFault.objects.create(kiosk=desk, note=f"f-{name}")
        if name == "open":
            models.RepairTicket.objects.create(venue=desk, code="t-open")


@pytest.mark.django_db
@pytest.mark.parametrize("direct", [False, True], ids=["apply-sync", "form"])
@pytest.mark.parametrize("first", list(_INNER_FIRST))
def test_a_to_many_view_through_a_key_no_round_trip_reaches_keeps_its_inner_join(
    first: str,
    *,
    direct: bool,
) -> None:
    """A first key the view cannot join round its target keeps Django's inner join.

    A bare ``ForeignObject`` (``ShelfLabel.shelf``, whose key may name no shelf) and a key
    onto a multi-table-inheritance child (``KioskFault.kiosk``, whose parent tables Django
    would join ahead of the round trip's outer join) are joined as Django joins them: an
    override reading an empty choice as no related row keeps only the parents reaching a
    visible first row with none past it. The first alias is joined before any join that
    references it (the parent tables a later inherited hop crosses included), an order
    PostgreSQL requires.
    """
    _inner_first_world()
    model, label, field_name, target, rows = _INNER_FIRST[first]
    rows_node(models.Venue)
    rows_node(models.LendingDesk)
    rows_node(models.SelfServeDesk, lambda desks: desks.exclude(name="secret"))
    rows_node(models.Shelf, _SHELVES.hidden)
    rows_node(models.Book)
    rows_node(models.RepairTicket)

    inner = type(
        "Inner",
        (FilterSet,),
        {
            "probe": _NoneRelatedWhenEmpty(
                field_name=field_name,
                queryset=target._default_manager.all(),
            ),
            "Meta": type("Meta", (), {"model": model, "fields": [label]}),
        },
    )
    schema = _schema(inner, model, label, direct=direct)
    _CALLS.clear()
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, label, {"where": {"probe": []}})
    assert _answer(payload) == list(rows), payload
    segment = field_name.rsplit("__", 1)[-1]
    assert [(f"{segment}_visible", "QuerySet", model.__name__)] == _CALLS
    # Read the alias as the JOIN introducing it spells it: Django 5.2's compiler leaves a join
    # alias bare, Django 6.1's quotes it.
    alias = f"{field_name.split('__', 1)[0]}_visible"
    introduced = re.compile(rf'JOIN \S+ ("?{alias}"?) ON ')
    joined = [
        (query["sql"], match.group(1))
        for query in queries.captured_queries
        if (match := introduced.search(query["sql"])) is not None
    ]
    assert joined, queries.captured_queries
    referenced_before_joined = [
        sql for sql, spelled in joined if sql.index(f"{spelled} ON") > sql.index(f"{spelled}.")
    ]
    assert referenced_before_joined == [], referenced_before_joined


def _round_trip_model_meta(table: str) -> type[object]:
    return type("Meta", (), {"app_label": "library", "managed": False, "db_table": table})


def _round_trip_source_models() -> dict[str, type[Model]]:
    """Register source models only while their test-local database tables exist."""
    linked = type(
        "RoundTripLinkedBook",
        (models.Book,),
        {"__module__": __name__, "Meta": _round_trip_model_meta("live_round_trip_linked_book")},
    )
    independent = type(
        "RoundTripIndependentBook",
        (models.Book,),
        {
            "__module__": __name__,
            "Meta": _round_trip_model_meta("live_round_trip_independent_book"),
            "catalog_number": db_models.IntegerField(primary_key=True),
        },
    )

    class RoundTripCompositeBook(db_models.Model):
        """Both source key columns identify the row reached by the reverse shelf join."""

        tenant: db_models.IntegerField["float | int | str | Combinable", int] = (
            db_models.IntegerField()
        )
        sequence: db_models.IntegerField["float | int | str | Combinable", int] = (
            db_models.IntegerField()
        )
        pk = db_models.CompositePrimaryKey("tenant", "sequence")
        title: db_models.TextField["str | Combinable", str] = db_models.TextField()
        shelf: db_models.ForeignKey["models.Shelf | Combinable", models.Shelf] = (
            db_models.ForeignKey(
                models.Shelf,
                related_name="round_trip_composite_books",
                on_delete=db_models.CASCADE,
            )
        )

        class Meta:
            app_label = "library"
            managed = False
            db_table = "live_round_trip_composite_book"

        @override
        def __str__(self) -> str:
            return self.title

    return {
        "parent-link-pk": linked,
        "independent-child-pk": independent,
        "composite-pk": RoundTripCompositeBook,
    }


@pytest.fixture
def round_trip_source_tables(transactional_db: None) -> Generator[dict[str, type[Model]]]:
    """Give the three native HTTP source shapes real tables for their relation joins."""
    _ = transactional_db
    source_models = _round_trip_source_models()
    with model_tables(*source_models.values()):
        yield source_models


def _create_round_trip_row(
    model: type[Model],
    title: str,
    shelf: models.Shelf,
    key: dict[str, int],
) -> None:
    model._default_manager.create(title=title, shelf=shelf, **key)


def _round_trip_source_rows(model: type[Model], kind: str) -> None:
    """Put visible and hidden shelves behind every source key shape."""
    branch = models.Branch.objects.create(name="round-trip-branch")
    occupied = models.Shelf.objects.create(branch=branch, code="occupied", topic="open")
    empty = models.Shelf.objects.create(branch=branch, code="empty", topic="open")
    hidden = models.Shelf.objects.create(branch=branch, code="hidden", topic="secret")
    occupied.alt_branches.add(branch)
    hidden.alt_branches.add(branch)
    rows: list[tuple[str, models.Shelf, dict[str, int]]] = [
        ("visible-has", occupied, {"tenant": 1, "sequence": 1}),
        ("visible-none", empty, {"tenant": 1, "sequence": 2}),
        ("hidden-first", hidden, {"tenant": 2, "sequence": 1}),
    ]
    if kind == "composite-pk":
        rows.extend(
            [
                ("visible-has-peer-tenant", occupied, {"tenant": 1, "sequence": 3}),
                ("visible-has-peer-sequence", occupied, {"tenant": 3, "sequence": 1}),
            ],
        )
    for index, (title, shelf, composite_key) in enumerate(rows, start=1):
        key = (
            composite_key
            if kind == "composite-pk"
            else {"id": 10000 + index, "catalog_number": 1000 + index}
            if kind == "independent-child-pk"
            else {}
        )
        _create_round_trip_row(model, title, shelf, key)


class _HasRelatedWhenEmpty(ModelMultipleChoiceFilter):
    """Leave duplicates visible so a partial composite identity cannot look correct."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _record(self.field_name, value, qs)
        if not value:
            return qs.filter(**{f"{self.field_name}__isnull": False})
        return super().filter(qs, value)


def _round_trip_visible_shelf_type() -> None:
    class ShelfRows(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: object,
        ) -> QuerySet[models.Shelf]:
            del cls, info
            return queryset.exclude(topic="secret")

    _ = ShelfRows


#: The sources whose shelf reaches a visible alternate branch, per source key shape: a
#: composite source's peers sharing one key column with ``visible-has`` reach it too.
_ROUND_TRIP_HAS: dict[str, list[str]] = {
    "parent-link-pk": ["visible-has"],
    "independent-child-pk": ["visible-has"],
    "composite-pk": ["visible-has", "visible-has-peer-sequence", "visible-has-peer-tenant"],
}
#: ``(empty selection read, source key shape) -> rows``: read as no related row, the sources
#: whose shelf reaches no visible alternate branch; read as some, the ``_ROUND_TRIP_HAS`` rows.
_ROUND_TRIP_ANSWERS: dict[tuple[str, str], list[str]] = {
    ("none", "parent-link-pk"): ["hidden-first", "visible-none"],
    ("none", "independent-child-pk"): ["hidden-first", "visible-none"],
    ("none", "composite-pk"): ["hidden-first", "visible-none"],
    ("has", "parent-link-pk"): _ROUND_TRIP_HAS["parent-link-pk"],
    ("has", "independent-child-pk"): _ROUND_TRIP_HAS["independent-child-pk"],
    ("has", "composite-pk"): _ROUND_TRIP_HAS["composite-pk"],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["parent-link-pk", "independent-child-pk", "composite-pk"])
@pytest.mark.parametrize("transport", ["sync", "form", "async"])
@pytest.mark.parametrize(
    ("supplied", "calls"),
    [pytest.param(True, 1, id="empty"), pytest.param(False, 2, id="absent")],
)
@pytest.mark.parametrize("answer", ["none", "has"])
def test_a_round_trip_matches_the_declaring_sources_full_identity_over_http(
    round_trip_source_tables: dict[str, type[Model]],
    kind: str,
    transport: str,
    calls: int,
    *,
    supplied: bool,
    answer: str,
) -> None:
    """An inherited or composite source sees the right visible first relation and no duplicates.

    A supplied empty selection calls the override once; an absent one is asked first whether
    it constrains, then applied.
    """
    model = round_trip_source_tables[kind]
    _round_trip_source_rows(model, kind)
    _round_trip_visible_shelf_type()

    source_filter = type(
        "RoundTripSourceFilter",
        (FilterSet,),
        {
            "probe": (
                _NoneRelatedWhenEmpty(
                    field_name="shelf__alt_branches",
                    queryset=models.Branch.objects.all(),
                )
                if answer == "none"
                else _HasRelatedWhenEmpty(
                    field_name="shelf__alt_branches",
                    queryset=models.Branch.objects.all(),
                )
            ),
            "Meta": type("Meta", (), {"model": model, "fields": ["title"]}),
        },
    )

    where: JSONObject = {"probe": []} if supplied else {}
    schema = _schema(
        source_filter,
        model,
        "title",
        transport="async" if transport == "async" else "sync",
        direct=transport == "form",
    )
    _CALLS.clear()
    payload = _post(schema, "title", {"where": where}, transport=transport)
    assert _answer(payload) == _ROUND_TRIP_ANSWERS[answer, kind], payload
    assert [("alt_branches_visible", "QuerySet", model.__name__)] * calls == _CALLS


#: ``(choice, source key shape) -> rows``: a named branch and a default naming it answer the
#: sources reaching it; the excluded default answers the others.
_RETAINED_ANSWERS: dict[tuple[str, str], list[str]] = {
    ("named", "independent-child-pk"): _ROUND_TRIP_HAS["independent-child-pk"],
    ("named", "composite-pk"): _ROUND_TRIP_HAS["composite-pk"],
    ("default-path", "independent-child-pk"): _ROUND_TRIP_HAS["independent-child-pk"],
    ("default-path", "composite-pk"): _ROUND_TRIP_HAS["composite-pk"],
    ("excluded-default", "independent-child-pk"): ["hidden-first", "visible-none"],
    ("excluded-default", "composite-pk"): ["hidden-first", "visible-none"],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["independent-child-pk", "composite-pk"])
@pytest.mark.parametrize(
    ("mode", "received"),
    [
        pytest.param("named", ("shelf__alt_branches", "list"), id="named"),
        pytest.param("default-path", ("alt_branches_visible", "QuerySet"), id="default-path"),
        pytest.param(
            "excluded-default",
            ("alt_branches_visible", "QuerySet"),
            id="excluded-default",
        ),
    ],
)
def test_a_round_trip_retains_named_and_default_relation_key_answers_over_http(
    round_trip_source_tables: dict[str, type[Model]],
    kind: str,
    mode: str,
    received: tuple[str, str],
) -> None:
    """The identity turn also leaves named choices and the override's own path/exclude intact."""
    model = round_trip_source_tables[kind]
    _round_trip_source_rows(model, kind)
    _round_trip_visible_shelf_type()
    field_name = "shelf__alt_branches"
    choice: ModelMultipleChoiceFilter = (
        _Recorded(field_name=field_name, queryset=models.Branch.objects.all())
        if mode == "named"
        else _PkInDefault(
            field_name=field_name,
            queryset=models.Branch.objects.all(),
            default=(models.Branch, "name", "round-trip-branch"),
            exclude=mode == "excluded-default",
        )
    )
    filterset = type(
        "RoundTripChoiceFilter",
        (FilterSet,),
        {"probe": choice, "Meta": type("Meta", (), {"model": model, "fields": ["title"]})},
    )
    values = _pks(models.Branch, "name", "round-trip-branch") if mode == "named" else []
    schema = _schema(filterset, model, "title")
    _CALLS.clear()
    payload = _post(schema, "title", {"where": {"probe": values}})
    assert _answer(payload) == _RETAINED_ANSWERS[mode, kind], payload
    assert [(*received, model.__name__)] == _CALLS


def _through_path_models(
    shape: str,
) -> tuple[type[Model], type[Model], type[Model], list[type[Model]]]:
    """Return ``Source``, ``Target``, the through model and every table of a many-to-many ``shape``.

    Both endpoints carry a unique ``name`` and a unique ``(key_a, key_b)`` pair. ``plain``
    links them by two ``to_field="name"`` foreign keys, ``lazy`` too through a model named by
    its ``"app_label.Model"`` string; ``inherited-<side>`` declares the ``<side>`` key on a
    concrete grandparent of the through model, the other on the through model itself;
    ``one-level`` declares both on the grandparent; ``proxy`` reaches a plain through table
    through a proxy model; ``multicolumn`` and ``composite-through`` (a
    ``CompositePrimaryKey`` through) link each endpoint by a two-column ``ForeignObject``;
    ``repeated-remote`` links the target by a ``ForeignObject`` repeating a target column;
    ``one-column-<side>`` links the ``<side>`` by a
    one-column ``ForeignObject``; ``siblings`` declares each key on its own concrete parent of
    the through model.
    """
    endpoints: dict[str, type[Model]] = {}
    for side in ("source", "target"):
        endpoints[side] = type(
            f"ThroughPath{side.title()}",
            (db_models.Model,),
            {
                "__module__": __name__,
                "name": db_models.CharField(max_length=40, unique=True),
                "key_a": db_models.IntegerField(),
                "key_b": db_models.IntegerField(),
                "Meta": type(
                    "Meta",
                    (),
                    {
                        "app_label": "library",
                        "managed": False,
                        "db_table": f"live_through_path_{side}",
                        "unique_together": (("key_a", "key_b"),),
                    },
                ),
            },
        )
    tables = list(endpoints.values())

    def attributes(name: str) -> dict[str, object]:
        return {"__module__": __name__, "Meta": _round_trip_model_meta(f"live_{name}")}

    def foreign_key(side: str) -> db_models.ForeignKey[Model, Model]:
        return db_models.ForeignKey(
            endpoints[side],
            to_field="name",
            related_name=f"{side}_links",
            on_delete=db_models.CASCADE,
        )

    attrs = attributes("through_path_link")
    base: type[Model] = db_models.Model
    bases: tuple[type[Model], ...] = ()
    if shape in {"multicolumn", "composite-through"}:
        for side, endpoint in endpoints.items():
            attrs[f"{side}_a"] = db_models.IntegerField()
            attrs[f"{side}_b"] = db_models.IntegerField()
            attrs[side] = db_models.ForeignObject(
                endpoint,
                from_fields=(f"{side}_a", f"{side}_b"),
                to_fields=("key_a", "key_b"),
                related_name=f"{side}_links",
                on_delete=db_models.CASCADE,
            )
        if shape == "composite-through":
            attrs["pk"] = db_models.CompositePrimaryKey(
                "source_a",
                "source_b",
                "target_a",
                "target_b",
            )
    elif shape == "repeated-remote":
        attrs["source"] = foreign_key("source")
        attrs["first"] = db_models.IntegerField()
        attrs["second"] = db_models.IntegerField()
        attrs["target"] = db_models.ForeignObject(
            endpoints["target"],
            from_fields=("first", "second"),
            to_fields=("id", "id"),
            related_name="target_links",
            on_delete=db_models.CASCADE,
        )
    elif shape in {"plain", "lazy"}:
        attrs["source"] = foreign_key("source")
        attrs["target"] = foreign_key("target")
    elif shape.startswith("one-column-"):
        side = shape.removeprefix("one-column-")
        other = "target" if side == "source" else "source"
        attrs[other] = foreign_key(other)
        attrs[f"{side}_name"] = db_models.TextField()
        attrs[side] = db_models.ForeignObject(
            endpoints[side],
            from_fields=(f"{side}_name",),
            to_fields=("name",),
            related_name=f"{side}_links",
            on_delete=db_models.CASCADE,
        )
    elif shape == "siblings":
        source_parent = attributes("through_path_source_parent")
        source_parent["source_key"] = db_models.AutoField(primary_key=True)
        source_parent["source"] = foreign_key("source")
        target_parent = attributes("through_path_target_parent")
        target_parent["target_key"] = db_models.AutoField(primary_key=True)
        target_parent["target"] = foreign_key("target")
        base = type("ThroughPathSourceParent", (db_models.Model,), source_parent)
        second = type("ThroughPathTargetParent", (db_models.Model,), target_parent)
        tables.extend((base, second))
        bases = (second,)
    elif shape == "proxy":
        concrete = attributes("through_path_link")
        concrete["source"] = foreign_key("source")
        concrete["target"] = foreign_key("target")
        base = type("ThroughPathTable", (db_models.Model,), concrete)
        tables.append(base)
        attrs = {
            "__module__": __name__,
            "Meta": type("Meta", (), {"app_label": "library", "proxy": True}),
        }
    else:
        grandparent = attributes("through_path_base")
        sides = ("source", "target") if shape == "one-level" else (shape.split("-")[1],)
        for side in sides:
            grandparent[side] = foreign_key(side)
        top = type("ThroughPathBase", (db_models.Model,), grandparent)
        base = type("ThroughPathMiddle", (top,), attributes("through_path_middle"))
        tables.extend((top, base))
        for side in {"source", "target"} - set(sides):
            attrs[side] = foreign_key(side)
    link = require(type("ThroughPathLink", (base, *bases), attrs), is_model_class)
    if shape != "proxy":
        tables.append(link)
    through: object = "library.ThroughPathLink" if shape == "lazy" else link
    endpoints["source"].add_to_class(
        "targets",
        db_models.ManyToManyField(endpoints["target"], through=through, related_name="sources"),
    )
    return endpoints["source"], endpoints["target"], link, tables


@pytest.fixture
def through_path_tables(
    transactional_db: None,
    shape: str,
) -> Generator[tuple[type[Model], type[Model], type[Model]]]:
    """Give a checked test-local many-to-many ``shape`` real tables, no example model added."""
    _ = transactional_db
    with isolate_apps("apps.library"):
        source, target, link, tables = _through_path_models(shape)
        assert [model.check() for model in (*tables, link)] == [[] for _model in (*tables, link)]
        with model_tables(*tables):
            yield source, target, link


def _through_path_filters(
    root: type[Model],
    endpoint: type[Model],
    relation: str,
    spelling: str,
) -> type[FilterSet]:
    """A set over ``root`` reaching ``relation`` as ``spelling`` names.

    Generated, declared, a class-level override, a ``method=`` filter, a ``_PkInDefault``
    default or a ``RelatedFilter`` branch ``hop`` over a set of the target's names.
    """
    attrs: dict[str, object] = {}
    fields: object = ["name"]
    if spelling == "generated":
        fields = {"name": ["exact"], relation: ["exact"]}
    elif spelling == "related":
        child = type(
            "ThroughPathChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": endpoint, "fields": ["name"]})},
        )
        attrs["hop"] = RelatedFilter(child, field_name=relation)
    elif spelling == "default":
        attrs[relation] = _PkInDefault(
            field_name=relation,
            queryset=endpoint._default_manager.all(),
            default=(endpoint, "name", "visible" if relation == "targets" else "vis-owner"),
        )
    elif spelling == "method":

        def by_relation(
            _self: FilterSet,
            queryset: QuerySet[_M],
            _name: str,
            value: object,
        ) -> QuerySet[_M]:
            return queryset.filter(**{f"{relation}__in": value}).distinct() if value else queryset

        attrs["by_relation"] = by_relation
    if spelling in {"declared", "override", "method"}:
        choice = _NoneRelatedWhenEmpty if spelling == "override" else ModelMultipleChoiceFilter
        attrs[relation] = choice(
            field_name=relation,
            queryset=endpoint._default_manager.all(),
            method="by_relation" if spelling == "method" else None,
        )
    attrs["Meta"] = type("Meta", (), {"model": root, "fields": fields})
    return type("ThroughPathFilters", (FilterSet,), attrs)


def _through_path_node(endpoint: type[Model], *, hides: bool = True) -> None:
    """Register ``endpoint``'s type, hiding the row named ``hidden`` when ``hides``."""

    def get_queryset(_cls: type[DjangoType], rows: QuerySet[Model], _info: object) -> object:
        return rows.exclude(name="hidden")

    meta = type("Meta", (), {"model": endpoint, "fields": ("name",)})
    attrs: dict[str, object] = {"Meta": meta}
    if hides:
        attrs["get_queryset"] = classmethod(get_queryset)
    _ = type("ThroughPathRows", (DjangoType,), attrs)


def _through_path_world(source: type[Model], target: type[Model], link: type[Model]) -> None:
    """One owner per visible and hidden target, and an owner of none."""
    owners = {
        name: source._default_manager.create(name=name, key_a=index, key_b=0)
        for index, name in enumerate(("bare", "hid-owner", "vis-owner"))
    }
    for owner, (name, key_b) in (("vis-owner", ("visible", 20)), ("hid-owner", ("hidden", 30))):
        onto = target._default_manager.create(name=name, key_a=10, key_b=key_b)
        link._default_manager.create(source=owners[owner], target=onto)


def _through_key_refusal(root: type[Model], relation: str, key: str) -> str:
    return (
        f"library.{root.__name__}.{relation}: through key library.ThroughPathLink.{key} is a "
        "ForeignObject, not a ForeignKey, and this relation joins, correlates or stores its "
        "through rows by ForeignKey. Declare each through key onto an endpoint as a ForeignKey."
    )


def _through_path_root(
    source: type[Model],
    target: type[Model],
    direction: str,
) -> tuple[type[Model], type[Model], str]:
    """The rows a ``direction`` filters, the rows its relation reaches, and that relation."""
    if direction == "forward":
        return source, target, "targets"
    return target, source, "sources"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "shape",
        "direction",
        "spelling",
        "transport",
        "key",
    ),
    [
        *(
            pytest.param(
                shape,
                direction,
                spelling,
                "sync",
                key,
                id=f"{shape}-{direction}-{spelling}",
            )
            for shape in ("multicolumn", "composite-through")
            for direction, key in (("forward", "source"), ("reverse", "target"))
            for spelling in ("declared", "override")
        ),
        pytest.param(
            "repeated-remote",
            "forward",
            "override",
            "sync",
            "target",
            id="repeated-remote",
        ),
        pytest.param(
            "one-column-target",
            "forward",
            "declared",
            "sync",
            "target",
            id="one-column-target",
        ),
        pytest.param(
            "one-column-source",
            "reverse",
            "declared",
            "sync",
            "source",
            id="one-column-source",
        ),
        pytest.param("multicolumn", "forward", "declared", "async", "source", id="async-declared"),
        pytest.param("multicolumn", "reverse", "override", "async", "target", id="async-override"),
    ],
)
def test_a_walk_over_a_through_key_that_is_no_foreign_key_is_refused_when_it_runs(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    direction: str,
    spelling: str,
    transport: str,
    key: str,
) -> None:
    """A walk under a hiding target refuses a ``ForeignObject`` through key where it joins it.

    A value naming a row is correlated by ``ForeignKey`` (``optimizer/predicates.py::related_rows_exist``),
    a one-column ``ForeignObject`` included; an override's empty value reads the relation's
    through rows restricted to visible targets (``FilterSet._relation_view``), which no one
    key column joins for a key of several columns. The refusal names the ``ForeignObject``
    read first: the one-column key itself, else the key onto the walk's source, or onto the
    target where the walk runs in reverse or repeats a target column.
    """
    source, target, _link = through_path_tables
    root, endpoint, relation = _through_path_root(source, target, direction)
    _through_path_node(endpoint)
    schema = _schema(
        _through_path_filters(root, endpoint, relation, spelling),
        root,
        "name",
        transport=transport,
    )
    endpoint._default_manager.create(name="visible", key_a=10, key_b=20)
    value = [] if spelling == "override" else _pks(endpoint, "name", "visible")
    payload = _post(schema, "name", {"where": {relation: value}}, transport=transport)
    assert _answer(payload) == _through_key_refusal(root, relation, key), payload


#: ``direction -> (the through key onto the rows it filters, the one onto the rows it reaches)``.
_SIDES = {"forward": ("source", "target"), "reverse": ("target", "source")}


def _split_through_refusal(
    root: type[Model],
    relation: str,
    shape: str,
    direction: str,
) -> str:
    near, far = _SIDES[direction]
    near_model, far_model = ("ThroughPathBase", "ThroughPathLink")
    if shape == "siblings":
        near_model, far_model = (f"ThroughPath{side.title()}Parent" for side in (near, far))
    return (
        f"library.{root.__name__}.{relation}: through key library.{near_model}.{near} is "
        f"declared on neither library.{far_model} nor a descendant of it, where through key "
        f"library.{far_model}.{far} is: the through model holds its two keys on different "
        "multi-table-inheritance levels, so its rows cannot be correlated under a target type "
        "that hides rows. Declare both through keys on one model."
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "shape",
        "direction",
        "spelling",
        "transport",
    ),
    [
        *(
            pytest.param(shape, direction, spelling, "sync", id=f"{shape}-{direction}-{spelling}")
            for shape, direction in (
                ("inherited-source", "forward"),
                ("inherited-target", "reverse"),
            )
            for spelling in ("declared", "override")
        ),
        pytest.param("inherited-source", "forward", "declared", "async", id="async-declared"),
        pytest.param("inherited-target", "reverse", "override", "async", id="async-override"),
        pytest.param("siblings", "forward", "declared", "sync", id="siblings-forward-declared"),
        pytest.param("inherited-source", "forward", "related", "sync", id="related-branch"),
        pytest.param("inherited-target", "reverse", "related", "async", id="related-branch-async"),
    ],
)
def test_a_walk_across_a_through_model_whose_keys_split_levels_is_refused_where_it_correlates(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    shape: str,
    direction: str,
    spelling: str,
    transport: str,
) -> None:
    """A through key onto the walk's source on an ancestor of the target key's model.

    Under a hiding target a value naming a row correlates the through rows
    (``optimizer/predicates.py::related_rows_exist``) and an override's empty value joins
    them restricted to visible targets (``FilterSet._relation_view``), and so does a request
    naming a ``RelatedFilter`` branch over it: each is refused.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    root, endpoint, relation = _through_path_root(source, target, direction)
    _through_path_node(endpoint)
    filters = _through_path_filters(root, endpoint, relation, spelling)
    schema = _schema(filters, root, "name", transport=transport)
    named = "visible" if direction == "forward" else "vis-owner"
    value = _pks(endpoint, "name", named) if spelling == "declared" else []
    where: JSONObject = {"hop": {"name": named}} if spelling == "related" else {relation: value}
    payload = _post(schema, "name", {"where": where}, transport=transport)
    assert payload == _refusal(_split_through_refusal(root, relation, shape, direction)), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("shape", "direction"),
    [
        pytest.param("inherited-source", "forward", id="inherited-source-forward"),
        pytest.param("inherited-target", "reverse", id="inherited-target-reverse"),
    ],
)
def test_a_walk_across_a_through_model_whose_keys_split_levels_answers_a_declared_choice_left_empty(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    direction: str,
) -> None:
    """A declared choice left empty over a split-level through constrains nothing and answers.

    Under the same hiding target that refuses a named value, an empty declared choice walks
    no through row, so every row the set filters answers: django-filter's choice skips the
    empty value, and the walk's ``_constrains_nothing`` check reads that skip as no
    constraint (``django_strawberry_framework/filters/sets.py::FilterSet._apply_relation_leaf``)
    before it correlates any through row.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    root, endpoint, relation = _through_path_root(source, target, direction)
    _through_path_node(endpoint)
    filters = _through_path_filters(root, endpoint, relation, "declared")
    schema = _schema(filters, root, "name")
    payload = _post(schema, "name", {"where": {relation: []}})
    assert _answer(payload) == sorted(root._default_manager.values_list("name", flat=True)), (
        payload
    )


#: ``(id, shape, spelling, target type, transport, the owners a hidden target's key answers)``:
#: a walk under a hiding target answers none, a ``method=`` filter and an open target the
#: hidden target's owner.
_THROUGH_JOINS: list[tuple[str, str, str, str, str, list[str]]] = [
    (
        "plain-generated",
        "plain",
        "generated",
        "hiding",
        "sync",
        [],
    ),
    (
        "plain-declared",
        "plain",
        "declared",
        "hiding",
        "sync",
        [],
    ),
    (
        "plain-declared-async",
        "plain",
        "declared",
        "hiding",
        "async",
        [],
    ),
    (
        "lazy-generated",
        "lazy",
        "generated",
        "hiding",
        "sync",
        [],
    ),
    (
        "proxy-declared",
        "proxy",
        "declared",
        "hiding",
        "sync",
        [],
    ),
    (
        "one-level-generated",
        "one-level",
        "generated",
        "hiding",
        "sync",
        [],
    ),
    (
        "one-level-declared-async",
        "one-level",
        "declared",
        "hiding",
        "async",
        [],
    ),
    (
        "inherited-source-method",
        "inherited-source",
        "method",
        "hiding",
        "sync",
        ["hid-owner"],
    ),
    (
        "inherited-target-method",
        "inherited-target",
        "method",
        "hiding",
        "sync",
        ["hid-owner"],
    ),
    (
        "near-generated",
        "inherited-target",
        "generated",
        "hiding",
        "sync",
        [],
    ),
    (
        "near-declared-async",
        "inherited-target",
        "declared",
        "hiding",
        "async",
        [],
    ),
    (
        "inherited-source-open",
        "inherited-source",
        "generated",
        "open",
        "sync",
        ["hid-owner"],
    ),
    (
        "inherited-target-open",
        "inherited-target",
        "declared",
        "open",
        "async",
        ["hid-owner"],
    ),
    (
        "multicolumn-open",
        "multicolumn",
        "declared",
        "open",
        "sync",
        ["hid-owner"],
    ),
    (
        "composite-open-async",
        "composite-through",
        "declared",
        "open",
        "async",
        ["hid-owner"],
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "shape",
        "spelling",
        "node",
        "transport",
        "named",
        "expected",
    ),
    [
        *(
            pytest.param(
                shape,
                spelling,
                node,
                transport,
                "visible",
                ["vis-owner"],
                id=f"visible-{case}",
            )
            for case, shape, spelling, node, transport, _hidden in _THROUGH_JOINS
        ),
        *(
            pytest.param(shape, spelling, node, transport, "hidden", hidden, id=f"hidden-{case}")
            for case, shape, spelling, node, transport, hidden in _THROUGH_JOINS
        ),
    ],
)
def test_a_through_model_the_walk_joins_or_a_method_filter_answers_over_http(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    spelling: str,
    node: str,
    transport: str,
    named: str,
    expected: list[str],
) -> None:
    """Every through table the walk joins answers; so does a filter that never walks one.

    Two keys on one through table walk visible targets (a lazily named, a proxy and an
    inherited through model alike), and so does a through model whose key onto the source
    sits below the level holding the key onto the target; a ``method=`` filter filters as
    it chooses; a through model holding its keys on two inheritance levels or reaching an
    endpoint by a ``ForeignObject`` answers wherever no target type hides rows.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    _through_path_node(target, hides=node == "hiding")
    filters = _through_path_filters(source, target, "targets", spelling)
    schema = _schema(filters, source, "name", transport=transport)
    payload = _post(
        schema,
        "name",
        {"where": {"targets": _pks(target, "name", named)}},
        transport=transport,
    )
    assert _answer(payload) == expected, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", ["one-column-target", "one-column-source"])
@pytest.mark.parametrize("direction", ["forward", "reverse"])
@pytest.mark.parametrize("spelling", ["override", "default"])
def test_a_one_column_foreign_object_through_key_joins_the_relation_view_over_http(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    direction: str,
    spelling: str,
) -> None:
    """A one-column ``ForeignObject`` through key joins the visible-target view on its column.

    Under a hiding target an override reading an empty choice as ``__isnull=True`` keeps the
    rows reaching no visible related row, and a ``_PkInDefault`` default compares its default
    rows' keys past the relation, both through the through rows restricted to visible targets.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    root, endpoint, relation = _through_path_root(source, target, direction)
    _through_path_node(endpoint)
    schema = _schema(_through_path_filters(root, endpoint, relation, spelling), root, "name")
    payload = _post(schema, "name", {"where": {relation: []}})
    expected = {
        ("forward", "override"): ["bare", "hid-owner"],
        ("reverse", "override"): [],
        ("forward", "default"): ["vis-owner"],
        ("reverse", "default"): ["visible"],
    }[direction, spelling]
    assert _answer(payload) == expected, payload


class _ReadsEmptyAs(ModelMultipleChoiceFilter):
    """Reads an empty selection by ``read``: one lookup over the relation it names."""

    def __init__(
        self,
        *,
        read: str,
        field_name: str,
        queryset: QuerySet[Model],
    ) -> None:
        super().__init__(field_name=field_name, queryset=queryset)
        self.read: str = read
        self.rows: QuerySet[Model] = queryset

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if value:
            return super().filter(qs, value)
        relation = str(self.field_name)
        if self.read == "isnull_true":
            return qs.filter(**{f"{relation}__isnull": True}).distinct()
        if self.read == "eq_none":
            return qs.filter(**{relation: None}).distinct()
        if self.read == "isnull_false":
            return qs.filter(**{f"{relation}__isnull": False}).distinct()
        if self.read == "exclude_isnull":
            return qs.exclude(**{f"{relation}__isnull": True})
        visible = self.rows.filter(name="visible").values_list("pk", flat=True)
        return qs.exclude(**{f"{relation}__pk__in": list(visible)})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("shape", "direction"),
    [
        pytest.param("inherited-target", "forward", id="inherited-target-forward"),
        pytest.param("inherited-source", "reverse", id="inherited-source-reverse"),
    ],
)
@pytest.mark.parametrize(
    ("read", "expected"),
    [
        pytest.param("isnull_true", ["n-bare", "n-hid"], id="isnull-true"),
        pytest.param("eq_none", ["n-bare", "n-hid"], id="eq-none"),
        pytest.param("exclude_pk_in", ["n-bare", "n-hid"], id="exclude-pk-in"),
        pytest.param("isnull_false", ["n-both", "n-vis"], id="isnull-false"),
        pytest.param("exclude_isnull", ["n-both", "n-vis"], id="exclude-isnull"),
        pytest.param("default", ["n-both", "n-vis"], id="default"),
    ],
)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_through_key_an_ancestor_of_the_through_model_declares_joins_the_relation_view(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    direction: str,
    read: str,
    expected: list[str],
    transport: str,
) -> None:
    """A key onto the walk's target declared on an ancestor of the through model answers.

    The served direction of a through model holding its keys on two inheritance levels,
    under a hiding target: the relation view keeps a through row onto a hidden target out,
    so a row linked only to a hidden one reads as linked to none. An override's empty
    choice read as an ``isnull`` test, as ``None`` or as an ``exclude`` keeps the rows
    reaching no visible related row or the rows reaching one; a ``_PkInDefault`` default
    compares its default rows' keys past the relation over the view's inner joins, whose
    order the database must accept as the view builds it.
    """
    source, target, link = through_path_tables
    root, endpoint, relation = _through_path_root(source, target, direction)
    far = {
        name: endpoint._default_manager.create(name=name, key_a=1, key_b=index)
        for index, name in enumerate(("visible", "hidden"))
    }
    near = {
        name: root._default_manager.create(name=name, key_a=2, key_b=index)
        for index, name in enumerate(
            (
                "n-bare",
                "n-both",
                "n-hid",
                "n-vis",
            ),
        )
    }
    sides = _SIDES[direction]
    for name, reached in (
        ("n-both", "visible"),
        ("n-both", "hidden"),
        ("n-hid", "hidden"),
        ("n-vis", "visible"),
    ):
        link._default_manager.create(**dict(zip(sides, (near[name], far[reached]), strict=True)))
    _through_path_node(endpoint)
    rows = endpoint._default_manager.all()
    choice: Filter = (
        _PkInDefault(field_name=relation, queryset=rows, default=(endpoint, "name", "visible"))
        if read == "default"
        else _ReadsEmptyAs(read=read, field_name=relation, queryset=rows)
    )
    meta = type("Meta", (), {"model": root, "fields": ["name"]})
    filters = type("ThroughPathFilters", (FilterSet,), {relation: choice, "Meta": meta})
    schema = _schema(filters, root, "name", transport=transport)
    payload = _post(schema, "name", {"where": {relation: []}}, transport=transport)
    assert _answer(payload) == expected, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "shape",
        "direction",
        "hiding",
        "own",
    ),
    [
        pytest.param(
            "inherited-source",
            "forward",
            False,
            "vis-owner",
            id="unused-no-target-type",
        ),
        pytest.param("inherited-source", "forward", True, "vis-owner", id="unused-hiding"),
        pytest.param("inherited-target", "reverse", True, "visible", id="reverse-unused-hiding"),
    ],
)
def test_a_related_filter_across_a_split_level_through_builds_and_answers_its_set_over_http(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    direction: str,
    own: str,
    *,
    hiding: bool,
) -> None:
    """A ``RelatedFilter`` across a split-level through builds; only a walk under hiding refuses.

    A request filtering another field answers with or without a hiding target type.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    root, endpoint, relation = _through_path_root(source, target, direction)
    if hiding:
        _through_path_node(endpoint)
    schema = _schema(_through_path_filters(root, endpoint, relation, "related"), root, "name")
    payload = _post(schema, "name", {"where": {"name": own}})
    assert _answer(payload) == [own], payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", ["inherited-source"])
def test_a_related_filter_across_a_split_level_through_refuses_a_branch_with_no_target_type(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
) -> None:
    """A request naming the branch with no type registered for its target is the set's refusal.

    The set refuses an unscoped branch before any walk over the split-level through.
    """
    source, target, link = through_path_tables
    _through_path_world(source, target, link)
    schema = _schema(_through_path_filters(source, target, "targets", "related"), source, "name")
    payload = _post(schema, "name", {"where": {"hop": {"name": "visible"}}})
    assert payload == _refusal(
        "FilterSet ThroughPathFilters: related filter branch 'hop' is active in the filter "
        "input (nested, or walked by a flat leaf) but no DjangoType is registered for its "
        f"target model {target.__name__}. The branch's visibility scoping runs the target "
        "type's get_queryset (spec-027 Decision 8); skipping it would silently return "
        "unfiltered rows. Register a DjangoType for the target model or remove the "
        "RelatedFilter.",
    ), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("strategy", ["lateral", "auto"])
@pytest.mark.parametrize("direction", ["forward", "reverse"])
@pytest.mark.parametrize("shape", ["one-level", "inherited-source", "inherited-target"])
def test_a_connection_across_a_through_model_whose_keys_split_levels_pages_under_lateral_and_auto(
    through_path_tables: tuple[type[Model], type[Model], type[Model]],
    shape: str,
    direction: str,
    strategy: str,
) -> None:
    """A nested connection over a through model holding its keys on two levels pages as windowed.

    Both keys on one inheritance level run the lateral window on PostgreSQL; a through model
    holding them on two levels has no one table carrying both columns, so the lateral and
    ``auto`` strategies plan it by the windowed body, which joins them through the parent link.
    """
    source, target, link = through_path_tables
    owners = {
        name: source._default_manager.create(name=name, key_a=1, key_b=index)
        for index, name in enumerate(("s-one", "s-two"))
    }
    reached = {
        name: target._default_manager.create(name=name, key_a=2, key_b=index)
        for index, name in enumerate(("t-a", "t-b", "t-c"))
    }
    for owner, onto in (
        ("s-one", "t-a"),
        ("s-one", "t-b"),
        ("s-one", "t-c"),
        ("s-two", "t-c"),
    ):
        link._default_manager.create(source=owners[owner], target=reached[onto])
    root, endpoint, relation = _through_path_root(source, target, direction)
    make_django_type("ThroughPathRows", endpoint, ("name",))
    root_type = make_django_type(
        "ThroughPathRootRows",
        root,
        ("name", relation),
        meta_extra={"relation_shapes": {relation: "connection"}},
    )

    def resolve_rows() -> QuerySet[Model]:
        return root._default_manager.order_by("name")

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {"rows": strawberry.field(resolver=resolve_rows, graphql_type=list[root_type])},
        ),
    )
    finalize_django_types()
    document = (
        f"{{ rows {{ name {relation}Connection(first: 2) {{ "
        "edges { node { name } } pageInfo { hasNextPage } } } }"
    )
    pages = {
        "forward": [("s-one", ["t-a", "t-b"], True), ("s-two", ["t-c"], False)],
        "reverse": [
            ("t-a", ["s-one"], False),
            ("t-b", ["s-one"], False),
            ("t-c", ["s-one", "s-two"], False),
        ],
    }[direction]
    expected: JSONObject = {
        "data": {
            "rows": [
                {
                    "name": name,
                    f"{relation}Connection": {
                        "edges": [{"node": {"name": node}} for node in nodes],
                        "pageInfo": {"hasNextPage": more},
                    },
                }
                for name, nodes, more in pages
            ],
        },
    }
    with _MOUNT.serving(build_strategy_schema(query_cls, "windowed", schema_class=DjangoSchema)):
        windowed = graphql_payload(document, url="/graphql-key-overrides/")
    with (
        _MOUNT.serving(build_strategy_schema(query_cls, strategy, schema_class=DjangoSchema)),
        CaptureQueriesContext(connection) as queries,
    ):
        payload = graphql_payload(document, url="/graphql-key-overrides/")
    assert payload == windowed == expected, payload
    sql = captured_sql(queries)
    root_table, endpoint_table = root._meta.db_table, endpoint._meta.db_table
    assert table_reads(sql, root_table, endpoint_table) == {root_table: 1, endpoint_table: 1}, sql
    lateral = connection.vendor == "postgresql" and shape == "one-level"
    executed = " ".join(query["sql"] for query in queries.captured_queries)
    assert executed.count("CROSS JOIN LATERAL") == int(lateral), executed


def _choice_key_models() -> dict[str, type[Model]]:
    """Return a multi-table ``Ancestor`` -> ``Descendant`` -> ``Grandchild`` chain, a chained key, ``Owner``.

    ``Owner`` reaches ``Descendant`` by ``own_key`` (a many-to-many through a key
    ``to_field="code"``, a column ``Descendant`` declares), ``own_fk`` (a ``ForeignKey`` by that
    column) and ``pk_key`` (a many-to-many on its primary key); ``Ancestor`` by
    ``ancestor_key`` (through a key ``to_field="serial"``: Django refuses a ``to_field`` naming
    a column a parent declares, so no key onto ``Descendant`` reads an ancestor's column); and
    ``ChainB``, whose ``c_link`` is a ``OneToOneField(ChainC, to_field="code")``, by
    ``chain_fk`` (a ``ForeignKey`` ``to_field="c_link"``) and ``chain_key`` (a many-to-many
    through such a key).
    """

    def model(
        label: str,
        bases: tuple[type[Model], ...],
        fields: dict[str, object] | None = None,
    ) -> type[Model]:
        table = f"live_choice_key_{label.lower()}"
        attrs = {"__module__": __name__, "Meta": _round_trip_model_meta(table), **(fields or {})}
        return require(type(f"ChoiceKey{label}", bases, attrs), is_model_class)

    def key(onto: type[Model], to_field: str | None) -> db_models.ForeignKey[Model, Model]:
        return db_models.ForeignKey(onto, to_field=to_field, on_delete=db_models.CASCADE)

    ancestor = model(
        "Ancestor",
        (db_models.Model,),
        {
            "name": db_models.CharField(max_length=40),
            "serial": db_models.IntegerField(unique=True),
        },
    )
    descendant = model("Descendant", (ancestor,), {"code": db_models.IntegerField(unique=True)})
    chain_c = model("ChainC", (db_models.Model,), {"code": db_models.IntegerField(unique=True)})
    chain_b = model(
        "ChainB",
        (db_models.Model,),
        {
            "name": db_models.CharField(max_length=40),
            "c_link": db_models.OneToOneField(
                chain_c,
                to_field="code",
                on_delete=db_models.CASCADE,
            ),
        },
    )
    owner = model(
        "Owner",
        (db_models.Model,),
        {
            "name": db_models.CharField(max_length=40),
            "own_fk": db_models.ForeignKey(
                descendant,
                to_field="code",
                null=True,
                related_name="+",
                on_delete=db_models.CASCADE,
            ),
            "chain_fk": db_models.ForeignKey(
                chain_b,
                to_field="c_link",
                null=True,
                related_name="+",
                on_delete=db_models.CASCADE,
            ),
        },
    )
    tables = {
        "ancestor": ancestor,
        "descendant": descendant,
        "grandchild": model("Grandchild", (descendant,)),
        "chain_c": chain_c,
        "chain": chain_b,
        "owner": owner,
    }
    for relation, onto, to_field in (
        ("own_key", descendant, "code"),
        ("ancestor_key", ancestor, "serial"),
        ("pk_key", descendant, None),
        ("chain_key", chain_b, "c_link"),
    ):
        link = model(f"{relation.title().replace('_', '')}Link", (db_models.Model,))
        link.add_to_class("owner", key(owner, None))
        link.add_to_class("target", key(onto, to_field))
        owner.add_to_class(
            relation,
            db_models.ManyToManyField(onto, through=link, related_name=f"{relation}_owners"),
        )
        tables[relation] = link
    return tables


@pytest.fixture
def choice_key_tables(transactional_db: None) -> Generator[dict[str, type[Model]]]:
    """Give the checked test-local choice-key models real tables, no example model added."""
    _ = transactional_db
    with isolate_apps("apps.library"):
        tables = _choice_key_models()
        assert [model.check() for model in tables.values()] == [[] for _model in tables]
        with model_tables(*tables.values()):
            yield tables


def _ancestor_pk_method(rows: QuerySet[_M], name: str, value: object) -> QuerySet[_M]:
    """Keep the rows whose ``name`` relation reaches the chosen row's primary key."""
    return rows.filter(**{f"{name}__pk": read_attr(value, "pk")})


def _choice_key_answer(
    tables: dict[str, type[Model]],
    relation: str,
    chooser: str,
    driver: str,
    choice: type[ModelChoiceFilter] = ModelChoiceFilter,
) -> object:
    """Send key 7 through a ``choice`` on ``relation`` over ``chooser``'s rows.

    Row 7 (code 101, or a ``ChainB`` linking code 101) links ``first-owner`` and row 8 (code
    7) ``matched-owner`` on every relation. ``driver`` posts it over HTTP with every target
    type hiding a row (``hiding``) or hands it to the set's own form (``raw-form``); a
    ``chooser`` of ``set-init`` or ``get-queryset`` keeps the ancestor's rows declared and
    answers the child's from the set's ``__init__`` or the filter's ``get_queryset``; ``method``
    hands the ancestor row to a ``method=`` reading its primary key. Returns
    the names, or the refusal the build raises.
    """
    ancestor, descendant, owner = tables["ancestor"], tables["descendant"], tables["owner"]
    grandchild, chain = tables["grandchild"], tables["chain"]
    rows = [
        grandchild._default_manager.create(id=7, name="first", serial=201, code=101),
        grandchild._default_manager.create(id=8, name="matched", serial=7, code=7),
    ]
    if relation.startswith("chain"):
        codes = [tables["chain_c"]._default_manager.create(code=code) for code in (101, 7)]
        rows = [
            chain._default_manager.create(id=pk, name=f"chain-{pk}", c_link=code)
            for pk, code in zip((7, 8), codes, strict=True)
        ]
    for name, onto in zip(("first-owner", "matched-owner"), rows, strict=True):
        if relation.endswith("_fk"):
            owner._default_manager.create(name=name, **{relation: onto})
        else:
            row = owner._default_manager.create(name=name)
            _ = call_method(read_attr(row, relation), "add", onto)
    owner._default_manager.create(name="bare-owner")
    descendants = descendant._default_manager.all()
    declared = {
        **tables,
        "set-init": ancestor,
        "get-queryset": ancestor,
        "method": ancestor,
    }[chooser]
    if chooser == "get-queryset":

        class DescendantRowsChoice(ModelChoiceFilter):
            """Answers the child's rows per request whatever ``queryset`` it declares."""

            @override
            def get_queryset(self, request: object) -> QuerySet[Model]:
                del request
                return descendants

        choice = DescendantRowsChoice
    attrs: dict[str, object] = {
        "probe": choice(
            field_name=relation,
            queryset=declared._default_manager.all(),
            method=_ancestor_pk_method if chooser == "method" else None,
        ),
        "Meta": type("Meta", (), {"model": owner, "fields": ["name"]}),
    }
    if chooser == "set-init":

        def init(
            self: FilterSet,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            FilterSet.__init__(self, data, queryset, request=request, prefix=prefix)
            require_instance(self.filters["probe"], ModelChoiceFilter).queryset = descendants

        attrs["__init__"] = init
    filters = type("ChoiceKeyFilters", (FilterSet,), attrs)
    try:
        if driver == "raw-form":
            raw = filters(data={"probe": 7}, queryset=owner._default_manager.order_by("name"))
            return list(raw.qs.values_list("name", flat=True))
        for target in (ancestor, descendant, chain):
            rows_node(target, lambda rows: rows.exclude(name="hidden"))
        schema = _schema(filters, owner, "name")
    except ConfigurationError as error:
        return str(error)
    multiple = issubclass(choice, ModelMultipleChoiceFilter)
    return _answer(_post(schema, "name", {"where": {"probe": [7] if multiple else 7}}))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("driver", ["hiding", "raw-form"])
@pytest.mark.parametrize(
    ("relation", "choice"),
    [
        pytest.param("own_key", ModelChoiceFilter, id="many-to-many-stock-choice"),
        pytest.param("own_key", ModelMultipleChoiceFilter, id="many-to-many-stock-multiple"),
        pytest.param("own_key", _RecordedChoice, id="many-to-many-filter-override"),
        pytest.param("own_fk", ModelChoiceFilter, id="forward-to-one-stock-choice"),
    ],
)
def test_a_model_choice_queryset_lacking_its_relations_key_column_is_refused_at_build(
    choice_key_tables: dict[str, type[Model]],
    relation: str,
    choice: type[ModelChoiceFilter],
    driver: str,
) -> None:
    """An ancestor's rows hold no value of a key column the multi-table child declares.

    Its form would clean the wire key to a ``ChoiceKeyAncestor``, which a walk read as an
    ``AttributeError`` and Django's own lookup compared by its primary key against
    ``code``: the set refuses the declaration when it publishes (a served set when its
    schema builds, a raw form at its first construction), as ``RelatedFilter`` refuses a
    target set keyed on such an ancestor.
    """
    refusal = (
        f"FilterSet ChoiceKeyFilters: {choice.__name__} 'probe' has field_name {relation!r}, "
        "which compares ChoiceKeyDescendant.code, but its queryset is keyed on "
        "ChoiceKeyAncestor, which does not carry it. Pass a queryset of ChoiceKeyDescendant "
        "or a multi-table-inheritance child of it."
    )
    answer = _choice_key_answer(choice_key_tables, relation, "ancestor", driver, choice)
    assert answer == refusal


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("driver", ["hiding", "raw-form"])
@pytest.mark.parametrize(
    ("relation", "chooser"),
    [
        pytest.param("own_key", "descendant", id="child-key-target-rows"),
        pytest.param("own_key", "grandchild", id="child-key-descendant-rows"),
        pytest.param("ancestor_key", "ancestor", id="ancestor-key-target-rows"),
        pytest.param("ancestor_key", "descendant", id="ancestor-key-descendant-rows"),
        pytest.param("pk_key", "ancestor", id="pk-key-ancestor-rows"),
        pytest.param("chain_fk", "chain", id="chained-forward-key-target-rows"),
        pytest.param("chain_key", "chain", id="chained-many-to-many-key-target-rows"),
        pytest.param("own_key", "get-queryset", id="filter-get-queryset-override"),
        pytest.param("own_key", "set-init", id="set-init-override"),
        pytest.param("own_key", "method", id="method-filter"),
    ],
)
def test_a_model_choice_queryset_carrying_its_relations_key_column_answers_over_http(
    choice_key_tables: dict[str, type[Model]],
    relation: str,
    chooser: str,
    driver: str,
) -> None:
    """Rows carrying the key the relation's last join targets name their own row.

    The target's rows and a descendant's carry every key; on a primary key an ancestor's
    rows carry it too (the multi-table child's key is its parent link); a chained
    ``to_field`` targets the column the target holds (``c_link``), not the one it references.
    A filter whose ``get_queryset`` or a set whose ``__init__`` answers the rows per request
    is consumer code, judged by none of its declared ``queryset``; a ``method`` filter compares
    nothing on the relation.
    """
    answer = _choice_key_answer(choice_key_tables, relation, chooser, driver)
    assert answer == ["first-owner"]


def _code_choice_models() -> dict[str, type[Model]]:
    """Return ``CodeOwner`` -> ``CodeTarget``, ``TextOwner`` -> ``TextTarget`` and a self-referential one.

    Each target carries a unique ``code`` beside its primary key, so a choice cleaning by
    ``code`` and the relation comparing the primary key name different rows; ``TextTarget``'s
    primary key is its text ``code``, beside a unique text ``title``.
    """

    def model(label: str, fields: dict[str, object]) -> type[Model]:
        attrs: dict[str, object] = {
            "__module__": __name__,
            "Meta": _round_trip_model_meta(f"live_code_choice_{label.lower()}"),
            "name": db_models.CharField(max_length=40),
            "code": db_models.IntegerField(unique=True, null=True),
            **fields,
        }
        return require(type(f"CodeChoice{label}", (db_models.Model,), attrs), is_model_class)

    target = model("Target", {})
    owner = model("Owner", {"targets": db_models.ManyToManyField(target, related_name="owners")})
    self_code = model(
        "Self",
        {"targets": db_models.ManyToManyField("self", symmetrical=False, related_name="sources")},
    )
    text_target = model(
        "TextTarget",
        {
            "code": db_models.CharField(max_length=10, primary_key=True),
            "title": db_models.CharField(max_length=10, unique=True),
        },
    )
    text_owner = model(
        "TextOwner",
        {"targets": db_models.ManyToManyField(text_target, related_name="owners")},
    )
    return {
        "target": target,
        "owner": owner,
        "self": self_code,
        "text_target": text_target,
        "text_owner": text_owner,
    }


@pytest.fixture
def code_choice_tables(transactional_db: None) -> Generator[dict[str, type[Model]]]:
    """Give the checked test-local code-choice models real tables, no example model added."""
    _ = transactional_db
    with isolate_apps("apps.library"):
        tables = _code_choice_models()
        assert [model.check() for model in tables.values()] == [[] for _model in tables]
        with model_tables(*tables.values()):
            yield tables


def _stock_names(attrs: dict[str, object], rows: QuerySet[Model], value: object) -> list[str]:
    """Answer ``value`` through a stock ``django_filters.FilterSet`` declaring ``attrs``."""
    stock = type("StockCodeChoice", (StockFilterSet,), dict(attrs))
    raw = stock(data={"probe": value}, queryset=rows)
    assert raw.is_valid(), raw.errors
    return list(raw.qs.order_by("name").values_list("name", flat=True))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "excluded",
        "hidden",
        "stock_rows",
        "expected",
    ),
    [
        pytest.param(False, False, ["native-owner"], ["native-owner"], id="include-visible"),
        pytest.param(False, True, ["native-owner"], [], id="include-hidden"),
        pytest.param(True, False, ["selected-owner"], ["selected-owner"], id="exclude-visible"),
        pytest.param(
            True,
            True,
            ["selected-owner"],
            ["native-owner", "selected-owner"],
            id="exclude-hidden",
        ),
    ],
)
def test_stock_choice_uses_configured_native_predicate_over_http(
    code_choice_tables: dict[str, type[Model]],
    stock_rows: list[str],
    expected: list[str],
    *,
    hidden: bool,
    excluded: bool,
) -> None:
    """The filter field's ``to_field_name`` value, not the cleaned row's key, is compared walked.

    django-filter's ``get_filter_predicate`` compares the cleaned row's ``code`` (7) with the
    relation's target key, which names the other row (pk 7, code 8): the walked leaf (a
    ``RelatedFilter`` on the relation, its target type hiding that row or none) answers that
    comparison over the visible target rows.
    """
    target, owner = code_choice_tables["target"], code_choice_tables["owner"]
    native_target = target._default_manager.create(id=7, name="native-target", code=8)
    selected_target = target._default_manager.create(id=8, name="selected-target", code=7)
    native_owner = owner._default_manager.create(name="native-owner")
    selected_owner = owner._default_manager.create(name="selected-owner")
    _ = call_method(read_attr(native_owner, "targets"), "add", native_target)
    _ = call_method(read_attr(selected_owner, "targets"), "add", selected_target)
    attrs: dict[str, object] = {
        "probe": ModelMultipleChoiceFilter(
            field_name="targets",
            queryset=target._default_manager.all(),
            to_field_name="code",
            exclude=excluded,
        ),
        "Meta": type("Meta", (), {"model": owner, "fields": ["name"]}),
    }
    stock = type("NativeConfiguredChoice", (StockFilterSet,), dict(attrs))
    raw = stock(data={"probe": [7]}, queryset=owner._default_manager.all())
    assert raw.is_valid(), raw.errors
    cleaned = call_method(read_attr(raw.form, "cleaned_data"), "__getitem__", "probe")
    assert [read_attr(row, "pk") for row in list_of(cleaned)] == [
        read_attr(selected_target, "pk"),
    ]
    assert list(raw.qs.order_by("name").values_list("name", flat=True)) == stock_rows
    child = type(
        "ConfiguredChoiceChild",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": target, "fields": []})},
    )
    attrs["hop"] = RelatedFilter(child, field_name="targets")
    filters = type("ConfiguredChoiceFilters", (FilterSet,), dict(attrs))
    rows_node(target, (lambda rows: rows.exclude(name="native-target")) if hidden else None)
    schema = _schema(filters, owner, "name")
    payload = _post(schema, "name", {"where": {"probe": [7]}})
    assert _answer(payload) == expected, payload


_SELF_EXCLUDED = ["selected-owner", "target-eight", "target-seven"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "excluded",
        "hidden",
        "stock_rows",
        "expected",
    ),
    [
        pytest.param(False, False, ["native-owner"], ["native-owner"], id="include-visible"),
        pytest.param(False, True, ["native-owner"], [], id="include-hidden"),
        pytest.param(True, False, _SELF_EXCLUDED, _SELF_EXCLUDED, id="exclude-visible"),
        pytest.param(
            True,
            True,
            _SELF_EXCLUDED,
            ["native-owner", *_SELF_EXCLUDED],
            id="exclude-hidden",
        ),
    ],
)
def test_stock_self_m2m_choice_uses_native_configured_predicate_over_http(
    code_choice_tables: dict[str, type[Model]],
    stock_rows: list[str],
    expected: list[str],
    *,
    hidden: bool,
    excluded: bool,
) -> None:
    """An auto-created self-referential many-to-many compares the ``to_field_name`` value walked too.

    The walk through a ``RelatedFilter`` whose ``queryset`` hides the row the comparison
    names, or none, answers django-filter's comparison over the visible rows.
    """
    target = code_choice_tables["self"]
    native_target = target._default_manager.create(id=7, name="target-seven", code=8)
    selected_target = target._default_manager.create(id=8, name="target-eight", code=7)
    native_owner = target._default_manager.create(id=1, name="native-owner", code=100)
    selected_owner = target._default_manager.create(id=2, name="selected-owner", code=101)
    _ = call_method(read_attr(native_owner, "targets"), "add", native_target)
    _ = call_method(read_attr(selected_owner, "targets"), "add", selected_target)
    attrs: dict[str, object] = {
        "probe": ModelMultipleChoiceFilter(
            field_name="targets",
            queryset=target._default_manager.filter(pk__in=[7, 8]),
            to_field_name="code",
            exclude=excluded,
        ),
        "Meta": type("Meta", (), {"model": target, "fields": ["name"]}),
    }
    stock = type("NativeSelfConfiguredChoice", (StockFilterSet,), dict(attrs))
    raw = stock(data={"probe": [7]}, queryset=target._default_manager.all())
    assert raw.is_valid(), raw.errors
    cleaned = call_method(read_attr(raw.form, "cleaned_data"), "__getitem__", "probe")
    assert [read_attr(row, "pk") for row in list_of(cleaned)] == [read_attr(selected_target, "pk")]
    assert list(raw.qs.order_by("name").values_list("name", flat=True)) == stock_rows
    child = type(
        "SelfConfiguredChoiceChild",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": target, "fields": []})},
    )
    attrs["hop"] = RelatedFilter(
        child,
        field_name="targets",
        queryset=target._default_manager.exclude(pk=read_attr(native_target, "pk"))
        if hidden
        else target._default_manager.all(),
    )
    filters = type("SelfConfiguredChoiceFilters", (FilterSet,), dict(attrs))
    schema = _schema(filters, target, "name")
    payload = _post(schema, "name", {"where": {"probe": [7]}})
    assert _answer(payload) == expected, payload


#: ``(walk, excluded) -> periodicals`` the request answers: the stock rows wherever the
#: issue the comparison names stays visible; hiding issue 7, the inclusion matches none and
#: the exclusion every periodical.
_REVERSE_KEY_ANSWERS: dict[tuple[str, bool], list[str]] = {
    ("unwalked", False): ["native"],
    ("unwalked", True): ["other", "selected"],
    ("related-filter", False): ["native"],
    ("related-filter", True): ["other", "selected"],
    ("hiding-another-issue", False): ["native"],
    ("hiding-another-issue", True): ["other", "selected"],
    ("hiding-the-compared-issue", False): [],
    ("hiding-the-compared-issue", True): ["native", "other", "selected"],
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("excluded", "stock"),
    [
        pytest.param(False, ["native"], id="include"),
        pytest.param(True, ["other", "selected"], id="exclude"),
    ],
)
@pytest.mark.parametrize(
    "walk",
    [
        "unwalked",
        "related-filter",
        "hiding-another-issue",
        "hiding-the-compared-issue",
    ],
)
@pytest.mark.parametrize(
    "to_field_name",
    [
        None,
        "pk",
        "number",
        "title",
    ],
    ids=[
        "unset",
        "pk",
        "number",
        "title",
    ],
)
def test_a_reverse_key_choice_answers_what_django_filter_compares_walked_or_not(
    to_field_name: str | None,
    walk: str,
    stock: list[str],
    *,
    excluded: bool,
) -> None:
    """``field_name="issues"`` answers one comparison at the root and walked, whatever ``to_field_name``.

    Issue 7 (number and title 8) belongs to ``native``, issue 8 (number and title 7) to
    ``selected``: key 7 cleans to issue 7, or by ``number`` or ``title`` to issue 8, whose
    ``number`` or ``title`` django-filter then compares with the issue key, naming issue 7
    again (``title`` is also a method of the text it holds, so it is read once). The root (no
    hop, no hiding type) and the walk (a ``RelatedFilter``, or an ``Issue`` type hiding another
    issue) answer the stock rows; a type hiding issue 7 leaves no visible issue the comparison
    names.
    """
    periodicals = {
        name: models.Periodical.objects.create(name=name)
        for name in ("native", "other", "selected")
    }
    for pk, owner, number in ((7, "native", 8), (8, "selected", 7), (9, "other", 9)):
        models.Issue.objects.create(
            id=pk,
            periodical=periodicals[owner],
            number=number,
            title=str(number),
        )
    value = ["7"] if to_field_name == "title" else [7]
    attrs: dict[str, object] = {
        "probe": ModelMultipleChoiceFilter(
            field_name="issues",
            queryset=models.Issue.objects.all(),
            to_field_name=to_field_name,
            exclude=excluded,
        ),
        "Meta": type("Meta", (), {"model": models.Periodical, "fields": ["name"]}),
    }
    assert _stock_names(attrs, models.Periodical.objects.all(), value) == stock
    if walk == "related-filter":
        child = type(
            "IssueChoiceChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": models.Issue, "fields": []})},
        )
        attrs["hop"] = RelatedFilter(child, field_name="issues")
        rows_node(models.Issue)
    if walk.startswith("hiding"):
        hidden = 7 if walk == "hiding-the-compared-issue" else 9
        rows_node(models.Issue, lambda rows: rows.exclude(pk=hidden))
    filters = type("IssueChoiceFilters", (FilterSet,), attrs)
    schema = _schema(filters, models.Periodical, "name")
    payload = _post(schema, "name", {"where": {"probe": value}})
    assert _answer(payload) == _REVERSE_KEY_ANSWERS[walk, excluded], payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("walk", ["unwalked", "related-filter", "hiding"])
@pytest.mark.parametrize(
    ("to_field_name", "expected"),
    [
        pytest.param(None, ["first-owner"], id="unset"),
        pytest.param("pk", ["matched-owner"], id="pk"),
        pytest.param("code", ["matched-owner"], id="code"),
    ],
)
def test_a_choice_across_a_to_field_key_answers_what_django_filter_compares_walked_or_not(
    choice_key_tables: dict[str, type[Model]],
    to_field_name: str | None,
    expected: list[str],
    walk: str,
) -> None:
    """A many-to-many keyed on ``code`` compares what django-filter's predicate builds.

    Row 7 (code 101) links ``first-owner``, row 8 (code 7) ``matched-owner``. Unset, key 7
    cleans to row 7 and the relation compares its ``code``; by ``pk`` django-filter compares
    7 itself, and by ``code`` the cleaned row 8's ``code``, with the key column ``code``: row
    8. Row 9 (code 301) links ``bare-owner`` and no value names it. The root, the walk
    through a ``RelatedFilter`` and the walk under target types hiding row 9 answer the stock
    rows.
    """
    descendant, owner = choice_key_tables["descendant"], choice_key_tables["owner"]
    grandchild = choice_key_tables["grandchild"]
    rows = [
        grandchild._default_manager.create(id=7, name="first", serial=201, code=101),
        grandchild._default_manager.create(id=8, name="matched", serial=7, code=7),
        grandchild._default_manager.create(id=9, name="hidden", serial=301, code=301),
    ]
    for name, onto in zip(("first-owner", "matched-owner", "bare-owner"), rows, strict=True):
        row = owner._default_manager.create(name=name)
        _ = call_method(read_attr(row, "own_key"), "add", onto)
    attrs: dict[str, object] = {
        "probe": ModelMultipleChoiceFilter(
            field_name="own_key",
            queryset=descendant._default_manager.all(),
            to_field_name=to_field_name,
        ),
        "Meta": type("Meta", (), {"model": owner, "fields": ["name"]}),
    }
    assert _stock_names(attrs, owner._default_manager.all(), [7]) == expected
    if walk == "related-filter":
        child = type(
            "ToFieldChoiceChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": descendant, "fields": []})},
        )
        attrs["hop"] = RelatedFilter(child, field_name="own_key")
    for target in (choice_key_tables["ancestor"], descendant):
        rows_node(target, (lambda rows: rows.exclude(name="hidden")) if walk == "hiding" else None)
    filters = type("ToFieldChoiceFilters", (FilterSet,), attrs)
    payload = _post(_schema(filters, owner, "name"), "name", {"where": {"probe": [7]}})
    assert _answer(payload) == expected, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("walk", ["unwalked", "related-filter", "hiding-another-target"])
def test_a_text_keyed_choice_by_a_column_named_like_a_text_method_answers_what_stock_compares(
    code_choice_tables: dict[str, type[Model]],
    walk: str,
) -> None:
    """A text primary key compared with a ``title`` value reads ``title`` once.

    ``to_field_name="title"`` cleans ``"a"`` to target ``b`` (title ``"a"``), whose ``title``
    django-filter compares with the text key, naming target ``a``. ``title`` is also a method
    of the text the key holds, so a second read would hand Django a bound method: the root, the
    walk through a ``RelatedFilter`` and the walk under a type hiding target ``c`` answer stock.
    """
    target, owner = code_choice_tables["text_target"], code_choice_tables["text_owner"]
    for code, title, name in (("a", "b", "native"), ("b", "a", "selected"), ("c", "c", "other")):
        row = owner._default_manager.create(name=f"{name}-owner")
        onto = target._default_manager.create(code=code, title=title, name=f"target-{code}")
        _ = call_method(read_attr(row, "targets"), "add", onto)
    attrs: dict[str, object] = {
        "probe": ModelMultipleChoiceFilter(
            field_name="targets",
            queryset=target._default_manager.all(),
            to_field_name="title",
        ),
        "Meta": type("Meta", (), {"model": owner, "fields": ["name"]}),
    }
    assert _stock_names(attrs, owner._default_manager.all(), ["a"]) == ["native-owner"]
    if walk == "related-filter":
        child = type(
            "TextChoiceChild",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": target, "fields": []})},
        )
        attrs["hop"] = RelatedFilter(child, field_name="targets")
    rows_node(target, (lambda rows: rows.exclude(code="c")) if walk.startswith("hiding") else None)
    filters = type("TextChoiceFilters", (FilterSet,), attrs)
    payload = _post(_schema(filters, owner, "name"), "name", {"where": {"probe": ["a"]}})
    assert _answer(payload) == ["native-owner"], payload

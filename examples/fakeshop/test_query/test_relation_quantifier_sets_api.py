"""A consumer set's quantified and flagged branches: paths, child forms, gates, hooks and refusals.

Test-local filter sets, sync and async, over what the shipped schema declares none of: a branch
whose ``field_name`` crosses two relations, one over a ``GenericRelation``, a flag over a reverse
one-to-one and over a NULL foreign key, a child set with a checkbox or a ``required`` filter, a
``queryset=`` that is sliced, ``distinct()`` or ``union()``, permission gates on each set, and an
input a Python caller builds by hand. The target type's ``get_queryset`` is an ``async def`` on the
async view, so every row there reads a hook only the event loop can run.
"""

import re
from collections import OrderedDict
from collections.abc import Callable, Mapping

import pytest
import strawberry
from apps.library import models
from asgiref.sync import async_to_sync
from django import forms
from django.db import connection
from django.db.models import F, Manager, Model, QuerySet, Window
from django.db.models.functions import RowNumber
from django.http import HttpRequest
from django.test.utils import CaptureQueriesContext
from django_filters import BooleanFilter, CharFilter, Filter
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_at,
    json_str,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from django_strawberry_framework.testing import AsyncTestClient

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db]

_MOUNT = SchemaMount(
    __name__,
    "graphql-quantifier-sets/",
    async_route="graphql-quantifier-sets-async/",
)
urlpatterns = _MOUNT.urlpatterns

#: The child input ``P`` stands for in a row's ``where``.
_CODE_P = '{ code: { exact: "P" } }'

_transports = pytest.mark.parametrize("transport", ["sync", "async"])


def _set(name: str, model: type[Model], fields: object, **body: object) -> type[FilterSet]:
    """Declare one filter set over ``model``."""
    meta = type("Meta", (), {"model": model, "fields": fields})
    return type(name, (FilterSet,), {**body, "Meta": meta})


def _type(
    model: type[Model],
    transport: str,
    hidden: Mapping[str, object],
    *,
    filterset: type[FilterSet] | None = None,
    reads: list[str] | None = None,
    fields: tuple[str, ...] = ("id",),
) -> type[DjangoType]:
    """Register ``model``'s type, whose hook hides ``hidden`` and records its reads in ``reads``."""

    def visible(queryset: QuerySet[Model]) -> QuerySet[Model]:
        if reads is not None:
            reads.append(model.__name__)
        return queryset.exclude(**hidden) if hidden else queryset

    def get_queryset(
        cls: type[object],
        queryset: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        return visible(queryset)

    async def aget_queryset(
        cls: type[object],
        queryset: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        return visible(queryset)

    return make_django_type(
        f"{model.__name__}QuantifiedType",
        model,
        fields,
        meta_extra=None if filterset is None else {"filterset_class": filterset},
        namespace_extra={
            "get_queryset": classmethod(aget_queryset if transport == "async" else get_queryset),
        },
    )


def _post(schema: DjangoSchema, document: str, transport: str) -> JSONObject:
    """Post ``document`` to ``schema`` on the ``transport`` view."""
    with _MOUNT.serving(schema):
        if transport == "async":
            result = async_to_sync(AsyncTestClient().query)(
                document,
                assert_no_errors=False,
                url="/graphql-quantifier-sets-async/",
            )
            return response_json(result.response)
        return graphql_payload(document, url="/graphql-quantifier-sets/")


def _served(row_type: type[DjangoType]) -> DjangoSchema:
    """Finalize the registered types and serve ``row_type``'s filtered rows as ``rows``."""
    finalize_django_types()
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"rows": DjangoConnection[row_type]},
                "rows": DjangoConnectionField(row_type),
            },
        ),
    )
    return DjangoSchema(query=query, config=strawberry_config())


def _asking(where: str, label: str = "name") -> str:
    """The document asking for the ``label`` of each row ``where`` keeps."""
    return f"{{ rows(filter: {where}) {{ edges {{ node {{ {label} }} }} }} }}"


def _rows(names: list[str], label: str = "name") -> JSONObject:
    return {"data": {"rows": {"edges": [{"node": {label: name}} for name in names]}}}


#: The branches each path's world seeds, in primary-key order.
_WORLD = [
    "match",
    "both",
    "beside",
    "miss",
    "hidden",
    "empty",
]

#: The child values each of those branches reaches; ``hid`` is one the viewer cannot see.
_REACHED = (
    ("x",),
    ("x", "y"),
    ("x", "hid"),
    ("y",),
    ("hid",),
    (),
)


def _reach_through_shelves(branch: models.Branch, value: str) -> None:
    """Give ``branch`` a book two hops away, on a ``secret`` shelf when it is to be hidden."""
    shelf = models.Shelf.objects.create(
        code=f"{branch.name}-{value}",
        topic="secret" if value == "hid" else "general",
        branch=branch,
    )
    _ = models.Book.objects.create(title="y" if value == "hid" else value, shelf=shelf)


def _reach_by_tag(branch: models.Branch, value: str) -> None:
    """Give ``branch`` a tag through its ``GenericRelation``."""
    branch.tags.create(tag=value)


_Reach = Callable[[models.Branch, str], None]

#: How each path's child row is seeded, its ``field_name``, and the child model and column.
_PATHS: dict[str, tuple[_Reach, str, type[Model], str]] = {
    "two-hops": (
        _reach_through_shelves,
        "shelves__books",
        models.Book,
        "title",
    ),
    "generic": (
        _reach_by_tag,
        "tags",
        models.TaggedItem,
        "tag",
    ),
}


@_transports
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param(
            "{ some: {} }",
            [
                "match",
                "both",
                "beside",
                "miss",
            ],
            id="some-empty",
        ),
        pytest.param("{ none: {} }", ["hidden", "empty"], id="none-empty"),
        pytest.param("{ every: {} }", _WORLD, id="every-empty"),
        pytest.param("{ some: X }", ["match", "both", "beside"], id="some"),
        pytest.param("{ none: X }", ["miss", "hidden", "empty"], id="none"),
        pytest.param(
            "{ every: X }",
            [
                "match",
                "beside",
                "hidden",
                "empty",
            ],
            id="every",
        ),
        pytest.param("{ some: X, every: X }", ["match", "beside"], id="some-and-every"),
    ],
)
def test_a_quantifier_reads_the_visible_children_its_path_reaches(
    where: str,
    expected: list[str],
    path: str,
    transport: str,
) -> None:
    """A child behind a hidden intermediate row, or hidden itself, is no child on any path."""
    reach, field_name, child_model, column = _PATHS[path]
    child = _set("ReachedFilter", child_model, {column: ["exact"]})
    parent = _set(
        "ReachingFilter",
        models.Branch,
        {"name": ["exact"]},
        reached=RelatedFilter(child, field_name=field_name),
    )
    _ = _type(models.Shelf, transport, {"topic": "secret"})
    _ = _type(models.Book, transport, {})
    _ = _type(models.TaggedItem, transport, {"tag": "hid"})
    schema = _served(_type(models.Branch, transport, {}, filterset=parent, fields=("name",)))
    for name, values in zip(_WORLD, _REACHED, strict=True):
        branch = models.Branch.objects.create(name=name, city="Boston")
        for value in values:
            reach(branch, value)

    leaf = f'{{ {column}: {{ exact: "x" }} }}'
    document = _asking(f"{{ reached: {where.replace('X', leaf)} }}")
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, document, transport)

    assert payload == _rows(expected), payload
    assert len([sql for sql in captured_sql(captured) if '"library_' in sql]) == 1


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ cardIsNull: true }", ["blocked", "cardless"], id="true"),
        pytest.param("{ cardIsNull: false }", ["carded"], id="false"),
        pytest.param("{ not: { cardIsNull: true } }", ["carded"], id="not-true"),
        pytest.param("{ card: {} }", ["carded", "blocked", "cardless"], id="empty-branch"),
        pytest.param(
            '{ or: [{ card: {} }, { name: { exact: "cardless" } }] }',
            ["cardless"],
            id="empty-branch-in-or",
        ),
    ],
)
def test_a_flag_over_a_reverse_one_to_one_reads_the_visible_row(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """A patron whose card is hidden answers as one with none."""
    card = _set("CardFilter", models.MembershipCard, {"barcode": ["exact"]})
    patron = _set(
        "PatronFilter",
        models.Patron,
        {"name": ["exact"]},
        card=RelatedFilter(card, field_name="card"),
    )
    _ = _type(models.MembershipCard, transport, {"barcode": "hid"})
    schema = _served(_type(models.Patron, transport, {}, filterset=patron, fields=("name",)))
    for name, barcode in (("carded", "ok"), ("blocked", "hid"), ("cardless", None)):
        holder = models.Patron.objects.create(name=name)
        if barcode is not None:
            _ = models.MembershipCard.objects.create(patron=holder, barcode=barcode)

    payload = _post(schema, _asking(where), transport)
    assert payload == _rows(expected), payload


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ secondHouseIsNull: true }", ["blocked", "single"], id="true"),
        pytest.param("{ secondHouseIsNull: false }", ["shared"], id="false"),
        pytest.param(
            "{ not: { secondHouseIsNull: false } }",
            ["blocked", "single"],
            id="not-false",
        ),
        pytest.param(
            '{ secondHouse: { name: { exact: "Orbit" } } }',
            ["shared"],
            id="named-branch",
        ),
        pytest.param(
            '{ secondHouse: { name: { exact: "Orbit" } }, secondHouseIsNull: true }',
            [],
            id="named-branch-and-flag",
        ),
    ],
)
def test_a_flag_over_a_null_foreign_key_reads_the_visible_row(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """A stored NULL and a key to a hidden row both answer ``true``, under the branch's own name."""
    house = _set("HouseFilter", models.Publisher, {"name": ["exact"]})
    edition = _set(
        "EditionFilter",
        models.Edition,
        {"imprint": ["exact"]},
        second_house=RelatedFilter(house, field_name="publisher_2"),
    )
    _ = _type(models.Publisher, transport, {"name": "Hidden"})
    schema = _served(_type(models.Edition, transport, {}, filterset=edition, fields=("imprint",)))
    houses = {
        name: models.Publisher.objects.create(name=name, house_code=name.upper())
        for name in ("Orbit", "Hidden")
    }
    for isbn, imprint, second in (
        ("1", "shared", houses["Orbit"]),
        ("2", "blocked", houses["Hidden"]),
        ("3", "single", None),
    ):
        _ = models.Edition.objects.create(
            isbn_13=isbn,
            imprint=imprint,
            publisher=houses["Orbit"],
            publisher_2=second,
        )

    payload = _post(schema, _asking(where, "imprint"), transport)
    assert payload == _rows(expected, "imprint"), payload


def _keep_flagged(
    self: object,
    queryset: QuerySet[Model],
    name: str,
    value: object,
) -> QuerySet[Model]:
    """Keep the ``flag`` shelves, or every other one: an omitted checkbox cleans to ``False``."""
    del self, name
    return queryset.filter(topic="flag") if value else queryset.exclude(topic="flag")


def _shelf_world() -> None:
    """Seed ``alpha`` (a flagged and a plain shelf), ``beta`` (a hidden one), ``gamma``, ``delta``."""
    for name, shelves in (
        ("alpha", (("F", "flag"), ("P", "plain"))),
        ("beta", (("S", "secret"),)),
        ("gamma", ()),
        ("delta", (("D", "flag"),)),
    ):
        branch = models.Branch.objects.create(name=name, city="Boston")
        for code, topic in shelves:
            _ = models.Shelf.objects.create(code=code, topic=topic, branch=branch)


def _shelves_schema(
    transport: str,
    child: Mapping[str, object],
    *,
    reads: list[str] | None = None,
    queryset: object = None,
    **parent: object,
) -> DjangoSchema:
    """Serve branches whose ``shelves`` branch reaches a shelf set with ``child``'s attributes."""
    shelf = _set("ShelfFilter", models.Shelf, {"code": ["exact"]}, **child)
    branch = _set(
        "BranchFilter",
        models.Branch,
        {"name": ["exact"]},
        shelves=RelatedFilter(shelf, field_name="shelves", queryset=queryset),
        **parent,
    )
    _ = _type(models.Shelf, transport, {"topic": "secret"}, reads=reads)
    return _served(_type(models.Branch, transport, {}, filterset=branch, fields=("name",)))


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ some: {} }", ["alpha", "delta"], id="some-empty"),
        pytest.param("{ none: {} }", ["beta", "gamma"], id="none-empty"),
        pytest.param("{ some: { code: null } }", ["alpha", "delta"], id="some-null-leaf"),
        pytest.param(
            "{ every: {} }",
            [
                "alpha",
                "beta",
                "gamma",
                "delta",
            ],
            id="every-empty",
        ),
        pytest.param("{ some: P }", ["alpha"], id="some"),
        pytest.param("{ none: P }", ["beta", "gamma", "delta"], id="none"),
        pytest.param("{ every: P }", ["beta", "gamma"], id="every"),
        pytest.param("{ some: { flagged: { exact: true } } }", ["alpha", "delta"], id="flagged"),
        pytest.param(
            "{ every: { flagged: { exact: true } } }",
            ["beta", "gamma", "delta"],
            id="all",
        ),
    ],
)
def test_a_child_checkbox_acts_only_in_a_child_input_that_names_a_field(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """``{}`` never builds the child form, so its unnamed checkbox drops no shelf.

    Named beside ``code``, it does: ``every: {code: P}`` asks each shelf for code ``P`` and
    for no flag, which ``alpha``'s flagged shelf fails.
    """
    schema = _shelves_schema(
        transport,
        {
            "keep_flagged": _keep_flagged,
            "flagged": BooleanFilter(method="keep_flagged", widget=forms.CheckboxInput),
        },
    )
    _shelf_world()

    document = _asking(f"{{ shelves: {where.replace('P', _CODE_P)} }}")
    payload = _post(schema, document, transport)
    assert payload == _rows(expected), payload


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ some: {} }", ["alpha", "delta"], id="some"),
        pytest.param("{ none: {} }", ["beta", "gamma"], id="none"),
        pytest.param(
            "{ every: {} }",
            [
                "alpha",
                "beta",
                "gamma",
                "delta",
            ],
            id="every",
        ),
        pytest.param(
            "{}",
            [
                "alpha",
                "beta",
                "gamma",
                "delta",
            ],
            id="empty-wrapper",
        ),
    ],
)
def test_a_child_input_naming_nothing_asks_no_required_filter(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """The child's ``required`` filter is a rule of its form, which an empty input never builds."""
    schema = _shelves_schema(transport, {"must": CharFilter(field_name="topic", required=True)})
    _shelf_world()

    payload = _post(schema, _asking(f"{{ shelves: {where} }}"), transport)
    assert payload == _rows(expected), payload


@_transports
@pytest.mark.parametrize("operator", ["some", "none", "every"])
def test_a_named_child_input_answers_for_its_required_filter_under_the_operator(
    operator: str,
    transport: str,
) -> None:
    """Naming ``code`` builds the child form, whose unnamed ``required`` filter refuses."""
    schema = _shelves_schema(transport, {"must": CharFilter(field_name="topic", required=True)})
    _shelf_world()

    where = f'{{ shelves: {{ {operator}: {{ code: {{ exact: "P" }} }} }} }}'
    payload = _post(schema, _asking(where), transport)
    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {
            f"shelves__{operator}__must": [
                {"message": "This field is required.", "code": "required"},
            ],
        },
    }, payload


def _shelves_by_code() -> QuerySet[models.Shelf]:
    return models.Shelf.objects.order_by("code")


#: Each ``queryset=`` admitting the shelves coded ``D`` and ``F``, of the four seeded.
_ADMITTED: dict[str, Callable[[HttpRequest | None], QuerySet[models.Shelf]]] = {
    "sliced": lambda _request: _shelves_by_code()[:2],
    "distinct": lambda _request: _shelves_by_code().filter(topic="flag").distinct(),
    "union": lambda _request: models.Shelf.objects.filter(code="D").union(
        models.Shelf.objects.filter(code="F"),
    ),
}


@_transports
@pytest.mark.parametrize("admitted", _ADMITTED)
@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        pytest.param("some", ["delta"], id="some"),
        pytest.param("none", ["alpha", "beta", "gamma"], id="none"),
        pytest.param("every", ["beta", "gamma", "delta"], id="every"),
    ],
)
def test_a_quantifier_reads_the_rows_a_sliced_or_combined_queryset_admits(
    operator: str,
    expected: list[str],
    admitted: str,
    transport: str,
) -> None:
    """``alpha`` keeps its admitted ``F`` alone, so ``every`` fails on it and never on ``P``."""
    schema = _shelves_schema(transport, {}, queryset=_ADMITTED[admitted])
    _shelf_world()

    where = f'{{ shelves: {{ {operator}: {{ code: {{ exact: "D" }} }} }} }}'
    payload = _post(schema, _asking(where), transport)
    assert payload == _rows(expected), payload


@_transports
@pytest.mark.parametrize(
    ("where", "reads"),
    [
        pytest.param("{ shelves: null }", [], id="null"),
        pytest.param("{ shelves: {} }", [], id="empty-wrapper"),
        pytest.param("{ shelves: { some: null } }", [], id="null-operator"),
        pytest.param("{ shelves: { none: {} } }", ["Shelf"], id="none-empty"),
        pytest.param("{ shelves: { some: P, none: {}, every: P } }", ["Shelf"], id="three"),
        pytest.param(
            "{ or: [{ shelves: { some: P } }, { shelves: { every: P } }] }",
            ["Shelf"],
            id="two-arms",
        ),
    ],
)
def test_the_target_hook_runs_once_however_many_operators_read_it(
    where: str,
    reads: list[str],
    transport: str,
) -> None:
    """One ``get_queryset`` call and one statement per request; a wrapper holding no test reads none."""
    seen: list[str] = []
    schema = _shelves_schema(transport, {}, reads=seen)
    _shelf_world()

    document = _asking(where.replace("P", _CODE_P))
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, document, transport)

    assert "errors" not in payload, payload
    assert seen == reads
    assert len([sql for sql in captured_sql(captured) if '"library_' in sql]) == 1


@_transports
def test_every_asks_after_each_child_by_its_own_key(transport: str) -> None:
    """Each child is looked up among the matched rows, two correlated ``NOT EXISTS`` in one read.

    ``NOT IN`` over the matched rows answers the same, and PostgreSQL reruns it per child once
    they are too many to hash.
    """
    schema = _shelves_schema(transport, {})
    _shelf_world()

    where = f"{{ shelves: {{ every: {_CODE_P} }} }}"
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, _asking(where), transport)

    assert payload == _rows(["beta", "gamma"]), payload
    [sql] = [sql for sql in captured_sql(captured) if '"library_' in sql]
    assert sql.count("NOT EXISTS") == 2, sql
    assert re.search(r'NOT \("\w+"\."id" IN', sql) is None, sql


class _UnflaggedShelves(Manager[models.Shelf]):
    """A base manager that leaves out the flagged shelves."""

    @override
    def get_queryset(self) -> QuerySet[models.Shelf]:
        return super().get_queryset().exclude(topic="flag")


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param('{ some: { code: { exact: "F" } } }', ["alpha"], id="some"),
        pytest.param('{ none: { code: { exact: "F" } } }', ["beta", "gamma", "delta"], id="none"),
        pytest.param(
            '{ every: { not: { code: { exact: "zz" } } } }',
            [
                "alpha",
                "beta",
                "gamma",
                "delta",
            ],
            id="every",
        ),
    ],
)
def test_no_quantifier_reads_the_target_models_base_manager(
    where: str,
    expected: list[str],
    transport: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flagged shelf the base manager leaves out is still a related row under each operator."""
    schema = _shelves_schema(transport, {})
    _shelf_world()
    manager = _UnflaggedShelves()
    manager.model = models.Shelf
    monkeypatch.setitem(vars(models.Shelf._meta), "base_manager", manager)
    assert models.Shelf._base_manager.count() == 2

    payload = _post(schema, _asking(f"{{ shelves: {where} }}"), transport)
    assert payload == _rows(expected), payload


@_transports
@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        pytest.param("some", ["gamma"], id="some"),
        pytest.param("none", ["alpha", "beta", "delta"], id="none"),
        pytest.param("every", ["alpha", "beta", "delta"], id="every"),
    ],
)
def test_a_path_whose_first_hop_alone_is_to_many_takes_the_quantifiers(
    operator: str,
    expected: list[str],
    transport: str,
) -> None:
    """``gamma``'s two desks stand at ``P`` and at ``F``; no other branch has a desk."""
    shelf = _set("ShelfFilter", models.Shelf, {"code": ["exact"]})
    branch = _set(
        "BranchFilter",
        models.Branch,
        {"name": ["exact"]},
        desk_shelves=RelatedFilter(shelf, field_name="circulation_desks__shelf"),
    )
    _ = _type(models.Shelf, transport, {"topic": "secret"})
    schema = _served(_type(models.Branch, transport, {}, filterset=branch, fields=("name",)))
    _shelf_world()
    gamma = models.Branch.objects.get(name="gamma")
    for code in ("P", "F"):
        _ = models.CirculationDesk.objects.create(
            name=f"desk-{code}",
            branch=gamma,
            shelf=models.Shelf.objects.get(code=code),
        )

    where = f"{{ deskShelves: {{ {operator}: {_CODE_P} }} }}"
    payload = _post(schema, _asking(where), transport)
    assert payload == _rows(expected), payload


def _two_newest(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.order_by("-pk")[:2]


def _the_two_named(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.filter(code="P").union(rows.filter(code="D"))


def _newest_of_each_branch(rows: QuerySet[Model]) -> QuerySet[Model]:
    rank = Window(RowNumber(), partition_by=F("branch"), order_by=F("pk").desc())
    return rows.annotate(rank=rank).filter(rank=1)


@_transports
@pytest.mark.parametrize(
    "newest",
    [
        pytest.param(_two_newest, id="sliced"),
        pytest.param(_the_two_named, id="combined"),
        pytest.param(_newest_of_each_branch, id="ranked"),
    ],
)
def test_every_reads_the_rows_a_child_method_slices_combines_or_ranks(
    newest: Callable[[QuerySet[Model]], QuerySet[Model]],
    transport: str,
) -> None:
    """The matched rows are ``P`` and ``D``, so ``alpha``'s ``F`` fails and ``delta`` keeps."""

    def keep_newest(
        self: object,
        queryset: QuerySet[Model],
        name: str,
        value: object,
    ) -> QuerySet[Model]:
        del self, name, value
        return newest(queryset)

    child = {"keep_newest": keep_newest, "newest": BooleanFilter(method="keep_newest")}
    schema = _shelves_schema(transport, child)
    _shelf_world()

    where = "{ shelves: { every: { newest: { exact: true } } } }"
    payload = _post(schema, _asking(where), transport)
    assert payload == _rows(["beta", "gamma", "delta"]), payload


def _gate(label: str, fired: list[str]) -> Callable[[object, HttpRequest], None]:
    """A ``check_<field>_permission`` recording its call."""

    def check(self: object, request: HttpRequest) -> None:
        del self, request
        fired.append(label)

    return check


def _gated_sets(fired: list[str]) -> tuple[type[FilterSet], type[FilterSet]]:
    """A gated branch set and a gated shelf set, each a branch of the other."""
    book = _set(
        "BookFilter",
        models.Book,
        {"title": ["exact"]},
        check_title_permission=_gate("book.title", fired),
    )
    sets: dict[str, type[FilterSet]] = {}
    sets["shelf"] = _set(
        "ShelfFilter",
        models.Shelf,
        {"code": ["exact"]},
        books=RelatedFilter(book, field_name="books"),
        home=RelatedFilter(lambda: sets["branch"], field_name="branch"),
        check_code_permission=_gate("shelf.code", fired),
        check_books_permission=_gate("shelf.books", fired),
        check_home_permission=_gate("shelf.home", fired),
        check_home_is_null_permission=_gate("shelf.home_is_null", fired),
    )
    sets["branch"] = _set(
        "BranchFilter",
        models.Branch,
        {"name": ["exact"]},
        shelves=RelatedFilter(sets["shelf"], field_name="shelves"),
        check_shelves_permission=_gate("branch.shelves", fired),
        check_name_permission=_gate("branch.name", fired),
    )
    return sets["branch"], sets["shelf"]


@_transports
@pytest.mark.parametrize(
    ("root", "where", "gates"),
    [
        pytest.param("branch", "{ shelves: null }", [], id="null-wrapper"),
        pytest.param("branch", "{ shelves: {} }", ["branch.shelves"], id="empty-wrapper"),
        pytest.param(
            "branch",
            "{ shelves: { some: null } }",
            ["branch.shelves"],
            id="null-operator",
        ),
        pytest.param("branch", "{ shelves: { some: {} } }", ["branch.shelves"], id="some-empty"),
        pytest.param("branch", "{ shelves: { none: {} } }", ["branch.shelves"], id="none-empty"),
        pytest.param("branch", "{ shelves: { every: {} } }", ["branch.shelves"], id="every-empty"),
        pytest.param(
            "branch",
            "{ shelves: { some: P } }",
            ["shelf.code", "branch.shelves"],
            id="some",
        ),
        pytest.param(
            "branch",
            "{ shelves: { none: P } }",
            ["shelf.code", "branch.shelves"],
            id="none",
        ),
        pytest.param(
            "branch",
            "{ shelves: { every: P } }",
            ["shelf.code", "branch.shelves"],
            id="every",
        ),
        pytest.param(
            "branch",
            '{ shelves: { some: P, none: { books: { every: { title: { exact: "x" } } } } } }',
            [
                "shelf.code",
                "book.title",
                "shelf.books",
                "branch.shelves",
            ],
            id="two-operators",
        ),
        pytest.param("branch", "{ not: { shelves: {} } }", ["branch.shelves"], id="not-arm"),
        pytest.param("shelf", "{ home: null }", [], id="null-branch"),
        pytest.param("shelf", "{ home: {} }", ["shelf.home"], id="empty-branch"),
        pytest.param("shelf", "{ homeIsNull: null }", [], id="null-flag"),
        pytest.param("shelf", "{ homeIsNull: true }", ["shelf.home"], id="flag-true"),
        pytest.param("shelf", "{ homeIsNull: false }", ["shelf.home"], id="flag-false"),
        pytest.param(
            "shelf",
            '{ homeIsNull: false, home: { name: { exact: "alpha" } } }',
            ["branch.name", "shelf.home"],
            id="flag-beside-its-branch",
        ),
    ],
)
def test_each_shape_fires_its_child_gates_then_the_branch_gate_once(
    root: str,
    where: str,
    gates: list[str],
    transport: str,
) -> None:
    """Each operator's child gates fire in input order, then the gate under the declared name.

    A flag and an empty input name no child field, so they fire the branch's gate alone;
    ``check_home_is_null_permission`` names no declaration and never fires.
    """
    fired: list[str] = []
    branch, shelf = _gated_sets(fired)
    _ = _type(models.Book, transport, {})
    types = {
        "shelf": _type(models.Shelf, transport, {}, filterset=shelf, fields=("code",)),
        "branch": _type(models.Branch, transport, {}, filterset=branch, fields=("name",)),
    }
    schema = _served(types[root])

    document = _asking(where.replace("P", _CODE_P), "__typename")
    payload = _post(schema, document, transport)
    assert payload == _rows([]), payload
    assert fired == gates


@_transports
@pytest.mark.parametrize(
    "where",
    [
        pytest.param("{ shelves: {} }", id="empty-wrapper"),
        pytest.param("{ shelves: { none: {} } }", id="none-empty"),
        pytest.param('{ shelves: { every: { code: { exact: "P" } } } }', id="invalid-child"),
        pytest.param("{ not: { shelves: { some: {} } } }", id="not-arm"),
    ],
)
def test_a_denied_branch_answers_before_its_child_form_or_its_hook(
    where: str,
    transport: str,
) -> None:
    """The denial is the one error, though the child input would fail its ``required`` filter."""

    def deny(self: object, request: HttpRequest) -> None:
        del self, request
        raise GraphQLError("denied", extensions={"code": "DENIED"})

    seen: list[str] = []
    schema = _shelves_schema(
        transport,
        {"must": CharFilter(field_name="topic", required=True)},
        reads=seen,
        check_shelves_permission=deny,
    )

    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, _asking(where), transport)

    assert payload["data"] is None, payload
    assert json_str(payload, "errors", 0, "extensions", "code") == "DENIED"
    assert seen == []
    assert [sql for sql in captured_sql(captured) if '"library_' in sql] == []


@pytest.mark.parametrize(
    ("root", "where", "message"),
    [
        pytest.param(
            "branch",
            {"shelves": {"code": {"exact": "P"}}},
            "FilterSet BranchFilter: the branch 'shelves' takes {some, none, every}",
            id="leaf-without-an-operator",
        ),
        pytest.param(
            "branch",
            {"shelves": {"some": None, "all": None}},
            "FilterSet BranchFilter: the branch 'shelves' takes {some, none, every}",
            id="unknown-operator",
        ),
        pytest.param(
            "branch",
            {"shelves": [{"some": None}]},
            "FilterSet BranchFilter: the branch 'shelves' takes {some, none, every}",
            id="list-wrapper",
        ),
        pytest.param(
            "branch",
            {"shelves": "some"},
            "FilterSet BranchFilter: the branch 'shelves' takes {some, none, every}",
            id="text-wrapper",
        ),
        pytest.param(
            "shelf",
            {"home_is_null": "false"},
            "FilterSet ShelfFilter: the null test 'home_is_null' takes a bool, got a str",
            id="text-flag",
        ),
        pytest.param(
            "shelf",
            {"home_is_null": 1},
            "FilterSet ShelfFilter: the null test 'home_is_null' takes a bool, got a int",
            id="integer-flag",
        ),
    ],
)
def test_a_hand_built_input_of_another_shape_is_refused_before_any_gate(
    root: str,
    where: JSONObject,
    message: str,
) -> None:
    """``apply_sync`` over a plain dict refuses what the schema's input types would."""
    fired: list[str] = []
    branch, shelf = _gated_sets(fired)
    _ = _type(models.Book, "sync", {})
    _ = _type(models.Shelf, "sync", {}, filterset=shelf)
    _ = _type(models.Branch, "sync", {}, filterset=branch)
    finalize_django_types()
    filterset, model = (branch, models.Branch) if root == "branch" else (shelf, models.Shelf)

    def resolve(info: strawberry.Info[object, object], where: JSON) -> int:
        return filterset.apply_sync(where, model.objects.all(), info).count()

    query = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"kept": int}, "kept": strawberry.field(resolver=resolve)},
        ),
    )
    schema = DjangoSchema(
        query=query,
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    payload = _MOUNT.payload(
        schema,
        "query ($where: JSON!) { kept(where: $where) }",
        variables={"where": where},
    )
    assert payload["data"] is None, payload
    assert json_str(payload, "errors", 0, "message").startswith(message), payload
    assert fired == []


@_transports
def test_a_filter_named_like_a_flag_keeps_its_own_meaning_where_the_branch_is_dropped(
    transport: str,
) -> None:
    """A set whose ``get_filters()`` drops the branch publishes its own ``homeIsNull`` filter."""

    class ShelfFilter(FilterSet):
        home = RelatedFilter(lambda: branch, field_name="branch")
        home_is_null = CharFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = {"topic": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> "OrderedDict[str, Filter]":
            table = super().get_filters()
            del table["home"]
            return table

    branch = _set("BranchFilter", models.Branch, {"name": ["exact"]})
    _ = _type(models.Branch, transport, {}, filterset=branch)
    schema = _served(_type(models.Shelf, transport, {}, filterset=ShelfFilter, fields=("code",)))
    _shelf_world()

    document = _asking('{ homeIsNull: { exact: "P" } }', "code")
    payload = _post(schema, document, transport)
    assert payload == _rows(["P"], "code"), payload


@_transports
def test_a_branch_named_like_a_flag_is_a_branch(transport: str) -> None:
    """``home_is_null`` declared as a ``RelatedFilter`` takes the target's input, not a bool."""
    branch = _set("BranchFilter", models.Branch, {"name": ["exact"]})
    shelf = _set(
        "ShelfFilter",
        models.Shelf,
        {"topic": ["exact"]},
        home_is_null=RelatedFilter(branch, field_name="branch"),
    )
    _ = _type(models.Branch, transport, {}, filterset=branch)
    schema = _served(_type(models.Shelf, transport, {}, filterset=shelf, fields=("code",)))
    _shelf_world()

    document = _asking('{ homeIsNull: { name: { exact: "beta" } } }', "code")
    payload = _post(schema, document, transport)
    assert payload == _rows(["S"], "code"), payload


@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ branchIsNull: true }", ["D"], id="flag-true"),
        pytest.param(
            "{ branch: {} }",
            [
                "F",
                "P",
                "S",
                "D",
            ],
            id="empty-branch",
        ),
    ],
)
def test_a_sets_own_isnull_beside_its_branch_leaves_the_flag_to_the_branch(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """``Meta.fields``'s ``branch`` ``isnull`` is a form key of the head the branch publishes.

    The flag answers over the visible branches: ``D`` stands at the hidden ``delta``.
    """
    branch = _set("BranchFilter", models.Branch, {"name": ["exact"]})
    shelf = _set(
        "ShelfFilter",
        models.Shelf,
        {"code": ["exact"], "branch": ["isnull"]},
        branch=RelatedFilter(branch, field_name="branch"),
    )
    _ = _type(models.Branch, transport, {"name": "delta"}, filterset=branch)
    schema = _served(_type(models.Shelf, transport, {}, filterset=shelf, fields=("code",)))
    _shelf_world()

    payload = _post(schema, _asking(where, "code"), transport)
    assert payload == _rows(expected, "code"), payload

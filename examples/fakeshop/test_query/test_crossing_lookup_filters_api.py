"""A declared filter whose ``lookup_expr`` crosses a relation answers as its joined spelling.

``ListFilter(field_name="shelf", lookup_expr="tier__in")`` is Django's ``shelf__tier__in``,
and it answers as ``field_name="shelf__tier", lookup_expr="in"`` answers on every read
the package makes: its input keeps the declared token (``tierIn``) typed by the column
the path reaches, a value that column cannot hold is refused, each crossed hop's
target type scopes the rows the leaf compares, the crossed hop's target set fires the
gate of the column compared, and a to-many crossing answers valid input. Book rows are
plain; separate target types hide a ``secret`` shelf and a ``restricted`` branch from
anonymous viewers and show both to staff.

A crossing onto a related column named like a lookup (``CharFilter(field_name="shelf",
lookup_expr="exact")`` over a shelf column ``exact``, either relation direction) is that
column, as Django reads it: it publishes, answers the column's rows and fires that
column's gate. A transform registered on a column keeps Django's implicit ``exact``
under every spelling, under the package's and django-filter's ``FilterSet``.

A ``lookup_expr`` naming what only a queryset annotation holds (``lookup_expr="held"`` past
``shelf`` over rows annotating ``shelf__held``) is refused when the package's set publishes;
under a plain django-filter parent nothing publishes, so that spelling gets no cleaner and a
junk member answers the masked error, while ``field_name="shelf__held"`` cleans it.
"""

from collections.abc import Generator, Iterator
from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.library import models
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.db import connection
from django.db import models as db_models
from django.db.models import Model, QuerySet, Value
from django.db.models.functions import Length
from django.http import QueryDict
from django.test import Client
from django_filters import BooleanFilter, CharFilter, ModelChoiceFilter
from django_filters import FilterSet as StockFilterSet
from django_filters.filterset import BaseFilterSet
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_list,
    json_object,
    json_str,
)
from strawberry import relay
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
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import ArrayFilter, FilterSet, ListFilter, RelatedFilter
from django_strawberry_framework.utils._narrowing import call_method

if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = pytest.mark.usefixtures("private_registry")

#: The ``check_<name>_permission`` gates the crossed hop's target set fired, in order.
_GATES: list[str] = []


_MOUNT = SchemaMount(__name__, "graphql-crossing-lookups/")
urlpatterns = _MOUNT.urlpatterns


def _is_staff(info: strawberry.Info[object, object]) -> bool:
    # A raw ``FilterSet(data=...)`` scopes its hops with no ``info`` at all.
    context = getattr(info, "context", None)
    user = getattr(getattr(context, "request", None), "user", None)
    return bool(getattr(user, "is_staff", False))


class _GatedShelfFilter(FilterSet):
    """The crossed hop's target set; each gate records its column and admits."""

    class Meta:
        model = models.Shelf
        fields = {"tier": ["in"]}

    def check_tier_permission(self, request: object) -> None:
        del request
        _GATES.append("tier")

    def check_id_permission(self, request: object) -> None:
        del request
        _GATES.append("id")


class _CrossingBookFilter(FilterSet):
    """Book leaves crossing ``shelf``, each beside the spelling naming the path in full."""

    shelf = RelatedFilter(_GatedShelfFilter, field_name="shelf")
    shelf_tiers = ListFilter(field_name="shelf", lookup_expr="tier__in")
    control_tiers = ListFilter(field_name="shelf__tier", lookup_expr="in")
    branch_named = CharFilter(field_name="shelf", lookup_expr="branch__name")
    branch_missing = BooleanFilter(field_name="shelf", lookup_expr="branch__isnull")
    control_branch_missing = BooleanFilter(field_name="shelf__branch", lookup_expr="isnull")

    class Meta:
        model = models.Book
        fields = ()


class _CrossingBranchFilter(FilterSet):
    """A Branch leaf crossing the to-many ``shelves``."""

    shelf_tiers = ListFilter(field_name="shelves", lookup_expr="tier__in")

    class Meta:
        model = models.Branch
        fields = ()


class _LoggedCharFilter(CharFilter):
    """A ``CharFilter`` whose class-level ``filter`` override delegates to django-filter's."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        return super().filter(qs, value)


class _LoggedListFilter(ListFilter):
    """A ``ListFilter`` whose class-level ``filter`` override delegates to the package's."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        return super().filter(qs, value)


class _RawBookFilter(FilterSet):
    """A raw-form Book set crossing ``shelf`` through a delegating override."""

    branch_named = _LoggedCharFilter(field_name="shelf", lookup_expr="branch__name")

    class Meta:
        model = models.Book
        fields = ()


class _RawBranchFilter(FilterSet):
    """A raw-form Branch set crossing the to-many ``shelves`` through a delegating override."""

    shelf_tiers = _LoggedListFilter(field_name="shelves", lookup_expr="tier__in")

    class Meta:
        model = models.Branch
        fields = ()


def _raw_rows(
    filterset_class: type[FilterSet],
    queryset: QuerySet[Model],
    query: str,
) -> list[str]:
    """Run ``query`` as raw form data on a first instance of ``filterset_class``; its rows.

    No request is handed over: a raw construction scopes every hop as an anonymous viewer.
    """
    filterset = filterset_class(data=QueryDict(query), queryset=queryset)
    assert filterset.is_valid(), filterset.errors
    matched: QuerySet[Model] = filterset.qs
    return sorted(str(row) for row in matched)


def _schema() -> DjangoSchema:
    class VisibleBranch(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = _CrossingBranchFilter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Branch],
            info: strawberry.Info[object, object],
        ) -> QuerySet[models.Branch]:
            return queryset if _is_staff(info) else queryset.exclude(city="restricted")

    class VisibleShelf(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: strawberry.Info[object, object],
        ) -> QuerySet[models.Shelf]:
            return queryset if _is_staff(info) else queryset.exclude(topic="secret")

    class PlainBook(DjangoType):
        class Meta:
            model = models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)
            filterset_class = _CrossingBookFilter

    @strawberry.type
    class Query:
        books: DjangoConnection[PlainBook] = DjangoConnectionField(PlainBook)
        branches: DjangoConnection[VisibleBranch] = DjangoConnectionField(VisibleBranch)
        shelves: DjangoConnection[VisibleShelf] = DjangoConnectionField(VisibleShelf)

        @strawberry.field
        def raw_books(self, query: str) -> list[str]:
            del self
            return _raw_rows(_RawBookFilter, models.Book.objects.order_by("pk"), query)

        @strawberry.field
        def raw_branches(self, query: str) -> list[str]:
            del self
            return _raw_rows(_RawBranchFilter, models.Branch.objects.order_by("pk"), query)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _world() -> None:
    """One open branch with a visible upper and a secret lower shelf; one restricted middle shelf.

    No shelf's tier equals its key, so a tier compared as a key answers other rows.
    """
    open_branch = models.Branch.objects.create(name="open")
    restricted = models.Branch.objects.create(name="rest", city="restricted")
    visible = models.Shelf.objects.create(
        branch=open_branch,
        code="V",
        tier=models.Shelf.Tier.UPPER,
    )
    secret = models.Shelf.objects.create(
        branch=open_branch,
        code="S",
        topic="secret",
        tier=models.Shelf.Tier.LOWER,
    )
    held = models.Shelf.objects.create(
        branch=restricted,
        code="R",
        tier=models.Shelf.Tier.MIDDLE,
    )
    for shelf in (visible, secret, held):
        assert shelf.pk != shelf.tier
    for shelf, title in ((visible, "on-visible"), (secret, "on-secret"), (held, "on-restricted")):
        models.Book.objects.create(shelf=shelf, title=title)


@pytest.fixture
def staff() -> Iterator[Client]:
    """A client signed in as a staff user, who sees every shelf and branch."""
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    yield client
    client.logout()


def _post(
    schema: DjangoSchema,
    query: str,
    variables: JSONObject,
    client: Client,
) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            query,
            client=client,
            variables=variables,
            url="/graphql-crossing-lookups/",
        )


def _filter_type(schema: DjangoSchema, root: str) -> str:
    """Return the name of the ``filter`` argument's input type on the ``root`` connection."""
    result = schema.execute_sync(
        "{ __schema { queryType { fields { name args { name type { name } } } } } }",
    )
    assert result.errors is None, result.errors
    fields = json_list({"data": result.data}, "data", "__schema", "queryType", "fields")
    field = next(item for item in fields if json_str(item, "name") == root)
    argument = next(
        item for item in json_list(field, "args") if json_str(item, "name") == "filter"
    )
    return json_str(argument, "type", "name")


def _input_fields(schema: DjangoSchema, type_name: str) -> dict[str, JSONObject]:
    """Return each field of input type ``type_name`` by name, its type unwrapped two levels."""
    result = schema.execute_sync(
        "query($name: String!) { __type(name: $name) { inputFields { name type { kind name "
        "ofType { kind name ofType { kind name } } } } } }",
        variable_values={"name": type_name},
    )
    assert result.errors is None, result.errors
    fields = json_list({"data": result.data}, "data", "__type", "inputFields")
    return {json_str(item, "name"): json_object(item, "type") for item in fields}


def _rows(
    schema: DjangoSchema,
    root: str,
    label: str,
    where: JSONObject,
    client: Client,
) -> JSONObject:
    """Post ``where`` as the ``root`` connection's ``filter``; answer its labels or errors."""
    payload = _post(
        schema,
        f"query($where: {_filter_type(schema, root)}) "
        f"{{ {root}(filter: $where) {{ edges {{ node {{ {label} }} }} }} }}",
        {"where": where},
        client,
    )
    if "errors" in payload:
        return {"errors": [json_str(error, "message") for error in json_list(payload, "errors")]}
    edges = json_list(payload, "data", root, "edges")
    return {"rows": sorted(json_str(edge, "node", label) for edge in edges)}


@pytest.mark.django_db
def test_the_crossing_input_keeps_its_token_typed_as_the_crossed_column() -> None:
    """``tierIn`` is published as the declared token, its element the ``tier`` column's enum."""
    schema = _schema()
    fields = _input_fields(schema, _filter_type(schema, "books"))
    crossing = _input_fields(schema, json_str(fields["shelfTiers"], "name"))
    control = _input_fields(schema, json_str(fields["controlTiers"], "name"))

    assert list(crossing) == ["tierIn"]
    assert crossing["tierIn"] == control["in"]
    assert json_str(crossing["tierIn"], "ofType", "ofType", "name") == json_str(
        control["in"],
        "ofType",
        "ofType",
        "name",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["shelfTiers", "controlTiers"])
def test_a_value_the_crossed_column_cannot_hold_is_refused(key: str) -> None:
    """A member the ``tier`` column's enum does not name is a variable error, never a 500."""
    _world()
    lookup = "tierIn" if key == "shelfTiers" else "in"

    answer = _rows(_schema(), "books", "title", {key: {lookup: ["junk"]}}, Client())

    refusal = "Value 'junk' does not exist in 'VisibleBranchTierEnum' enum."
    assert answer == {
        "errors": [f"Variable '$where' has invalid value at .{key}.{lookup}[0]: {refusal}"],
    }


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["shelfTiers", "controlTiers"])
@pytest.mark.parametrize(
    ("member", "anonymous", "as_staff"),
    [
        pytest.param("MEMBER_3", ["on-visible"], ["on-visible"], id="visible-shelf"),
        pytest.param("MEMBER_1", [], ["on-secret"], id="hidden-shelf"),
    ],
)
def test_a_crossing_tier_matches_only_through_a_shelf_the_viewer_sees(
    key: str,
    member: str,
    anonymous: list[str],
    as_staff: list[str],
    staff: Client,
) -> None:
    """A hidden shelf's tier matches nothing for an anonymous viewer and its book for staff."""
    _world()
    schema = _schema()
    lookup = "tierIn" if key == "shelfTiers" else "in"
    where: JSONObject = {key: {lookup: [member]}}

    assert _rows(schema, "books", "title", where, Client()) == {"rows": anonymous}
    assert _rows(schema, "books", "title", where, staff) == {"rows": as_staff}


@pytest.mark.django_db
def test_a_crossing_branch_name_matches_nothing_through_a_hidden_branch(staff: Client) -> None:
    """``shelf`` + ``branch__name`` walks the ``branch`` hop: a restricted branch stays unseen."""
    _world()
    schema = _schema()
    where: JSONObject = {"branchNamed": {"branchName": "rest"}}

    assert _rows(schema, "books", "title", where, Client()) == {"rows": []}
    assert _rows(schema, "books", "title", where, staff) == {"rows": ["on-restricted"]}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("member", "anonymous", "as_staff"),
    [
        pytest.param("MEMBER_3", ["open"], ["open"], id="visible-shelf"),
        pytest.param("MEMBER_1", [], ["open"], id="hidden-shelf"),
        pytest.param("MEMBER_2", [], ["rest"], id="restricted-branch"),
    ],
)
def test_a_to_many_crossing_answers_valid_input(
    member: str,
    anonymous: list[str],
    as_staff: list[str],
    staff: Client,
) -> None:
    """``shelves`` + ``tier__in`` compares ``tier`` over the shelves each viewer sees."""
    _world()
    schema = _schema()
    where: JSONObject = {"shelfTiers": {"tierIn": [member]}}

    assert _rows(schema, "branches", "name", where, Client()) == {"rows": anonymous}
    assert _rows(schema, "branches", "name", where, staff) == {"rows": as_staff}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "lookup"),
    [("shelfTiers", "tierIn"), ("controlTiers", "in")],
)
def test_the_crossed_hop_fires_the_gate_of_the_column_it_compares(key: str, lookup: str) -> None:
    """The crossed ``shelf`` hop's target set fires ``check_tier_permission``, never the key's."""
    _world()
    _GATES.clear()

    answer = _rows(_schema(), "books", "title", {key: {lookup: ["MEMBER_3"]}}, Client())

    assert answer == {"rows": ["on-visible"]}
    assert _GATES == ["tier"]


@pytest.mark.django_db
@pytest.mark.parametrize("missing", [True, False])
def test_a_crossing_null_test_answers_as_its_joined_spelling(
    *,
    missing: bool,
    staff: Client,
) -> None:
    """``shelf`` + ``branch__isnull`` is the null test ``shelf__branch`` + ``isnull`` is.

    ``True`` also keeps a book reaching no visible branch (a hidden shelf, a restricted
    branch) for an anonymous viewer, as the flat null test over visible rows does.
    """
    _world()
    schema = _schema()
    fields = _input_fields(schema, _filter_type(schema, "books"))
    crossing_key = next(iter(_input_fields(schema, json_str(fields["branchMissing"], "name"))))
    control_key = next(
        iter(_input_fields(schema, json_str(fields["controlBranchMissing"], "name"))),
    )
    crossing: JSONObject = {"branchMissing": {crossing_key: missing}}
    control: JSONObject = {"controlBranchMissing": {control_key: missing}}

    for client in (Client(), staff):
        answer = _rows(schema, "books", "title", crossing, client)
        assert answer == _rows(schema, "books", "title", control, client)
        assert "errors" not in answer, answer
    assert _rows(schema, "books", "title", crossing, Client()) != _rows(
        schema,
        "books",
        "title",
        crossing,
        staff,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("root", "query", "rows"),
    [
        pytest.param("rawBooks", "branch_named=rest", [], id="restricted-branch-name"),
        pytest.param("rawBooks", "branch_named=open", ["on-visible"], id="open-name"),
        pytest.param("rawBranches", "shelf_tiers=3", ["open"], id="to-many-visible-shelf"),
        pytest.param("rawBranches", "shelf_tiers=1", [], id="to-many-hidden-shelf"),
        pytest.param("rawBranches", "shelf_tiers=2", ["rest"], id="to-many-visible-shelf-root"),
    ],
)
def test_a_delegating_override_crossing_a_relation_walks_it_on_raw_forms(
    root: str,
    query: str,
    rows: list[str],
) -> None:
    """A class-level ``filter`` override delegating to the shipped one walks the crossed hops.

    The first raw instance of a set holding it (``FilterSet(data=...)``, as
    ``DjangoFilterBackend`` builds one) compares ``branch__name`` only through shelves and
    branches an anonymous viewer sees, and a to-many crossing answers valid input on the
    visible shelves of the roots it is handed, as ``field_name="shelf__branch"`` /
    ``"shelves__tier"`` would.
    """
    _world()
    payload = _post(
        _schema(),
        f"query($q: String!) {{ {root}(query: $q) }}",
        {"q": query},
        Client(),
    )

    assert payload == {"data": {root: rows}}, payload


class _LookupNamedShelf(Model):
    """A shelf whose columns are named like the lookups ``exact`` and ``year``."""

    exact: "db_models.CharField[str | int | Combinable, str]" = db_models.CharField(max_length=20)
    year: "db_models.CharField[str | int | Combinable, str]" = db_models.CharField(max_length=20)

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_lookup_named_shelf"

    @override
    def __str__(self) -> str:
        return self.exact


class _LookupNamedBook(Model):
    """A book on a ``_LookupNamedShelf``, its columns named like the same lookups."""

    exact: "db_models.CharField[str | int | Combinable, str]" = db_models.CharField(max_length=20)
    year: "db_models.CharField[str | int | Combinable, str]" = db_models.CharField(max_length=20)
    shelf: "db_models.ForeignKey[_LookupNamedShelf | Combinable, _LookupNamedShelf]" = (
        db_models.ForeignKey(
            _LookupNamedShelf,
            related_name="named_books",
            on_delete=db_models.CASCADE,
        )
    )

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_lookup_named_book"

    @override
    def __str__(self) -> str:
        return self.exact


@pytest.fixture
def lookup_named_world(transactional_db: None) -> Generator[None, None, None]:
    """Create the two tables: a matching shelf and book (``"7"``, ``"1999"``) and another pair.

    No row's key equals a value compared, so a column compared as the relation's key
    answers no rows.
    """
    _ = transactional_db
    with connection.schema_editor() as editor:
        editor.create_model(_LookupNamedShelf)
        editor.create_model(_LookupNamedBook)
    try:
        for exact, year in (("7", "1999"), ("8", "2000")):
            shelf = _LookupNamedShelf.objects.create(exact=exact, year=year)
            _LookupNamedBook.objects.create(exact=exact, year=year, shelf=shelf)
        yield
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(_LookupNamedBook)
            editor.delete_model(_LookupNamedShelf)


def _lookup_named_schema(column: str, *, reverse: bool, denied: bool) -> DjangoSchema:
    """A root set whose ``crossing`` leaf's ``lookup_expr`` is ``column``, past ``shelf``.

    ``reverse`` crosses ``named_books`` from the shelf instead; ``denied`` refuses the
    ``exact`` gate.
    """
    source, target, relation = (
        (_LookupNamedShelf, _LookupNamedBook, "named_books")
        if reverse
        else (_LookupNamedBook, _LookupNamedShelf, "shelf")
    )

    class TargetFilter(FilterSet):
        class Meta:
            model = target
            fields = ()

        def check_exact_permission(self, request: object) -> None:
            del request
            _GATES.append("exact")
            if denied:
                raise GraphQLError("DENIED_EXACT")

        def check_year_permission(self, request: object) -> None:
            del request
            _GATES.append("year")

        def check_id_permission(self, request: object) -> None:
            del request
            _GATES.append("id")

    class RootFilter(FilterSet):
        related = RelatedFilter(TargetFilter, field_name=relation)
        crossing = CharFilter(field_name=relation, lookup_expr=column)

        class Meta:
            model = source
            fields = ()

    class TargetType(DjangoType):
        class Meta:
            model = target
            fields = ("id", "exact")

    class RootType(DjangoType):
        class Meta:
            model = source
            fields = ("id", "exact")
            filterset_class = RootFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        rows: DjangoConnection[RootType] = DjangoConnectionField(RootType)

        @strawberry.field
        def raw(self, info: strawberry.Info[object, object], where: JSON) -> list[str]:
            del self
            matched = RootFilter.apply_sync(where, source._default_manager.all(), info)
            return list(matched.values_list("exact", flat=True))

    finalize_django_types()
    return DjangoSchema(query=Query, types=[TargetType], config=strawberry_config())


@pytest.mark.usefixtures("lookup_named_world")
@pytest.mark.parametrize(
    (
        "column",
        "value",
        "reverse",
        "denied",
        "raw",
    ),
    [
        pytest.param("exact", "7", False, False, False, id="exact-forward"),
        pytest.param("exact", "7", True, False, False, id="exact-reverse"),
        pytest.param("exact", "7", True, False, True, id="exact-reverse-raw"),
        pytest.param("exact", "7", False, True, True, id="exact-forward-raw-denied"),
        pytest.param("year", "1999", False, False, False, id="year-forward"),
    ],
)
def test_a_crossing_onto_a_column_named_like_its_lookup_compares_that_column(
    *,
    column: str,
    value: str,
    reverse: bool,
    denied: bool,
    raw: bool,
) -> None:
    """``shelf`` + ``exact`` over a column ``exact`` publishes, matches it and fires its gate.

    ``year`` (a transform's name) over a column ``year`` reads the same way.
    """
    schema = _lookup_named_schema(column, reverse=reverse, denied=denied)
    assert f"{column}: String" in schema.as_str()
    _GATES.clear()

    if raw:
        payload = _post(
            schema,
            "query($where: JSON!) { raw(where: $where) }",
            {"where": {"crossing": value}},
            Client(),
        )
    else:
        payload = _post(
            schema,
            f'{{ rows(filter: {{crossing: {{{column}: "{value}"}}}}) '
            "{ edges { node { exact } } } }",
            {},
            Client(),
        )

    if denied:
        assert json_str(json_list(payload, "errors")[0], "message") == "DENIED_EXACT"
    elif raw:
        assert payload == {"data": {"raw": ["7"]}}
    else:
        assert payload == {"data": {"rows": {"edges": [{"node": {"exact": "7"}}]}}}
    assert [column] == _GATES


def _related_row_schema(*, denied: bool) -> DjangoSchema:
    """A book set whose relation filters take a shelf row, over a shelf column named ``exact``.

    ``shelf`` is the generated GlobalID filter, ``chosen`` a ``ModelChoiceFilter``;
    ``denied`` refuses the ``id`` gate.
    """

    class ShelfFilter(FilterSet):
        class Meta:
            model = _LookupNamedShelf
            fields = ()

        def check_exact_permission(self, request: object) -> None:
            del request
            _GATES.append("exact")

        def check_id_permission(self, request: object) -> None:
            del request
            _GATES.append("id")
            if denied:
                raise GraphQLError("DENIED_ID")

    class BookFilter(FilterSet):
        related = RelatedFilter(ShelfFilter, field_name="shelf")
        chosen = ModelChoiceFilter(field_name="shelf", queryset=_LookupNamedShelf.objects.all())

        class Meta:
            model = _LookupNamedBook
            fields = {"shelf": ["exact"]}

    class ShelfType(DjangoType):
        class Meta:
            model = _LookupNamedShelf
            fields = ("id", "exact")
            interfaces = (relay.Node,)

    class BookType(DjangoType):
        class Meta:
            model = _LookupNamedBook
            fields = ("id", "exact")
            filterset_class = BookFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookType] = DjangoConnectionField(BookType)

    finalize_django_types()
    return DjangoSchema(query=Query, types=[ShelfType], config=strawberry_config())


@pytest.mark.usefixtures("lookup_named_world")
@pytest.mark.parametrize(
    ("where", "denied", "message"),
    [
        pytest.param(
            '{shelf: {exact: "Qm9va1R5cGU6MQ=="}}',
            False,
            "GlobalID type mismatch: filter expects library._lookupnamedshelf but received BookType",
            id="generated-globalid-of-another-type",
        ),
        pytest.param("{chosen: {exact: 1}}", True, "DENIED_ID", id="model-choice-denied-id"),
    ],
)
def test_a_related_row_filter_keeps_its_relation_type_check_and_gate_beside_a_column_named_exact(
    where: str,
    *,
    denied: bool,
    message: str,
) -> None:
    """A filter whose value is a shelf row is typed, GlobalID-checked and gated as the relation.

    The generated GlobalID filter still refuses another type's id, and a ``ModelChoiceFilter``
    still fires the ``id`` gate, which refuses it. Django is still handed ``shelf__exact``.
    """
    schema = _related_row_schema(denied=denied)
    _GATES.clear()

    payload = _post(
        schema,
        f"{{ rows(filter: {where}) {{ edges {{ node {{ exact }} }} }} }}",
        {},
        Client(),
    )

    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [message]
    assert _GATES == ["id"]


@pytest.mark.django_db
@pytest.mark.parametrize("parent_base", [FilterSet, StockFilterSet])
@pytest.mark.parametrize("spelling", ["path", "lookup", "bare"])
def test_registered_transforms_keep_their_native_implicit_exact(
    parent_base: type[BaseFilterSet],
    spelling: str,
) -> None:
    """A ``Length`` registered on ``Shelf.code`` compares its length under every spelling."""
    shelf = models.Shelf.objects.create(
        branch=models.Branch.objects.create(name="open"),
        code="VV",
    )
    models.Book.objects.create(shelf=shelf, title="kept")
    field = models.Shelf._meta.get_field("code")
    assert isinstance(field, db_models.TextField)
    field.register_lookup(Length)
    try:
        leaf = (
            CharFilter(field_name="shelf__code", lookup_expr="length")
            if spelling == "bare"
            else ListFilter(
                field_name="shelf__code__length" if spelling == "path" else "shelf__code",
                lookup_expr="in" if spelling == "path" else "length__in",
            )
        )

        class Parent(parent_base):
            code_length = leaf

            class Meta:
                model = models.Book
                fields = ()

        @strawberry.type
        class Query:
            @strawberry.field
            def rows(self, where: JSON) -> list[str]:
                del self
                bound = Parent(data=json_object(where), queryset=models.Book.objects.all())
                assert bound.is_valid(), bound.errors
                return list(bound.qs.values_list("title", flat=True))

        schema = DjangoSchema(query=Query, config=strawberry_config())
        value = "2" if spelling == "bare" else ["2"]
        assert _post(
            schema,
            "query($where: JSON!) { rows(where: $where) }",
            {"where": {"code_length": value}},
            Client(),
        ) == {"data": {"rows": ["kept"]}}
    finally:
        # Django has no public undo for an instance's ``register_lookup``; this is its own.
        call_method(field, "_unregister_instance_lookup", Length)


def _annotated_rows_schema(parent: type[BaseFilterSet]) -> DjangoSchema:
    """A ``rows`` field filtering books annotated ``shelf__held`` through a raw ``parent``.

    It answers the matched titles, or the form's errors where ``is_valid()`` refuses.
    """

    def resolve_rows(root: object, where: JSON) -> dict[str, object]:
        del root
        rows = models.Book.objects.annotate(
            shelf__held=Value(7, output_field=db_models.IntegerField()),
        )
        bound = parent(data=json_object(where), queryset=rows)
        if not bound.is_valid():
            return {"errors": bound.form.errors.get_json_data()}
        return {"rows": list(bound.qs.values_list("title", flat=True))}

    @strawberry.type
    class Query:
        rows: dict[str, object] = strawberry.field(resolver=resolve_rows, graphql_type=JSON)

    return DjangoSchema(query=Query, config=strawberry_config())


def _annotated_world() -> None:
    shelf = models.Shelf.objects.create(
        branch=models.Branch.objects.create(name="open"),
        code="V",
    )
    models.Book.objects.create(shelf=shelf, title="kept")


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [ListFilter, ArrayFilter])
@pytest.mark.parametrize("lookup_expr", ["held", "held__in"])
def test_a_lookup_expr_naming_a_queryset_annotation_is_refused_when_its_set_publishes(
    kind: type[ListFilter | ArrayFilter],
    lookup_expr: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``lookup_expr="held"`` past ``shelf`` is refused though the rows annotate ``shelf__held``.

    A ``lookup_expr`` is asked of where the ``field_name`` path ends, the ``shelf`` key, on a
    fresh query, so the queryset's annotation of the whole argument is not read: the raw
    construction, ``get_filters()`` and a served request all raise the refusal.
    """
    _annotated_world()

    class Parent(FilterSet):
        held = kind(field_name="shelf", lookup_expr=lookup_expr)

        class Meta:
            model = models.Book
            fields = ()

    rows = models.Book.objects.annotate(
        shelf__held=Value(7, output_field=db_models.IntegerField()),
    )
    message = (
        f"FilterSet {Parent.__qualname__}: {kind.__name__} 'held' has field_name 'shelf' and "
        f"lookup_expr {lookup_expr!r}, but Django resolves no transform or lookup 'held' on "
        "Book.shelf (ForeignKey), so every request naming the filter would be refused. Spell "
        "the transforms and lookup the field registers (a column's lookups belong in "
        "lookup_expr, not field_name (a relation's related column is named past it: "
        "field_name 'shelf__id')), register a project lookup at startup "
        "(Field.register_lookup in AppConfig.ready), or read the value in `method=`."
    )
    with pytest.raises(ConfigurationError) as first:
        Parent(data={"held": ["7"]}, queryset=rows)
    assert str(first.value) == message
    with pytest.raises(ConfigurationError) as again:
        Parent.get_filters()
    assert str(again.value) == message
    assert Parent.base_filters["held"].field_name == "shelf"
    assert Parent.base_filters["held"].lookup_expr == lookup_expr

    payload = _post(
        _annotated_rows_schema(Parent),
        "query($where: JSON!) { rows(where: $where) }",
        {"where": {"held": ["7"]}},
        Client(),
    )
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "An unexpected error occurred.",
    ]
    assert {
        str(record.exc_info[1])
        for record in caplog.records
        if record.exc_info is not None and isinstance(record.exc_info[1], ConfigurationError)
    } == {message}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [ListFilter, ArrayFilter])
@pytest.mark.parametrize(
    ("field_name", "lookup_expr", "answer"),
    [
        pytest.param("shelf", "held__in", None, id="lookup_expr"),
        pytest.param(
            "shelf__held",
            "in",
            {"rows": {"errors": {"held": [{"message": "Enter a number.", "code": "invalid"}]}}},
            id="field_name",
        ),
    ],
)
def test_a_stock_parent_cleans_a_queryset_annotation_only_its_field_name_names(
    kind: type[ListFilter | ArrayFilter],
    field_name: str,
    lookup_expr: str,
    answer: JSONObject | None,
) -> None:
    """Under a plain django-filter parent nothing publishes, so nothing refuses either spelling.

    ``field_name="shelf__held"`` names the annotation, whose output field cleans a member it
    cannot hold into the form's error; ``lookup_expr="held__in"`` past ``shelf`` gets no
    cleaner, so the junk member reaches Django and the request answers the masked error.
    """
    _annotated_world()
    parent = type(
        "Parent",
        (StockFilterSet,),
        {
            "held": kind(field_name=field_name, lookup_expr=lookup_expr),
            "Meta": type("Meta", (), {"model": models.Book, "fields": ()}),
        },
    )
    assert issubclass(parent, BaseFilterSet)

    payload = _post(
        _annotated_rows_schema(parent),
        "query($where: JSON!) { rows(where: $where) }",
        {"where": {"held": ["junk"]}},
        Client(),
    )
    if answer is None:
        assert payload["data"] is None
        assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
            "An unexpected error occurred.",
        ]
    else:
        assert payload == {"data": answer}

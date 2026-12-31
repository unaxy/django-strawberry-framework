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

Beside related columns named ``exact`` and ``isnull`` a relation compare reads the relation:
every relation kind's generated ``exact`` and ``isNull``, walked or flat, the GlobalID and
raw-key filters, a nested hop, a flat path, model-choice null sentinels, a raw-form
``RelatedFilter`` head and a negated ``FilteredRelation`` alias leaf answer what a control
target with neither column answers, sync and async, a null test onto a multi-table child or a
one-to-one-keyed target and one under a ``Meta.filter_overrides`` class included; a declared
``ModelChoiceFilter`` answers what django-filter answers, reading the ``exact`` column. A
cascade over a nullable edge beside a target column ``isnull`` drops the rows on a hidden
target and keeps the unlinked ones.

A ``lookup_expr`` naming what only a queryset annotation holds (``lookup_expr="held"`` past
``shelf`` over rows annotating ``shelf__held``) is refused when the package's set publishes;
under a plain django-filter parent nothing publishes, so that spelling gets no cleaner and a
junk member answers the masked error, while ``field_name="shelf__held"`` cleans it.
"""

import asyncio
from collections.abc import Generator, Iterator, Mapping
from typing import ClassVar

import pytest
import strawberry
from apps.library import models
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.db import connection
from django.db import models as db_models
from django.db.models import (
    FilteredRelation,
    ForeignKey,
    Model,
    OneToOneField,
    Q,
    QuerySet,
    Value,
)
from django.db.models.functions import Length
from django.http import QueryDict
from django.test import Client
from django_filters import (
    BooleanFilter,
    CharFilter,
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
)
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
    response_json,
)
from strawberry import relay
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    apply_cascade_permissions,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    ArrayFilter,
    FilterSet,
    GlobalIDFilter,
    ListFilter,
    RelatedFilter,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import call_method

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
    payload = _post(
        schema,
        "{ __schema { queryType { fields { name args { name type { name } } } } } }",
        {},
        Client(),
    )
    fields = json_list(payload, "data", "__schema", "queryType", "fields")
    field = next(item for item in fields if json_str(item, "name") == root)
    argument = next(
        item for item in json_list(field, "args") if json_str(item, "name") == "filter"
    )
    return json_str(argument, "type", "name")


def _input_fields(schema: DjangoSchema, type_name: str) -> dict[str, JSONObject]:
    """Return each field of input type ``type_name`` by name, its type unwrapped two levels."""
    payload = _post(
        schema,
        "query($name: String!) { __type(name: $name) { inputFields { name type { kind name "
        "ofType { kind name ofType { kind name } } } } } }",
        {"name": type_name},
        Client(),
    )
    fields = json_list(payload, "data", "__type", "inputFields")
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

    tiers = {
        "kind": "LIST",
        "name": None,
        "ofType": {
            "kind": "NON_NULL",
            "name": None,
            "ofType": {"kind": "ENUM", "name": "VisibleShelfTierEnum"},
        },
    }
    assert crossing == {"tierIn": tiers}
    assert control == {"in": tiers}


# The crossing ``shelfTiers`` key spells its membership ``tierIn``; the control ``in``.
_TIER_KEYS = [
    pytest.param("shelfTiers", "tierIn", id="shelfTiers"),
    pytest.param("controlTiers", "in", id="controlTiers"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("key", "lookup"), _TIER_KEYS)
def test_a_value_the_crossed_column_cannot_hold_is_refused(key: str, lookup: str) -> None:
    """A member the ``tier`` column's enum does not name is a variable error, never a 500."""
    _world()

    answer = _rows(_schema(), "books", "title", {key: {lookup: ["junk"]}}, Client())

    refusal = "Value 'junk' does not exist in 'VisibleShelfTierEnum' enum."
    assert answer == {
        "errors": [f"Variable '$where' has invalid value at .{key}.{lookup}[0]: {refusal}"],
    }


@pytest.mark.django_db
@pytest.mark.parametrize(("key", "lookup"), _TIER_KEYS)
@pytest.mark.parametrize(
    ("member", "anonymous", "as_staff"),
    [
        pytest.param("MEMBER_3", ["on-visible"], ["on-visible"], id="visible-shelf"),
        pytest.param("MEMBER_1", [], ["on-secret"], id="hidden-shelf"),
    ],
)
def test_a_crossing_tier_matches_only_through_a_shelf_the_viewer_sees(
    key: str,
    lookup: str,
    member: str,
    anonymous: list[str],
    as_staff: list[str],
    staff: Client,
) -> None:
    """A hidden shelf's tier matches nothing for an anonymous viewer and its book for staff."""
    _world()
    schema = _schema()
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

    viewers = {"anonymous": Client(), "staff": staff}
    answers = {
        name: _rows(schema, "books", "title", crossing, client) for name, client in viewers.items()
    }
    controls = {
        name: _rows(schema, "books", "title", control, client) for name, client in viewers.items()
    }
    assert answers == controls
    assert [name for name, answer in answers.items() if "errors" in answer] == [], answers
    assert answers["anonymous"] != answers["staff"]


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
    """A shelf whose columns are named like the lookups ``exact``, ``year`` and ``isnull``."""

    exact: "db_models.CharField[str | int, str]" = db_models.CharField(max_length=20)
    year: "db_models.CharField[str | int, str]" = db_models.CharField(max_length=20)
    isnull: "db_models.BooleanField[bool | None, bool | None]" = db_models.BooleanField(null=True)
    parent: "ForeignKey[_LookupNamedShelf | None, _LookupNamedShelf | None]" = ForeignKey(
        "self",
        null=True,
        related_name="children",
        on_delete=db_models.CASCADE,
    )

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_lookup_named_shelf"

    @override
    def __str__(self) -> str:
        return f"shelf {self.exact}"


class _DeskMeta:
    """The desk's options; the kiosk's extend them, so the child's ``Meta`` stays a subtype."""

    managed = False
    app_label = "library"
    db_table = "live_crossing_lookup_named_desk"


class _KioskMeta(_DeskMeta):
    db_table = "live_crossing_lookup_named_kiosk"


class _LookupNamedDesk(Model):
    """A desk whose columns are named like the lookups ``exact`` (an integer) and ``isnull``."""

    exact: "db_models.IntegerField[float | int | str | None, int | None]" = db_models.IntegerField(
        null=True,
    )
    isnull: "db_models.BooleanField[bool | None, bool | None]" = db_models.BooleanField(null=True)

    Meta: ClassVar[type[_DeskMeta]] = _DeskMeta

    @override
    def __str__(self) -> str:
        return f"desk {self.exact}"


class _LookupNamedKiosk(_LookupNamedDesk):
    """A multi-table child of ``_LookupNamedDesk``: its key is the parent link."""

    Meta: ClassVar[type[_DeskMeta]] = _KioskMeta


class _LookupNamedProfile(Model):
    """A profile keyed by a one-to-one onto a ``_LookupNamedDesk``, its own column ``isnull``."""

    desk: "OneToOneField[_LookupNamedDesk, _LookupNamedDesk]" = OneToOneField(
        _LookupNamedDesk,
        primary_key=True,
        related_name="profile",
        on_delete=db_models.CASCADE,
    )
    isnull: "db_models.BooleanField[bool | None, bool | None]" = db_models.BooleanField(null=True)

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_lookup_named_profile"

    @override
    def __str__(self) -> str:
        return f"profile {self.isnull}"


class _LabelShelf(Model):
    """A shelf whose one column, ``label``, is named like no lookup: the control target."""

    label: "db_models.CharField[str | int, str]" = db_models.CharField(max_length=20)

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_label_shelf"

    @override
    def __str__(self) -> str:
        return self.label


class _LookupNamedBook(Model):
    """A book on a ``_LookupNamedShelf``, its columns named like the same lookups.

    It also tags shelves, details one, and sits on a ``_LabelShelf``, a kiosk and a profile.
    """

    exact: "db_models.CharField[str | int, str]" = db_models.CharField(max_length=20)
    year: "db_models.CharField[str | int, str]" = db_models.CharField(max_length=20)
    isnull: "db_models.BooleanField[bool | None, bool | None]" = db_models.BooleanField(null=True)
    shelf: "ForeignKey[_LookupNamedShelf | None, _LookupNamedShelf | None]" = ForeignKey(
        _LookupNamedShelf,
        null=True,
        related_name="named_books",
        on_delete=db_models.CASCADE,
    )
    tags: "db_models.ManyToManyField[_LookupNamedShelf, db_models.Model]" = (
        db_models.ManyToManyField(_LookupNamedShelf, related_name="tagged_books")
    )
    detail: "OneToOneField[_LookupNamedShelf | None, _LookupNamedShelf | None]" = OneToOneField(
        _LookupNamedShelf,
        null=True,
        related_name="detailed_book",
        on_delete=db_models.CASCADE,
    )
    label_shelf: "db_models.ForeignKey[_LabelShelf | None, _LabelShelf | None]" = (
        db_models.ForeignKey(
            _LabelShelf,
            null=True,
            related_name="labelled_books",
            on_delete=db_models.CASCADE,
        )
    )
    kiosk: "ForeignKey[_LookupNamedKiosk | None, _LookupNamedKiosk | None]" = ForeignKey(
        _LookupNamedKiosk,
        null=True,
        related_name="named_books",
        on_delete=db_models.CASCADE,
    )
    profile: "ForeignKey[_LookupNamedProfile | None, _LookupNamedProfile | None]" = ForeignKey(
        _LookupNamedProfile,
        null=True,
        related_name="named_books",
        on_delete=db_models.CASCADE,
    )

    class Meta:
        managed = False
        app_label = "library"
        db_table = "live_crossing_lookup_named_book"

    @override
    def __str__(self) -> str:
        return self.exact


#: The test-local models, each after the models it links to.
_LOOKUP_NAMED_MODELS: tuple[type[Model], ...] = (
    _LookupNamedShelf,
    _LookupNamedDesk,
    _LookupNamedKiosk,
    _LookupNamedProfile,
    _LabelShelf,
    _LookupNamedBook,
)


@pytest.fixture
def lookup_named_world(transactional_db: None) -> Generator[None, None, None]:
    """Create the tables: a matching shelf and book (``"7"``, ``"1999"``) and another pair.

    No row's key equals a value compared, so a column compared as the relation's key
    answers no rows.
    """
    _ = transactional_db
    with connection.schema_editor() as editor:
        for model in _LOOKUP_NAMED_MODELS:
            editor.create_model(model)
    try:
        for exact, year in (("7", "1999"), ("8", "2000")):
            shelf = _LookupNamedShelf.objects.create(exact=exact, year=year)
            _LookupNamedBook.objects.create(exact=exact, year=year, shelf=shelf)
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(_LOOKUP_NAMED_MODELS):
                editor.delete_model(model)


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


def _lookup_named_payload(
    column: str,
    value: str,
    *,
    reverse: bool,
    denied: bool,
    raw: bool,
) -> JSONObject:
    """Post ``crossing`` over a target column named ``column``: raw JSON or the connection input.

    Asserts the column publishes and clears the gate log first.
    """
    schema = _lookup_named_schema(column, reverse=reverse, denied=denied)
    assert f"{column}: String" in schema.as_str()
    _GATES.clear()
    if raw:
        return _post(
            schema,
            "query($where: JSON!) { raw(where: $where) }",
            {"where": {"crossing": value}},
            Client(),
        )
    return _post(
        schema,
        f'{{ rows(filter: {{crossing: {{{column}: "{value}"}}}}) {{ edges {{ node {{ exact }} }} }} }}',
        {},
        Client(),
    )


_CONNECTION_SEVEN: JSONObject = {"data": {"rows": {"edges": [{"node": {"exact": "7"}}]}}}


@pytest.mark.usefixtures("lookup_named_world")
@pytest.mark.parametrize(
    (
        "column",
        "value",
        "reverse",
        "raw",
        "expected",
    ),
    [
        pytest.param("exact", "7", False, False, _CONNECTION_SEVEN, id="exact-forward"),
        pytest.param("exact", "7", True, False, _CONNECTION_SEVEN, id="exact-reverse"),
        pytest.param("exact", "7", True, True, {"data": {"raw": ["7"]}}, id="exact-reverse-raw"),
        pytest.param("year", "1999", False, False, _CONNECTION_SEVEN, id="year-forward"),
    ],
)
def test_a_crossing_onto_a_column_named_like_its_lookup_compares_that_column(
    *,
    column: str,
    value: str,
    reverse: bool,
    raw: bool,
    expected: JSONObject,
) -> None:
    """``shelf`` + ``exact`` over a column ``exact`` publishes, matches it and fires its gate.

    ``year`` (a transform's name) over a column ``year`` reads the same way. The denied
    gate is ``test_a_crossing_onto_a_column_named_like_its_lookup_refuses_by_that_columns_gate``.
    """
    payload = _lookup_named_payload(column, value, reverse=reverse, denied=False, raw=raw)
    assert payload == expected
    assert [column] == _GATES


@pytest.mark.usefixtures("lookup_named_world")
def test_a_crossing_onto_a_column_named_like_its_lookup_refuses_by_that_columns_gate() -> None:
    """A denied gate on the column ``exact`` refuses the raw crossing with that gate's message."""
    payload = _lookup_named_payload("exact", "7", reverse=False, denied=True, raw=True)
    assert payload == {
        "data": None,
        "errors": [
            {"message": "DENIED_EXACT", "locations": [{"line": 1, "column": 24}], "path": ["raw"]},
        ],
    }, payload
    assert _GATES == ["exact"]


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
    still fires the ``id`` gate, which refuses it.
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


@pytest.fixture
def relation_world(lookup_named_world: None) -> None:
    """Shelves and books where a relation compare and a lookup-named column compare disagree.

    Shelf ``"7"`` is key 1, its ``isnull`` column ``True``; shelf ``"1"`` (its ``exact``
    column naming key 1) sits under ``"8"``, which sits under ``"7"``; shelf ``"4"`` holds no
    book. Book ``"7"`` (key 1, its ``isnull`` column ``True``) is on, tags and details shelf
    ``"7"`` and is the one book on label shelf ``"L"`` (key 1); books ``"8"`` and ``"3"`` do
    the same with shelves ``"8"`` and ``"1"``; book ``"9"`` has no shelf at all.
    """
    _ = lookup_named_world
    seven, eight = _LookupNamedShelf.objects.order_by("pk")
    one = _LookupNamedShelf.objects.create(exact="1", year="2001", parent=eight)
    _ = _LookupNamedShelf.objects.create(exact="4", year="2002")
    seven.isnull = True
    seven.save()
    eight.isnull, eight.parent = False, seven
    eight.save()
    label = _LabelShelf.objects.create(label="L")
    book_seven, book_eight = _LookupNamedBook.objects.order_by("pk")
    book_three = _LookupNamedBook.objects.create(exact="3", year="2001", shelf=one)
    _ = _LookupNamedBook.objects.create(exact="9", year="2002")
    for book, shelf in ((book_seven, seven), (book_eight, eight), (book_three, one)):
        book.tags.add(shelf)
        book.detail = shelf
        book.isnull = book is book_seven
        book.label_shelf = label if book is book_seven else None
        book.save()


def _relation_schema(*, node: bool) -> tuple[DjangoSchema, Mapping[str, type[DjangoType]]]:
    """A book root and a shelf root whose relation filters compare related rows.

    The book set declares ``related`` over ``shelf`` and ``tag_rows`` over ``tags``, so the
    generated ``shelf`` and ``tags`` keys and the flat ``shelf__parent`` walk a declared hop
    while ``detail``, the nested ``parent`` and the shelf root's reverse keys run flat;
    ``node`` makes the shelf types Relay nodes (GlobalID keys), raw keys otherwise, with the
    book root alone. ``raw`` runs a raw form of the book set, whose null sentinels walk those
    hops too. Answers the schema and its types by name.
    """

    class ShelfFilter(FilterSet):
        class Meta:
            model = _LookupNamedShelf
            fields = {
                "parent": ["exact", "isnull"],
                "named_books": ["isnull"],
                "tagged_books": ["isnull"],
                "detailed_book": ["exact", "isnull"],
            }

    class BookFilter(FilterSet):
        related = RelatedFilter(ShelfFilter, field_name="shelf")
        tag_rows = RelatedFilter(ShelfFilter, field_name="tags")
        picked = GlobalIDFilter(field_name="shelf")
        chosen = ModelChoiceFilter(
            field_name="shelf",
            queryset=_LookupNamedShelf.objects.all(),
            null_label="none",
        )
        tagged = ModelMultipleChoiceFilter(
            field_name="tags",
            queryset=_LookupNamedShelf.objects.all(),
            null_label="none",
        )

        class Meta:
            model = _LookupNamedBook
            fields = {
                "shelf": ["exact", "isnull"],
                "tags": ["isnull"],
                "detail": ["exact", "isnull"],
                "shelf__parent": ["exact", "isnull"],
                "label_shelf": ["exact", "isnull"],
            }

    class ShelfType(DjangoType):
        class Meta:
            model = _LookupNamedShelf
            fields = ("id", "exact")
            filterset_class = ShelfFilter
            interfaces = (relay.Node,) if node else ()

    class LabelShelfType(DjangoType):
        class Meta:
            model = _LabelShelf
            fields = ("id", "label")
            interfaces = (relay.Node,) if node else ()

    class BookType(DjangoType):
        class Meta:
            model = _LookupNamedBook
            fields = ("id", "exact")
            filterset_class = BookFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookType] = DjangoConnectionField(BookType)

        @strawberry.field
        def raw(self, query: str) -> list[str]:
            del self
            return _raw_rows(BookFilter, _LookupNamedBook.objects.all(), query)

    root: type[Query] = Query
    if node:

        @strawberry.type
        class NodeQuery(Query):
            shelves: DjangoConnection[ShelfType] = DjangoConnectionField(ShelfType)

        root = NodeQuery

    finalize_django_types()
    types = {"ShelfType": ShelfType, "LabelShelfType": LabelShelfType, "BookType": BookType}
    schema = DjangoSchema(
        query=root,
        types=[ShelfType, LabelShelfType],
        config=strawberry_config(),
    )
    return schema, types


def _keyed(where: JSONObject, key: str | int) -> JSONObject:
    """Return ``where`` with every ``"KEY"`` value replaced by ``key``."""
    return {
        name: key if value == "KEY" else _keyed(json_object(where, name), key)
        for name, value in where.items()
    }


#: Each relation key the rows below compare, its root, and its target's type and rows.
_RELATION_ROWS = [
    pytest.param("rows", {"shelf": {"exact": "KEY"}}, "ShelfType", ["7"], id="forward-fk-exact"),
    pytest.param("rows", {"detail": {"exact": "KEY"}}, "ShelfType", ["7"], id="forward-o2o-exact"),
    pytest.param("rows", {"picked": {"exact": "KEY"}}, "ShelfType", ["7"], id="globalid-filter"),
    pytest.param(
        "rows",
        {"related": {"parent": {"exact": "KEY"}}},
        "ShelfType",
        ["8"],
        id="nested-exact",
    ),
    pytest.param("rows", {"shelfParent": {"exact": "KEY"}}, "ShelfType", ["8"], id="flat-exact"),
    pytest.param(
        "rows",
        {"labelShelf": {"exact": "KEY"}},
        "LabelShelfType",
        ["7"],
        id="control-exact",
    ),
    pytest.param(
        "shelves",
        {"detailedBook": {"exact": "KEY"}},
        "BookType",
        ["7"],
        id="reverse-o2o-exact",
    ),
    pytest.param("rows", {"shelf": {"isNull": True}}, None, ["9"], id="forward-fk-null"),
    pytest.param("rows", {"shelf": {"isNull": False}}, None, ["3", "7", "8"], id="forward-fk-set"),
    pytest.param("rows", {"tags": {"isNull": True}}, None, ["9"], id="m2m-null"),
    pytest.param("rows", {"tags": {"isNull": False}}, None, ["3", "7", "8"], id="m2m-set"),
    pytest.param("rows", {"detail": {"isNull": True}}, None, ["9"], id="forward-o2o-null"),
    pytest.param(
        "rows",
        {"detail": {"isNull": False}},
        None,
        ["3", "7", "8"],
        id="forward-o2o-set",
    ),
    pytest.param(
        "rows",
        {"related": {"parent": {"isNull": True}}},
        None,
        ["7"],
        id="nested-null",
    ),
    pytest.param(
        "rows",
        {"related": {"parent": {"isNull": False}}},
        None,
        ["3", "8"],
        id="nested-set",
    ),
    pytest.param("rows", {"shelfParent": {"isNull": True}}, None, ["7", "9"], id="flat-null"),
    pytest.param("rows", {"shelfParent": {"isNull": False}}, None, ["3", "8"], id="flat-set"),
    pytest.param(
        "rows",
        {"labelShelf": {"isNull": True}},
        None,
        ["3", "8", "9"],
        id="control-null",
    ),
    pytest.param("shelves", {"namedBooks": {"isNull": True}}, None, ["4"], id="reverse-fk-null"),
    pytest.param(
        "shelves",
        {"namedBooks": {"isNull": False}},
        None,
        ["1", "7", "8"],
        id="reverse-fk-set",
    ),
    pytest.param(
        "shelves",
        {"taggedBooks": {"isNull": True}},
        None,
        ["4"],
        id="reverse-m2m-null",
    ),
    pytest.param(
        "shelves",
        {"detailedBook": {"isNull": True}},
        None,
        ["4"],
        id="reverse-o2o-null",
    ),
    pytest.param(
        "shelves",
        {"detailedBook": {"isNull": False}},
        None,
        ["1", "7", "8"],
        id="reverse-o2o-set",
    ),
]


@pytest.mark.usefixtures("relation_world")
@pytest.mark.parametrize(
    (
        "root",
        "where",
        "target",
        "rows",
    ),
    _RELATION_ROWS,
)
def test_a_relation_key_beside_columns_named_exact_and_isnull_reads_the_relation(
    root: str,
    where: JSONObject,
    target: str | None,
    rows: list[str],
) -> None:
    """A relation key's ``exact`` and ``isNull`` read the relation, never a related column.

    The related models carry columns named ``exact`` and ``isnull``, and key 1's ``exact``
    column is held by shelf ``"1"``: reading the column answers other rows. Every relation
    kind, walked or flat, answers as the ``labelShelf`` control does, whose target has
    neither column.
    """
    schema, types = _relation_schema(node=True)
    keyed = where if target is None else _keyed(where, global_id_for(types[target], 1))

    assert _rows(schema, root, "exact", keyed, Client()) == {"rows": rows}


@pytest.mark.usefixtures("relation_world")
@pytest.mark.parametrize(
    ("where", "rows"),
    [
        pytest.param({"shelf": {"exact": 1}}, ["7"], id="forward-fk"),
        pytest.param({"detail": {"exact": 1}}, ["7"], id="forward-o2o"),
        pytest.param({"related": {"parent": {"exact": 1}}}, ["8"], id="nested"),
        pytest.param({"shelfParent": {"exact": 1}}, ["8"], id="flat"),
        pytest.param({"labelShelf": {"exact": 1}}, ["7"], id="control"),
    ],
)
def test_a_raw_relation_key_beside_a_column_named_exact_reads_the_relation(
    where: JSONObject,
    rows: list[str],
) -> None:
    """A raw primary key into a target that is no Relay node compares the relation too."""
    schema, _types = _relation_schema(node=False)

    assert _rows(schema, "rows", "exact", where, Client()) == {"rows": rows}


@pytest.mark.usefixtures("relation_world")
@pytest.mark.parametrize(
    ("query", "rows"),
    [
        pytest.param("chosen=null", ["9"], id="model-choice-null-label"),
        pytest.param("tagged=null", ["9"], id="model-multiple-choice-null-label"),
    ],
)
def test_a_null_sentinel_beside_a_column_named_isnull_tests_the_relation(
    query: str,
    rows: list[str],
) -> None:
    """A model-choice null sentinel walking ``related`` tests the relation's null on a raw form."""
    schema, _types = _relation_schema(node=True)

    payload = _post(schema, "query($q: String!) { raw(query: $q) }", {"q": query}, Client())

    assert payload == {"data": {"raw": rows}}, payload


def _unwalked_raw_schema() -> DjangoSchema:
    """A ``raw`` field running a book set on a raw form, no type registered for its relations.

    With no target type nothing scopes a hop, so a ``RelatedFilter`` head runs its own
    ``filter`` and a ``ModelChoiceFilter`` django-filter's.
    """
    shelves = _LookupNamedShelf.objects.all()

    class ShelfFilter(FilterSet):
        class Meta:
            model = _LookupNamedShelf
            fields = ()

    class HeadFilter(FilterSet):
        related = RelatedFilter(ShelfFilter, field_name="shelf", null_label="none")

        class Meta:
            model = _LookupNamedBook
            fields = ()

    class ChosenFilter(FilterSet):
        chosen = ModelChoiceFilter(field_name="shelf", queryset=shelves)

        class Meta:
            model = _LookupNamedBook
            fields = ()

    class StockBookFilter(StockFilterSet):
        chosen = ModelChoiceFilter(field_name="shelf", queryset=shelves)

        class Meta:
            model = _LookupNamedBook
            fields = ()

    @strawberry.type
    class Query:
        @strawberry.field
        def raw(self, using: str, query: str) -> list[str]:
            del self
            sets = {"head": HeadFilter, "package": ChosenFilter, "stock": StockBookFilter}
            filterset = sets[using](data=QueryDict(query), queryset=_LookupNamedBook.objects.all())
            assert filterset.is_valid(), filterset.errors
            matched: QuerySet[_LookupNamedBook] = filterset.qs
            return sorted(str(row) for row in matched)

    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.usefixtures("relation_world")
@pytest.mark.parametrize(
    ("using", "query", "rows"),
    [
        pytest.param("head", "related=1", ["7"], id="head-row"),
        pytest.param("head", "related=null", ["9"], id="head-null-label"),
        pytest.param(
            "head",
            "related=",
            [
                "3",
                "7",
                "8",
                "9",
            ],
            id="head-absent",
        ),
        pytest.param("package", "chosen=1", [], id="model-choice-reads-the-column"),
        pytest.param("stock", "chosen=1", [], id="stock-model-choice-reads-the-column"),
    ],
)
def test_a_related_filter_head_beside_a_column_named_exact_compares_the_relation(
    using: str,
    query: str,
    rows: list[str],
) -> None:
    """A raw-form head compares the shelf row it names; a ``ModelChoiceFilter`` the column.

    The head hands Django the bare relation (``shelf``, ``shelf=None`` for its null label),
    which no related column shadows, and an empty value applies nothing. A declared
    ``ModelChoiceFilter`` runs django-filter's ``Filter.filter``, whose ``shelf__exact`` Django
    reads as the shelf's ``exact`` column, so the package answers what django-filter answers.
    """
    payload = _post(
        _unwalked_raw_schema(),
        "query($using: String!, $q: String!) { raw(using: $using, query: $q) }",
        {"using": using, "q": query},
        Client(),
    )

    assert payload == {"data": {"raw": rows}}, payload


def _alias_schema() -> DjangoSchema:
    """A book root whose rows alias their shelf when it is ``"7"`` or ``"8"``; shelves scoped.

    ``elsewhere`` excludes the books whose aliased shelf's ``exact`` matches; the shelf type's
    hook makes the leaf walk the alias.
    """

    class BookFilter(FilterSet):
        elsewhere = CharFilter(field_name="kept_shelf__exact", exclude=True)

        class Meta:
            model = _LookupNamedBook
            fields = ()

    class ShelfType(DjangoType):
        class Meta:
            model = _LookupNamedShelf
            fields = ("id", "exact")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_LookupNamedShelf],
            info: strawberry.Info[object, object],
        ) -> QuerySet[_LookupNamedShelf]:
            return queryset.exclude(exact="4")

    class BookType(DjangoType):
        class Meta:
            model = _LookupNamedBook
            fields = ("id", "exact")
            filterset_class = BookFilter
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_LookupNamedBook],
            info: strawberry.Info[object, object],
        ) -> QuerySet[_LookupNamedBook]:
            kept = FilteredRelation("shelf", condition=Q(shelf__exact__in=["7", "8"]))
            return queryset.alias(kept_shelf=kept)

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookType] = DjangoConnectionField(BookType)

    finalize_django_types()
    return DjangoSchema(query=Query, types=[ShelfType], config=strawberry_config())


@pytest.mark.usefixtures("relation_world")
def test_a_negated_alias_leaf_beside_a_column_named_isnull_keeps_the_rows_the_alias_misses() -> (
    None
):
    """Excluding ``"7"`` over the alias keeps every book whose alias joins no shelf.

    Book ``"3"``'s shelf falls outside the alias's condition and book ``"9"`` has none: the
    alias is ``NULL`` on both, which the negation keeps, however the shelf's ``isnull``
    column reads.
    """
    schema = _alias_schema()

    assert _rows(schema, "rows", "exact", {"elsewhere": {"exact": "7"}}, Client()) == {
        "rows": ["3", "8", "9"],
    }


@pytest.mark.usefixtures("relation_world")
def test_an_async_relation_null_test_beside_a_column_named_isnull_reads_the_relation() -> None:
    """The async execution path answers a relation's ``isNull`` as the sync one does."""
    schema, _types = _relation_schema(node=True)
    document = (
        f"query($where: {_filter_type(schema, 'rows')}) "
        "{ rows(filter: $where) { edges { node { exact } } } }"
    )

    async def send() -> JSONObject:
        result = await AsyncTestClient(path="/graphql-crossing-lookups/").query(
            document,
            variables={"where": {"shelf": {"isNull": True}}},
        )
        return response_json(result.response)

    with _MOUNT.serving(schema):
        payload = asyncio.run(send())

    assert payload == {"data": {"rows": {"edges": [{"node": {"exact": "9"}}]}}}, payload


@pytest.fixture
def linked_world(lookup_named_world: None) -> None:
    """Books on kiosks (a multi-table child) and profiles (keyed by a one-to-one onto a desk).

    Book ``"7"`` is on kiosk 1 (its ``exact`` column ``NULL``, its ``isnull`` column ``True``)
    and on the profile of that desk (``isnull`` ``True``); book ``"8"`` is on kiosk 2 (``exact``
    2, ``isnull`` ``False``) and that desk's profile (``isnull`` ``False``); book ``"9"`` is on
    neither.
    """
    _ = lookup_named_world
    book_seven, book_eight = _LookupNamedBook.objects.order_by("pk")
    for book, exact, flag in ((book_seven, None, True), (book_eight, 2, False)):
        kiosk = _LookupNamedKiosk.objects.create(exact=exact, isnull=flag)
        book.kiosk = kiosk
        book.profile = _LookupNamedProfile.objects.create(desk=kiosk, isnull=flag)
        book.save()
    _ = _LookupNamedBook.objects.create(exact="9", year="2002")


def _linked_schema() -> DjangoSchema:
    """A book root walking ``kiosk`` and ``profile`` through declared hops; ``raw`` runs them flat.

    ``raw`` runs a raw form of a set declaring no hop over relations whose target types scope
    nothing, so its relation keys run flat.
    """

    class KioskFilter(FilterSet):
        class Meta:
            model = _LookupNamedKiosk
            fields = ()

    class ProfileFilter(FilterSet):
        class Meta:
            model = _LookupNamedProfile
            fields = ()

    class BookFilter(FilterSet):
        kiosk_rows = RelatedFilter(KioskFilter, field_name="kiosk")
        profile_rows = RelatedFilter(ProfileFilter, field_name="profile")

        class Meta:
            model = _LookupNamedBook
            fields = {"kiosk": ["isnull"], "profile": ["isnull"]}

    class FlatBookFilter(FilterSet):
        class Meta:
            model = _LookupNamedBook
            fields = {"kiosk": ["isnull"], "profile": ["isnull"]}

    class KioskType(DjangoType):
        class Meta:
            model = _LookupNamedKiosk
            fields = ("exact",)
            filterset_class = KioskFilter

    class ProfileType(DjangoType):
        class Meta:
            model = _LookupNamedProfile
            fields = ("isnull",)
            filterset_class = ProfileFilter

    class BookType(DjangoType):
        class Meta:
            model = _LookupNamedBook
            fields = ("id", "exact")
            filterset_class = BookFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookType] = DjangoConnectionField(BookType)

        @strawberry.field
        def raw(self, query: str) -> list[str]:
            del self
            return _raw_rows(FlatBookFilter, _LookupNamedBook.objects.all(), query)

    finalize_django_types()
    return DjangoSchema(query=Query, types=[KioskType, ProfileType], config=strawberry_config())


@pytest.mark.usefixtures("linked_world")
@pytest.mark.parametrize("walked", [True, False], ids=["walked", "flat"])
@pytest.mark.parametrize(
    ("relation", "null", "rows"),
    [
        pytest.param("kiosk", True, ["9"], id="multi-table-child-null"),
        pytest.param("kiosk", False, ["7", "8"], id="multi-table-child-set"),
        pytest.param("profile", True, ["9"], id="one-to-one-key-null"),
        pytest.param("profile", False, ["7", "8"], id="one-to-one-key-set"),
    ],
)
def test_a_null_test_onto_a_key_that_is_a_relation_reads_the_link_beside_a_column_named_isnull(
    relation: str,
    *,
    null: bool,
    rows: list[str],
    walked: bool,
) -> None:
    """``isNull`` onto a target keyed by a relation tests the link, never a column ``isnull``.

    The kiosk's key is its desk parent link and the profile's a one-to-one onto a desk; the
    desk, the kiosk and the profile each carry a column ``isnull``. Walked through a declared
    hop or run flat, the null test reads the column the key stores.
    """
    schema = _linked_schema()

    if walked:
        payload = _rows(schema, "rows", "exact", {relation: {"isNull": null}}, Client())
    else:
        raw = _post(
            schema,
            "query($q: String!) { raw(query: $q) }",
            {"q": f"{relation}__isnull={str(null).lower()}"},
            Client(),
        )
        payload = {"rows": json_list(raw, "data", "raw")}

    assert payload == {"rows": rows}


def _linked_raw_schema() -> DjangoSchema:
    """A ``raw`` field running a kiosk head on a raw form, no type registered for its relations.

    The kiosk's ``exact`` is a nullable integer column, which a head's ``kiosk__exact=None``
    would read.
    """

    class KioskFilter(FilterSet):
        class Meta:
            model = _LookupNamedKiosk
            fields = ()

    class BookFilter(FilterSet):
        kiosk = RelatedFilter(KioskFilter, field_name="kiosk", null_label="none")

        class Meta:
            model = _LookupNamedBook
            fields = ()

    @strawberry.type
    class Query:
        @strawberry.field
        def raw(self, query: str) -> list[str]:
            del self
            return _raw_rows(BookFilter, _LookupNamedBook.objects.all(), query)

    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.usefixtures("linked_world")
def test_a_head_null_value_beside_a_nullable_column_named_exact_tests_the_relation() -> None:
    """A head's null value matches the books on no kiosk, not the kiosk whose ``exact`` is null."""
    payload = _post(
        _linked_raw_schema(),
        "query($q: String!) { raw(query: $q) }",
        {"q": "kiosk=null"},
        Client(),
    )

    assert payload == {"data": {"raw": ["9"]}}, payload


class _ShippedBooleanFilter(BooleanFilter):
    """A consumer ``BooleanFilter`` subclass running the shipped ``filter``."""


@pytest.mark.usefixtures("relation_world")
def test_an_overridden_null_test_running_the_shipped_filter_reads_the_relation() -> None:
    """A ``Meta.filter_overrides`` null-test class running the shipped ``filter`` tests the link."""

    class BookFilter(FilterSet):
        class Meta:
            model = _LookupNamedBook
            fields = {"detail": ["isnull"]}
            filter_overrides = {
                db_models.BooleanField: {"filter_class": _ShippedBooleanFilter},
            }

    @strawberry.type
    class Query:
        @strawberry.field
        def raw(self, query: str) -> list[str]:
            del self
            return _raw_rows(BookFilter, _LookupNamedBook.objects.all(), query)

    schema = DjangoSchema(query=Query, config=strawberry_config())

    payload = _post(
        schema,
        "query($q: String!) { raw(query: $q) }",
        {"q": "detail__isnull=true"},
        Client(),
    )

    assert payload == {"data": {"raw": ["9"]}}, payload


#: The ``field_name`` each ``_RecordingBooleanFilter.filter`` call received, in order.
_RECEIVED: list[str] = []


class _RecordingBooleanFilter(BooleanFilter):
    """A consumer ``BooleanFilter`` subclass whose own ``filter`` records its ``field_name``."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        _RECEIVED.append(str(self.field_name))
        return qs


@pytest.mark.usefixtures("relation_world")
def test_an_overridden_null_test_with_its_own_filter_receives_its_declared_field_name() -> None:
    """A ``Meta.filter_overrides`` null-test class with its own ``filter`` runs as declared.

    Its Python receives the ``field_name`` the set generated (``detail``), never the link
    column the package compares for a class running the shipped ``filter``.
    """

    class BookFilter(FilterSet):
        class Meta:
            model = _LookupNamedBook
            fields = {"detail": ["isnull"]}
            filter_overrides = {
                db_models.BooleanField: {"filter_class": _RecordingBooleanFilter},
            }

    @strawberry.type
    class Query:
        @strawberry.field
        def raw(self, query: str) -> list[str]:
            del self
            return _raw_rows(BookFilter, _LookupNamedBook.objects.all(), query)

    schema = DjangoSchema(query=Query, config=strawberry_config())
    _RECEIVED.clear()

    payload = _post(
        schema,
        "query($q: String!) { raw(query: $q) }",
        {"q": "detail__isnull=true"},
        Client(),
    )

    assert payload == {
        "data": {
            "raw": [
                "3",
                "7",
                "8",
                "9",
            ],
        },
    }, payload
    assert _RECEIVED == ["detail"]


def _cascade_schema(edge: str) -> DjangoSchema:
    """A book root cascading ``edge`` onto shelf types hiding shelf ``"7"`` and label shelf ``"L"``."""

    class ShelfType(DjangoType):
        class Meta:
            model = _LookupNamedShelf
            fields = ("id", "exact")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_LookupNamedShelf],
            info: strawberry.Info[object, object],
        ) -> QuerySet[_LookupNamedShelf]:
            return queryset.exclude(exact="7")

    class LabelShelfType(DjangoType):
        class Meta:
            model = _LabelShelf
            fields = ("id", "label")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_LabelShelf],
            info: strawberry.Info[object, object],
        ) -> QuerySet[_LabelShelf]:
            return queryset.exclude(label="L")

    class BookType(DjangoType):
        class Meta:
            model = _LookupNamedBook
            fields = ("id", "exact")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_LookupNamedBook],
            info: strawberry.Info[object, object],
        ) -> QuerySet[_LookupNamedBook]:
            return apply_cascade_permissions(cls, queryset, info, fields=[edge])

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookType] = DjangoConnectionField(BookType)

    finalize_django_types()
    return DjangoSchema(query=Query, types=[ShelfType, LabelShelfType], config=strawberry_config())


@pytest.mark.usefixtures("relation_world")
@pytest.mark.parametrize("edge", ["shelf", "label_shelf"], ids=["column-named-isnull", "control"])
def test_a_cascade_over_a_nullable_edge_beside_a_column_named_isnull_keeps_unlinked_rows(
    edge: str,
) -> None:
    """A cascade drops the books on a hidden target and keeps the books linked to none.

    Book ``"7"``'s shelf and label shelf are hidden; book ``"9"`` has neither, and books
    ``"8"`` and ``"3"`` have no label shelf. The shelf carries a column ``isnull``, the
    control label shelf none, and both edges answer alike.
    """
    schema = _cascade_schema(edge)

    payload = _post(schema, "{ rows { edges { node { exact } } } }", {}, Client())

    edges = json_list(payload, "data", "rows", "edges")
    assert sorted(json_str(item, "node", "exact") for item in edges) == ["3", "8", "9"]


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
def test_a_lookup_expr_naming_a_queryset_annotation_is_refused_on_the_request_building_its_set(
    kind: type[ListFilter | ArrayFilter],
    lookup_expr: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``lookup_expr="held"`` past ``shelf`` is refused though the rows annotate ``shelf__held``.

    A ``lookup_expr`` is asked of where the ``field_name`` path ends, the ``shelf`` key, on a
    fresh query, so the queryset's annotation of the whole argument is not read: the request
    constructing the set over those rows answers the masked error and logs the refusal.
    """
    _annotated_world()

    class Parent(FilterSet):
        held = kind(field_name="shelf", lookup_expr=lookup_expr)

        class Meta:
            model = models.Book
            fields = ()

    message = (
        f"FilterSet {Parent.__qualname__}: {kind.__name__} 'held' has field_name 'shelf' and "
        f"lookup_expr {lookup_expr!r}, but Django resolves no transform or lookup 'held' on "
        "Book.shelf (ForeignKey), so every request naming the filter would be refused. Spell "
        "the transforms and lookup the field registers (a column's lookups belong in "
        "lookup_expr, not field_name (a relation's related column is named past it: "
        "field_name 'shelf__id')), register a project lookup at startup "
        "(Field.register_lookup in AppConfig.ready), or read the value in `method=`."
    )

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


def _stock_parent_annotation_payload(
    kind: type[ListFilter | ArrayFilter],
    field_name: str,
    lookup_expr: str,
) -> JSONObject:
    """Post a junk ``held`` member to a stock django-filter parent over annotated books."""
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
    return _post(
        _annotated_rows_schema(parent),
        "query($where: JSON!) { rows(where: $where) }",
        {"where": {"held": ["junk"]}},
        Client(),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [ListFilter, ArrayFilter])
def test_a_stock_parent_cleans_a_queryset_annotation_only_its_field_name_names(
    kind: type[ListFilter | ArrayFilter],
) -> None:
    """Under a plain django-filter parent ``field_name="shelf__held"`` names the annotation.

    Nothing publishes, so nothing refuses; the annotation's output field cleans a member
    it cannot hold into the form's error. ``lookup_expr="held__in"`` past ``shelf`` gets
    no cleaner (``test_a_stock_parent_never_cleans_an_annotation_a_lookup_expr_names``).
    """
    payload = _stock_parent_annotation_payload(kind, "shelf__held", "in")
    assert payload == {
        "data": {
            "rows": {"errors": {"held": [{"message": "Enter a number.", "code": "invalid"}]}},
        },
    }


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [ListFilter, ArrayFilter])
def test_a_stock_parent_never_cleans_an_annotation_a_lookup_expr_names(
    kind: type[ListFilter | ArrayFilter],
) -> None:
    """``lookup_expr="held__in"`` past ``shelf`` under a plain django-filter parent gets no cleaner.

    Nothing publishes, so nothing refuses: the junk member reaches Django and the request
    answers the masked error.
    """
    payload = _stock_parent_annotation_payload(kind, "shelf", "held__in")
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "An unexpected error occurred.",
    ]


@pytest.mark.django_db
def test_a_dotted_relation_key_a_related_filter_cycle_also_reaches_builds_and_filters() -> None:
    """``Meta.fields`` lists ``shelf__branch``, the name the cycle's own ``branch`` head copies onto."""
    branches = [models.Branch.objects.create(name=name) for name in ("north", "south")]
    for branch in branches:
        shelf = models.Shelf.objects.create(code=branch.name, branch=branch)
        _ = models.Book.objects.create(title=branch.name, shelf=shelf)

    class CycleBranch(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class CycleShelf(FilterSet):
        branch = RelatedFilter(CycleBranch, field_name="branch")
        books = RelatedFilter(lambda: CycleBook, field_name="books")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class CycleBook(FilterSet):
        shelf = RelatedFilter(CycleShelf, field_name="shelf")

        class Meta:
            model = models.Book
            fields = {"shelf__branch": ["exact"]}

    class BranchRow(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)
            filterset_class = CycleBranch

    class ShelfRow(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            filterset_class = CycleShelf

    class BookRow(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)
            filterset_class = CycleBook

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookRow] = DjangoConnectionField(BookRow)

    finalize_django_types()
    schema = DjangoSchema(query=Query, types=(BranchRow, ShelfRow), config=strawberry_config())
    payload = _MOUNT.payload(
        schema,
        "query($where: CycleBookInputType) { rows(filter: $where) { edges { node { title } } } }",
        {
            "where": {
                "shelf": {"books": {"some": {"shelf": {"branch": {"name": {"exact": "south"}}}}}},
            },
        },
    )
    assert [
        json_str(edge, "node", "title") for edge in json_list(payload, "data", "rows", "edges")
    ] == [
        "south",
    ]

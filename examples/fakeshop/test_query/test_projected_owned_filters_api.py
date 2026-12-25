"""Native HTTP owners for projected methods and filters carrying their own callable.

These requests pin the independently observable distinctions:
constraining none versus identity, two method projections with independent
sibling predicates, the callable's own exclude/isnull behavior, and typed text
refusals before either a consumer binding or the inherited GlobalID decoder.
The GlobalID leaves the build admits beside an encode-only (``callable``) type
serve too: a consumer decoder (``method=``, a class-level ``filter`` override)
reads its value as its own code, and a declared re-entry decodes against the
secondary type its set is bound to, never a ``callable`` primary.
"""

import asyncio
from collections.abc import Mapping, Sequence
from importlib import import_module
from typing import NamedTuple, TypeVar

import pytest
import strawberry
from apps.library import models
from django.db import models as django_models
from django.test import override_settings
from django_filters import BooleanFilter, CharFilter
from graphql import GraphQLInputObjectType, get_named_type
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    json_at,
    json_list,
    json_str,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, GlobalIDFilter, RelatedFilter
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_type_of,
)
from tests._idioms import published_where, root_table_sql, rows_page, saved_pk

_M = TypeVar("_M", bound=django_models.Model)


_MOUNT = SchemaMount(
    __name__,
    "graphql-owned-filters/",
    async_route="graphql-owned-filters-async/",
)
urlpatterns = _MOUNT.urlpatterns


async def _async_post(document: str, variables: Mapping[str, object]) -> JSONObject:
    result = await AsyncTestClient().query(
        document,
        variables,
        assert_no_errors=False,
        url="/graphql-owned-filters-async/",
    )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post(
    schema: DjangoSchema,
    document: str,
    where: JSONObject,
    *,
    transport: str = "sync",
) -> JSONObject:
    with _MOUNT.serving(schema):
        variables = {"where": where}
        if transport == "async":
            return asyncio.run(_async_post(document, variables))
        return graphql_payload(document, variables=variables, url="/graphql-owned-filters/")


def _holder(
    model: type[django_models.Model],
    scalar: str,
    filterset: type[FilterSet],
    *,
    targets: Sequence[type[DjangoType]] = (),
    primary: bool = True,
    strategy: object = None,
) -> tuple[DjangoSchema, type[DjangoType]]:
    meta: dict[str, object] = {
        "filterset_class": filterset,
        "connection": {"total_count": True},
        "primary": primary,
    }
    if not primary:
        # A non-Relay primary cannot decode a secondary output's model-label ID.
        meta["globalid_strategy"] = "type"
    if strategy is not None:
        meta["globalid_strategy"] = strategy
    row_type = make_django_type(
        "OwnedFilterRoot",
        model,
        ("id", scalar),
        meta_extra=meta,
    )

    def resolve_rows(
        _root: object,
        _info: strawberry.Info[object, object],
    ) -> django_models.QuerySet[django_models.Model]:
        return model._default_manager.order_by("pk")

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(row_type, resolver=resolve_rows)

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return (
        DjangoSchema(
            query=Query,
            types=targets,
            config=strawberry_config(),
            extensions=[lambda: optimizer],
        ),
        row_type,
    )


def _filter_input(schema: DjangoSchema, root: str = "rows") -> GraphQLInputObjectType:
    query = schema._schema.query_type
    assert query is not None
    named = get_named_type(graphql_type_of(graphql_fields(query)[root].args["filter"]))
    assert isinstance(named, GraphQLInputObjectType)
    return named


def _where(
    schema: DjangoSchema,
    python_path: Sequence[str],
    value: object,
    *,
    root: str = "rows",
) -> JSONObject:
    """Read the executing input's definitions and configured NameConverter at every hop."""
    return published_where(schema, python_path, value, input_type=_filter_input(schema, root))


def _document(schema: DjangoSchema, scalar: str) -> str:
    return (
        f"query($where: {_filter_input(schema).name}!) {{ rows(filter: $where) {{ "
        f"totalCount edges {{ node {{ id name: {scalar} }} }} }} }}"
    )


def _shelf(code: str = "METHOD") -> models.Shelf:
    branch = models.Branch.objects.create(name=code)
    return models.Shelf.objects.create(branch=branch, code=code)


def _loan(book: models.Book, email: str, note: str) -> models.Loan:
    patron = models.Patron.objects.create(name=f"{saved_pk(book)}:{note}", email=email)
    return models.Loan.objects.create(book=book, patron=patron, note=note)


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("answer", "notes", "patron_scan"),
    [
        pytest.param("none", (), False, id="none"),
        pytest.param("zero", (), True, id="zero"),
        pytest.param("identity", ("one", "two"), False, id="identity"),
    ],
)
def test_projected_method_distinguishes_constraining_none_from_identity(
    answer: str,
    notes: tuple[str, ...],
    record_compiled_sql: RecordCompiledSql,
    *,
    patron_scan: bool,
) -> None:
    """A real method's .none() constrains its parent, while returning its actual input leaves all parents.

    ``Exists(queryset.none())`` compiles as a false constant on the parent, so the
    compiler still emits the parent SELECT and COUNT without a Patron scan; an empty
    filtered queryset is one correlated EXISTS over ``library_patron`` in each, and the
    method's own input applies no Patron constraint at all.
    """

    class PatronChild(FilterSet):
        decision = CharFilter(field_name="email", method="filter_decision")

        class Meta:
            model = models.Patron
            fields = []

        def filter_decision(
            self,
            queryset: django_models.QuerySet[models.Patron],
            _name: str,
            value: object,
        ) -> django_models.QuerySet[models.Patron]:
            if value == "none":
                return queryset.none()
            if value == "zero":
                return queryset.filter(email="absent@example.test")
            return queryset

    class LoanParent(FilterSet):
        patron = RelatedFilter(PatronChild)

        class Meta:
            model = models.Loan
            fields = []

    shelf = _shelf()
    book = models.Book.objects.create(shelf=shelf, title="Method book")
    first = _loan(book, "one@example.test", "one")
    second = _loan(book, "two@example.test", "two")
    target = make_django_type(
        "DecisionPatron",
        models.Patron,
        ("email",),
        node=False,
        meta_extra={"filterset_class": PatronChild},
    )
    schema, row_type = _holder(models.Loan, "note", LoanParent, targets=(target,))
    sqls = record_compiled_sql()
    payload = _post(
        schema,
        _document(schema, "note"),
        _where(schema, ("patron_decision", "exact"), answer),
    )
    loans = {"one": first, "two": second}
    assert payload == rows_page(row_type, [(loans[note], note) for note in notes])
    statements = root_table_sql(sqls, models.Loan)
    assert len(statements) == 2, sqls
    assert [('"library_patron"' in sql, "EXISTS" in sql.upper()) for sql in statements] == [
        (patron_scan, patron_scan),
    ] * 2, statements


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "accepted",
        "missing",
        "different-loan",
        "empty",
    ],
)
def test_shipped_twice_projected_method_keeps_an_independent_sibling_loan_predicate(
    case: str,
) -> None:
    """Twice-projected methods and sibling notes may use different loans; empty keeps bookless roots."""
    schema = require_instance(read_attr(import_module("config.schema"), "schema"), DjangoSchema)
    book_type = registry.get(models.Book)
    assert book_type is not None

    shelf = _shelf("TWICE")
    cross = models.Book.objects.create(shelf=shelf, title="Cross row")
    method_only = models.Book.objects.create(shelf=shelf, title="Method only")
    note_only = models.Book.objects.create(shelf=shelf, title="Note only")
    bookless = models.Book.objects.create(shelf=shelf, title="Bookless")
    _loan(cross, "p1@x", "alpha")
    _loan(cross, "p2@x", "beta")
    _loan(method_only, "p1@x", "gamma")
    _loan(note_only, "p2@x", "beta")
    value = {
        "accepted": "p1@x",
        "missing": "absent@x",
        "different-loan": "p1@x",
        "empty": "",
    }[case]
    where = _where(
        schema,
        ("loans_patron_email_must_have_at_sign", "exact"),
        value,
        root="allLibraryBooks",
    )
    if case == "different-loan":
        where.update(_where(schema, ("loans_note", "exact"), "beta", root="allLibraryBooks"))
    document = (
        f"query($where: {_filter_input(schema, 'allLibraryBooks').name}!) {{ "
        "allLibraryBooks(filter: $where) { id title } }"
    )
    with override_settings(ROOT_URLCONF="config.urls"):
        payload = graphql_payload(document, variables={"where": where})
    expected = {
        "accepted": [cross, method_only],
        "missing": [],
        "different-loan": [cross],
        "empty": [
            cross,
            method_only,
            note_only,
            bookless,
        ],
    }[case]
    assert payload == {
        "data": {
            "allLibraryBooks": [
                {"id": global_id_for(book_type, saved_pk(book)), "title": book.title}
                for book in expected
            ],
        },
    }


class _OwnCharFilter(CharFilter):
    """A consumer instance callable owns its original field name, lookup and exclusion."""

    def __init__(self, field_name: str, *, exclude: bool = False) -> None:
        super().__init__(field_name=field_name, exclude=exclude)
        self.filter = self._run

    def _run(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        return CharFilter.filter(self, qs, value)


class _OwnBooleanFilter(BooleanFilter):
    """The consumer callable delegates Boolean isnull handling to django-filter itself."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name=field_name, lookup_expr="isnull")
        self.filter = self._run

    def _run(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        return BooleanFilter.filter(self, qs, value)


def _hide_repair(
    _cls: type[DjangoType],
    queryset: django_models.QuerySet[models.Book],
    _info: object,
    **_kwargs: object,
) -> django_models.QuerySet[models.Book]:
    return queryset.exclude(circulation_status=models.Book.CirculationStatus.REPAIR)


_OwnWorld = tuple[
    dict[str, django_models.Model],
    dict[type[django_models.Model], type[FilterSet]],
    tuple[type[DjangoType], ...],
]


def _own_world(*, flat: bool | None = None, fired: list[str] | None = None) -> _OwnWorld:
    """The owned-callable world; with ``flat`` the shelf parent restores an own key.

    That parent declares ``books`` with ``flat`` beside its own callable
    ``books__titled`` (the key the enabled copy of ``BookChild.titled`` replaces),
    and its ``check_books_permission`` gate records into ``fired``.
    """

    class PatronChild(FilterSet):
        email = _OwnCharFilter("email")

        class Meta:
            model = models.Patron
            fields = []

    class BookChild(FilterSet):
        titled = _OwnCharFilter("title")
        not_titled = _OwnCharFilter("title", exclude=True)
        subtitle_missing = _OwnBooleanFilter("subtitle")

        class Meta:
            model = models.Book
            fields = []

    class LoanParent(FilterSet):
        patron = RelatedFilter(PatronChild)
        book = RelatedFilter(BookChild)

        class Meta:
            model = models.Loan
            fields = []

    class ShelfParent(FilterSet):
        books = RelatedFilter(BookChild)
        book_titled = _OwnCharFilter("books__title")

        class Meta:
            model = models.Shelf
            fields = []

    def check_books_permission(_self: FilterSet, _request: object) -> None:
        if fired is not None:
            fired.append("books")

    restoring_shelf_parent = type(
        "RestoringShelfParent",
        (FilterSet,),
        {
            "books": RelatedFilter(BookChild, flat=flat is not False),
            "books__titled": _OwnCharFilter("books__title"),
            "check_books_permission": check_books_permission,
            "Meta": type("Meta", (), {"model": models.Shelf, "fields": []}),
        },
    )

    class GenreParent(FilterSet):
        books = RelatedFilter(BookChild)

        class Meta:
            model = models.Genre
            fields = []

    class PlainBookRoot(FilterSet):
        titled = _OwnCharFilter("title")

        class Meta:
            model = models.Book
            fields = []

    patron_type = make_django_type(
        "OwnedPatron",
        models.Patron,
        ("email",),
        node=False,
        meta_extra={"filterset_class": PatronChild},
    )
    book_type = make_django_type(
        "ScopedOwnedBook",
        models.Book,
        ("title",),
        node=False,
        meta_extra={"filterset_class": BookChild, "primary": True},
        namespace_extra={"get_queryset": classmethod(_hide_repair)},
    )
    branch = models.Branch.objects.create(name="Owned world")
    open_shelf = models.Shelf.objects.create(branch=branch, code="open")
    hidden_shelf = models.Shelf.objects.create(branch=branch, code="hidden")
    alone_shelf = models.Shelf.objects.create(branch=branch, code="alone")
    empty_shelf = models.Shelf.objects.create(branch=branch, code="empty")
    open_x = models.Book.objects.create(shelf=open_shelf, title="x")
    hidden_x = models.Book.objects.create(
        shelf=hidden_shelf,
        title="x",
        subtitle="s",
        circulation_status=models.Book.CirculationStatus.REPAIR,
    )
    plain = models.Book.objects.create(shelf=open_shelf, title="plain")
    models.Book.objects.create(shelf=alone_shelf, title="alone")
    open_loan = _loan(open_x, "p1@x", "open")
    hidden_loan = _loan(hidden_x, "p2@x", "hidden")
    plain_loan = _loan(plain, "p2@x", "plain")
    genres: dict[str, models.Genre] = {}
    for name, books in [
        ("open_x", [open_x]),
        ("hidden_x", [hidden_x]),
        ("mixed", [open_x, plain]),
        ("bookless", []),
    ]:
        genre = models.Genre.objects.create(name=name)
        genre.books.set(books)
        genres[name] = genre
    rows: dict[str, django_models.Model] = {
        "open-shelf": open_shelf,
        "hidden-shelf": hidden_shelf,
        "alone-shelf": alone_shelf,
        "empty-shelf": empty_shelf,
        "open-book": open_x,
        "hidden-book": hidden_x,
        "open-loan": open_loan,
        "hidden-loan": hidden_loan,
        "plain-loan": plain_loan,
        **genres,
    }
    return (
        rows,
        {
            models.Loan: LoanParent,
            models.Shelf: ShelfParent if flat is None else restoring_shelf_parent,
            models.Genre: GenreParent,
            models.Book: PlainBookRoot,
        },
        (patron_type, book_type),
    )


class _OwnCase(NamedTuple):
    """One consumer-owned invocation with an independently specified ordered result."""

    model: type[django_models.Model]
    scalar: str
    path: tuple[str, ...]
    value: object
    expected: list[tuple[str, str]]


_OWN_CASES: dict[str, _OwnCase] = {
    "child-to-one": _OwnCase(
        models.Loan,
        "note",
        ("patron_email", "exact"),
        "p1@x",
        [("open-loan", "open")],
    ),
    "child-to-one-hidden-book": _OwnCase(
        models.Loan,
        "note",
        ("book_titled", "exact"),
        "x",
        [("open-loan", "open")],
    ),
    "child-to-many": _OwnCase(
        models.Shelf,
        "code",
        ("books_titled", "exact"),
        "x",
        [("open-shelf", "open")],
    ),
    "parent-declared-beside-branch": _OwnCase(
        models.Shelf,
        "code",
        ("book_titled", "exact"),
        "x",
        [("open-shelf", "open"), ("hidden-shelf", "hidden")],
    ),
    "child-to-one-exclude": _OwnCase(
        models.Loan,
        "note",
        ("book_not_titled", "exact"),
        "x",
        [("plain-loan", "plain")],
    ),
    "child-to-many-exclude": _OwnCase(
        models.Shelf,
        "code",
        ("books_not_titled", "exact"),
        "x",
        [("open-shelf", "open"), ("alone-shelf", "alone")],
    ),
    "child-to-many-null": _OwnCase(
        models.Shelf,
        "code",
        ("books_subtitle_missing", "is_null"),
        value=True,
        expected=[
            ("open-shelf", "open"),
            ("hidden-shelf", "hidden"),
            ("alone-shelf", "alone"),
            ("empty-shelf", "empty"),
        ],
    ),
    "m2m-exclude": _OwnCase(
        models.Genre,
        "name",
        ("books_not_titled", "exact"),
        "x",
        [("mixed", "mixed")],
    ),
    "m2m-null": _OwnCase(
        models.Genre,
        "name",
        ("books_subtitle_missing", "is_null"),
        value=True,
        expected=[
            ("open_x", "open_x"),
            ("hidden_x", "hidden_x"),
            ("mixed", "mixed"),
            ("bookless", "bookless"),
        ],
    ),
    "plain-root": _OwnCase(
        models.Book,
        "title",
        ("titled", "exact"),
        "x",
        [("open-book", "x"), ("hidden-book", "x")],
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("case", list(_OWN_CASES))
def test_own_callable_keeps_its_owner_exclusion_and_null_extension_on_each_executor(
    case: str,
    transport: str,
) -> None:
    """Own callables keep their positive/excluding/null behavior and their owner's visibility."""
    rows, filters, targets = _own_world()
    model, scalar, leaf, value, expected = _OWN_CASES[case]
    schema, row_type = _holder(
        model,
        scalar,
        filters[model],
        targets=targets,
        primary=model is not models.Book,
    )
    payload = _post(
        schema,
        _document(schema, scalar),
        _where(schema, leaf, value),
        transport=transport,
    )
    assert payload == rows_page(row_type, [(rows[key], name) for key, name in expected])


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("flat", "expected", "gates"),
    [
        (True, [("open-shelf", "open")], ["books"]),
        (False, [("open-shelf", "open"), ("hidden-shelf", "hidden")], []),
    ],
)
def test_a_restored_own_callable_runs_on_the_parent_with_no_relation_gate_or_target_visibility(
    expected: list[tuple[str, str]],
    gates: list[str],
    transport: str,
    *,
    flat: bool,
) -> None:
    """``flat=False`` hands the own key back to the parent's own callable, which no hop walks.

    Enabled, the copy of ``BookChild.titled`` holds ``books__titled``: it walks
    ``books`` under the book type's visibility (the repair-status book is hidden)
    and fires ``check_books_permission``. Disabled, the parent's own callable runs
    on the shelf rows with no relation gate and no target visibility, as any own
    callable does, so the hidden book's shelf matches.
    """
    fired: list[str] = []
    rows, filters, targets = _own_world(flat=flat, fired=fired)
    schema, row_type = _holder(models.Shelf, "code", filters[models.Shelf], targets=targets)
    payload = _post(
        schema,
        _document(schema, "code"),
        _where(schema, ("books_titled", "exact"), "x"),
        transport=transport,
    )
    assert payload == rows_page(row_type, [(rows[key], name) for key, name in expected])
    assert fired == gates


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("name", "titles"),
    [("named", ("Visible match",)), ("secret", ())],
    ids=["visible", "hidden"],
)
def test_projected_method_with_exclude_true_still_selects_its_positive_visible_match(
    name: str,
    titles: tuple[str, ...],
) -> None:
    """django-filter hands a method its value without negating it; a hidden named Genre cannot satisfy it."""

    class GenreChild(FilterSet):
        named = CharFilter(field_name="name", method="filter_named", exclude=True)

        class Meta:
            model = models.Genre
            fields = []

        def filter_named(
            self,
            queryset: django_models.QuerySet[models.Genre],
            _name: str,
            value: object,
        ) -> django_models.QuerySet[models.Genre]:
            return queryset.filter(name=value)

    class BookParent(FilterSet):
        genres = RelatedFilter(GenreChild)

        class Meta:
            model = models.Book
            fields = []

    def visible_genres(
        _cls: type[DjangoType],
        queryset: django_models.QuerySet[models.Genre],
        _info: object,
        **_kwargs: object,
    ) -> django_models.QuerySet[models.Genre]:
        return queryset.exclude(name__startswith="secret")

    target = make_django_type(
        "MethodGenre",
        models.Genre,
        ("name",),
        node=False,
        meta_extra={"filterset_class": GenreChild},
        namespace_extra={"get_queryset": classmethod(visible_genres)},
    )
    shelf = _shelf("EXCLUDE")
    visible = models.Genre.objects.create(name="named")
    hidden = models.Genre.objects.create(name="secret")
    first = models.Book.objects.create(shelf=shelf, title="Visible match")
    first.genres.add(visible)
    second = models.Book.objects.create(shelf=shelf, title="Hidden match")
    second.genres.add(hidden)
    models.Book.objects.create(shelf=shelf, title="No genre")
    schema, row_type = _holder(models.Book, "title", BookParent, targets=(target,))
    payload = _post(
        schema,
        _document(schema, "title"),
        _where(schema, ("genres_named", "exact"), name),
    )
    assert payload == rows_page(row_type, [(first, title) for title in titles])


class _RawOwnGlobalIDFilter(GlobalIDFilter):
    """A supported instance callable replaces decoding with raw consumer binding."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name=field_name)
        self.filter = self._raw

    def _raw(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        return qs.filter(title=value)


class _DecodingOwnGlobalIDFilter(GlobalIDFilter):
    """An instance callable still receives text before it chooses to invoke the inherited decoder."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name=field_name)
        self.filter = self._decode

    def _decode(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        return GlobalIDFilter.filter(self, qs, value)


class _ClassRawGlobalIDFilter(GlobalIDFilter):
    """A class override also owns its raw binding contract."""

    @override
    def filter(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        return qs.filter(title=value)


class _InheritedGlobalIDFilter(GlobalIDFilter):
    """The subclass inherits the real decoder without replacing it."""


def _raw_title(
    queryset: django_models.QuerySet[models.Book],
    _name: str,
    value: object,
) -> django_models.QuerySet[models.Book]:
    return queryset.filter(title=value)


def _gid_filter(kind: str) -> GlobalIDFilter:
    if kind == "method":
        return GlobalIDFilter(field_name="id", method=_raw_title)
    if kind == "own-raw":
        return _RawOwnGlobalIDFilter("id")
    if kind == "own-decoding":
        return _DecodingOwnGlobalIDFilter("id")
    if kind == "class-raw":
        return _ClassRawGlobalIDFilter(field_name="id")
    if kind == "class-inherited":
        return _InheritedGlobalIDFilter(field_name="id")
    return GlobalIDFilter(field_name="id")


def _globalid_refusal(
    surface: str,
    kind: str,
    bad_text: str,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, str]:
    """Filter by ``kind``'s accepted id (asserting its row), then post ``bad_text`` instead.

    ``surface`` is the set's own leaf (``root``) or a projected child leaf. Returns the
    refused payload, after asserting it read no book or shelf row, and its form key.
    """

    class BookChild(FilterSet):
        gid = _gid_filter(kind)

        class Meta:
            model = models.Book
            fields = []

    shelf = _shelf("GID")
    book = models.Book.objects.create(shelf=shelf, title="plain")
    expected: list[tuple[django_models.Model, str]]
    if surface == "projected":
        target = make_django_type(
            "GlobalIDChildBook",
            models.Book,
            ("id", "title"),
            meta_extra={"filterset_class": BookChild},
        )

        class ShelfParent(FilterSet):
            books = RelatedFilter(BookChild)

            class Meta:
                model = models.Shelf
                fields = []

        schema, row_type = _holder(models.Shelf, "code", ShelfParent, targets=(target,))
        scalar = "code"
        leaf = ("books_gid", "exact")
        form_key = "books__gid"
        expected = [(shelf, "GID")]
    else:
        schema, row_type = _holder(models.Book, "title", BookChild)
        target = row_type
        scalar = "title"
        leaf = ("gid", "exact")
        form_key = "gid"
        expected = [(book, "plain")]
    decoder = kind in {"own-decoding", "class-inherited", "plain"}
    accepted = global_id_for(target, saved_pk(book)) if decoder else "plain"
    sqls = record_compiled_sql()
    positive = _post(schema, _document(schema, scalar), _where(schema, leaf, accepted))
    assert positive == rows_page(row_type, expected)
    boundary = len(sqls)
    value = "\ud800" if bad_text == "surrogate" else "a\x00b"
    payload = _post(schema, _document(schema, scalar), _where(schema, leaf, value))
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["rows"]
    assert root_table_sql(sqls[boundary:], models.Book) == []
    assert root_table_sql(sqls[boundary:], models.Shelf) == []
    return payload, form_key


_SURROGATE = ("Text contains invalid Unicode (unpaired surrogate code points).", "invalid")
_NUL = ("Null characters are not allowed.", "null_characters_not_allowed")

# (surface, kind, bad text, the form error an own binding answers it with).
_OWN_BINDING_REFUSALS = [
    (
        "root",
        "own-raw",
        "surrogate",
        _SURROGATE,
    ),
    (
        "root",
        "own-raw",
        "nul",
        _NUL,
    ),
    (
        "root",
        "own-decoding",
        "surrogate",
        _SURROGATE,
    ),
    (
        "root",
        "own-decoding",
        "nul",
        _NUL,
    ),
    (
        "root",
        "class-raw",
        "surrogate",
        _SURROGATE,
    ),
    (
        "projected",
        "method",
        "surrogate",
        _SURROGATE,
    ),
    (
        "projected",
        "method",
        "nul",
        _NUL,
    ),
    (
        "projected",
        "own-raw",
        "surrogate",
        _SURROGATE,
    ),
    (
        "projected",
        "own-raw",
        "nul",
        _NUL,
    ),
    (
        "projected",
        "own-decoding",
        "surrogate",
        _SURROGATE,
    ),
    (
        "projected",
        "own-decoding",
        "nul",
        _NUL,
    ),
]


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "surface",
        "kind",
        "bad_text",
        "refusal",
    ),
    _OWN_BINDING_REFUSALS,
    ids=["-".join(case[:3]) for case in _OWN_BINDING_REFUSALS],
)
def test_globalid_consumer_binding_refusals_follow_the_filter_that_actually_runs(
    surface: str,
    kind: str,
    bad_text: str,
    refusal: tuple[str, str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Own bindings refuse unstoreable text as the form's own error, keyed on the leaf.

    An instance callable, a class override and a ``method=`` own their binding, so the
    text reaches the form's storable-text check. Inherited decoders keep
    ``GLOBALID_INVALID``
    (``test_an_inherited_globalid_decoder_refuses_unstorable_text_as_an_invalid_global_id``).
    """
    payload, form_key = _globalid_refusal(surface, kind, bad_text, record_compiled_sql)
    message, code = refusal
    assert json_at(payload, "errors", 0, "message") == "Invalid filter input"
    assert json_at(payload, "errors", 0, "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {form_key: [{"message": message, "code": code}]},
    }


_MALFORMED_GLOBALID = (
    "Invalid GlobalID: {} is not a valid GlobalID (malformed base64 or not a "
    "'type_name:node_id' shape)."
)

# (surface, kind, bad text, the refusal the package decoder answers it with).
_DECODER_REFUSALS = [
    (
        "root",
        "class-inherited",
        "surrogate",
        _MALFORMED_GLOBALID.format("'\\ud800'"),
    ),
    (
        "projected",
        "plain",
        "surrogate",
        _MALFORMED_GLOBALID.format("'\\ud800'"),
    ),
    (
        "projected",
        "plain",
        "nul",
        _MALFORMED_GLOBALID.format("'a\\x00b'"),
    ),
]


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "surface",
        "kind",
        "bad_text",
        "message",
    ),
    _DECODER_REFUSALS,
    ids=["-".join(case[:3]) for case in _DECODER_REFUSALS],
)
def test_an_inherited_globalid_decoder_refuses_unstorable_text_as_an_invalid_global_id(
    surface: str,
    kind: str,
    bad_text: str,
    message: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The package decoder, inherited or plain, refuses unstoreable text as ``GLOBALID_INVALID``."""
    payload, _form_key = _globalid_refusal(surface, kind, bad_text, record_compiled_sql)
    assert json_at(payload, "errors", 0, "extensions") == {"code": "GLOBALID_INVALID"}
    assert json_str(payload, "errors", 0, "message") == message, payload


def _encode_by_name(
    type_cls: type[DjangoType],
    _model: type[django_models.Model],
    _root: object,
) -> str:
    """A ``callable`` GlobalID strategy: encode-only, no decode path."""
    return f"Encoded{type_cls.__name__}"


def _node_id(value: object) -> str:
    """The node id of a GlobalID value a consumer decoder receives, decoded by its own code."""
    return relay.GlobalID.from_id(str(value)).node_id


class _DecodingGlobalIDFilter(GlobalIDFilter):
    """A class-level ``filter`` override: the consumer's own decode of its value."""

    @override
    def filter(self, qs: django_models.QuerySet[_M], value: object) -> django_models.QuerySet[_M]:
        if value in (None, ""):
            return qs
        return qs.filter(pk=_node_id(value))


class _MethodGenres(FilterSet):
    gid = GlobalIDFilter(field_name="id", method="filter_gid")

    class Meta:
        model = models.Genre
        fields = []

    def filter_gid(
        self,
        queryset: django_models.QuerySet[models.Genre],
        _name: str,
        value: object,
    ) -> django_models.QuerySet[models.Genre]:
        return queryset.filter(pk=_node_id(value))


class _OverrideGenres(FilterSet):
    gid = _DecodingGlobalIDFilter(field_name="id")

    class Meta:
        model = models.Genre
        fields = []


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    "filterset",
    [_MethodGenres, _OverrideGenres],
    ids=["method", "class-filter-override"],
)
def test_globalid_consumer_decoder_on_a_callable_strategy_type_serves_its_own_decode(
    filterset: type[FilterSet],
) -> None:
    """A consumer decoder of a ``callable`` type's own id builds and answers the row it decodes.

    The value reaches the consumer's code undecoded
    (``filters/sets.py::_decodes_before_binding``), so the encode-only audit does not ask
    it: the id the type emits filters to its row.
    """
    first = models.Genre.objects.create(pk=7451, name="first")
    models.Genre.objects.create(pk=7452, name="second")
    schema, _row_type = _holder(models.Genre, "name", filterset, strategy=_encode_by_name)
    listed = _post(schema, _document(schema, "name"), {})
    emitted = json_str(listed, "data", "rows", "edges", 0, "node", "id")
    assert relay.GlobalID.from_id(emitted).type_name == "EncodedOwnedFilterRoot"

    payload = _post(schema, _document(schema, "name"), _where(schema, ("gid", "exact"), emitted))

    assert payload == {
        "data": {
            "rows": {"totalCount": 1, "edges": [{"node": {"id": emitted, "name": "first"}}]},
        },
    }
    assert relay.GlobalID.from_id(emitted).node_id == str(saved_pk(first))


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_globalid_declared_reentry_decodes_against_the_secondary_its_set_is_bound_to() -> None:
    """A declared re-entry onto a ``type`` secondary builds and serves beside a ``callable`` primary.

    ``ReentryBooks.shelf`` -> ``ReentryShelves.books`` -> ``ReentryBooks``: the nested
    ``id`` runs in the set the secondary is bound to, so it decodes the secondary's ids
    and answers every book sharing a shelf with the one it names.
    """

    class ReentryShelves(FilterSet):
        books = RelatedFilter(lambda: ReentryBooks, field_name="books")

        class Meta:
            model = models.Shelf
            fields = []

    class ReentryBooks(FilterSet):
        shelf = RelatedFilter(ReentryShelves, field_name="shelf")

        class Meta:
            model = models.Book
            fields = {"id": ["exact"]}

    near = models.Shelf.objects.create(
        pk=7451,
        branch=models.Branch.objects.create(pk=7451, name="near"),
        code="NEAR",
    )
    far = models.Shelf.objects.create(
        pk=7452,
        branch=models.Branch.objects.create(pk=7452, name="far"),
        code="FAR",
    )
    named = models.Book.objects.create(pk=7451, shelf=near, title="named")
    beside = models.Book.objects.create(pk=7452, shelf=near, title="beside")
    models.Book.objects.create(pk=7453, shelf=far, title="elsewhere")
    primary = make_django_type(
        "ReentryBookPrimary",
        models.Book,
        ("id", "title"),
        meta_extra={"primary": True, "globalid_strategy": _encode_by_name},
    )
    shelf_type = make_django_type("ReentryShelf", models.Shelf, ("id", "code"))
    schema, row_type = _holder(
        models.Book,
        "title",
        ReentryBooks,
        targets=(primary, shelf_type),
        primary=False,
    )

    payload = _post(
        schema,
        _document(schema, "title"),
        _where(
            schema,
            (
                "shelf",
                "books",
                "some",
                "id",
                "exact",
            ),
            global_id_for(row_type, saved_pk(named)),
        ),
    )

    assert payload == rows_page(row_type, [(named, "named"), (beside, "beside")])

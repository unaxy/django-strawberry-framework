"""``some`` / ``none`` / ``every`` and ``<relation>IsNull`` keep the rows their words say, over HTTP.

Each row posts one ``filter`` to the shipped schema as an anonymous and as a staff viewer, on the
sync and the async view, and pins the exact rows and the one library statement they cost. The
seeded rows make every operator discriminating: a genre whose only book is a ``repair`` one
(``BookType.get_queryset`` hides it from non-staff), a genre with no book, a book whose
``subtitle`` is NULL, and a branch whose shelves ``BranchFilter.shelves``'s ``queryset=`` does not
admit. A hidden or unadmitted child counts as no child; a child whose predicate is NULL does not
match it; an empty wrapper and an empty to-one branch are no test, while ``every: {}`` is one that
every row passes.
"""

import pytest
from apps.library import models
from asgiref.sync import async_to_sync
from config import schema as config_schema
from django.contrib.auth.models import User
from django.db import connection
from django.test import AsyncClient, Client
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    response_json,
    statement_table,
)

from django_strawberry_framework.testing import AsyncTestClient

_SHIPPED = SchemaMount(
    __name__,
    "graphql-quantifiers/",
    async_route="graphql-quantifiers-async/",
)
urlpatterns = _SHIPPED.urlpatterns

_transports = pytest.mark.parametrize("transport", ["sync", "async"])


def _post(document: str, *, transport: str, staff: bool = False) -> tuple[JSONObject, list[str]]:
    """Post ``document`` to the shipped schema; return the payload and its library statements."""
    viewer = User.objects.create_user("quantifier_staff", is_staff=True) if staff else None
    with (
        _SHIPPED.serving(config_schema.schema),
        CaptureQueriesContext(connection) as captured,
    ):
        if transport == "async":
            async_client = AsyncClient()
            if viewer is not None:
                async_client.force_login(viewer)
            result = async_to_sync(AsyncTestClient(client=async_client).query)(
                document,
                assert_no_errors=False,
                url="/graphql-quantifiers-async/",
            )
            payload = response_json(result.response)
        else:
            client = Client()
            if viewer is not None:
                client.force_login(viewer)
            payload = graphql_payload(document, client=client, url="/graphql-quantifiers/")
    return payload, [sql for sql in captured_sql(captured) if '"library_' in sql]


def _assert_rows(
    root: str,
    label: str,
    where: str,
    expected: list[str],
    *,
    transport: str,
    staff: bool = False,
) -> None:
    """Assert ``where`` keeps exactly ``expected`` of ``root``, in one library statement."""
    payload, sql = _post(
        f"{{ {root}(filter: {where}) {{ {label} }} }}",
        transport=transport,
        staff=staff,
    )
    assert payload == {"data": {root: [{label: name} for name in expected]}}, payload
    assert len(sql) == 1, sql


#: Every genre ``_genres`` seeds, in the order the root lists them.
_GENRES = [
    "bare",
    "hidden",
    "mixed",
    "plain",
    "nulls",
    "other",
]


def _genres() -> None:
    """Seed genres over three books: a match, one with a NULL subtitle, a hidden non-match.

    ``bare`` has no book, ``hidden`` the hidden one alone, ``mixed`` the match and the hidden
    one, ``plain`` the match alone, ``nulls`` the match and the NULL, ``other`` the NULL alone.
    """
    branch = models.Branch.objects.create(name="Branch", city="Boston")
    shelf = models.Shelf.objects.create(code="S-1", topic="general", branch=branch)
    emma = models.Book.objects.create(title="Emma", subtitle="a", shelf=shelf)
    persuasion = models.Book.objects.create(title="Persuasion", subtitle=None, shelf=shelf)
    rust = models.Book.objects.create(
        title="Rust",
        subtitle="z",
        shelf=shelf,
        circulation_status="repair",
    )
    members: tuple[list[models.Book], ...] = (
        [],
        [rust],
        [emma, rust],
        [emma],
        [emma, persuasion],
        [persuasion],
    )
    for name, books in zip(_GENRES, members, strict=True):
        models.Genre.objects.create(name=name).books.set(books)


#: The books a genre page lists for a genre the viewer sees none of.
_NO_BOOK: list[str] = []

_A = '{ subtitle: { exact: "a" } }'
_TITLED_PERSUASION = '{ title: { exact: "Persuasion" } }'
_NAMED_BARE = '{ name: { exact: "bare" } }'

#: One ``GenreFilter`` input, the genres an anonymous viewer gets and the ones staff gets.
_GENRE_ROWS: dict[str, tuple[str, list[str], list[str]]] = {
    "some-empty": (
        "{ books: { some: {} } }",
        [
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
        [
            "hidden",
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
    ),
    "none-empty": ("{ books: { none: {} } }", ["bare", "hidden"], ["bare"]),
    "every-empty": ("{ books: { every: {} } }", _GENRES, _GENRES),
    "some-null-leaf": (
        "{ books: { some: { subtitle: null } } }",
        [
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
        [
            "hidden",
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
    ),
    "none-null-leaf": ("{ books: { none: { subtitle: null } } }", ["bare", "hidden"], ["bare"]),
    "every-null-leaf": ("{ books: { every: { subtitle: null } } }", _GENRES, _GENRES),
    "some-empty-text-still-asks-for-a-row": (
        '{ books: { some: { title: { iContains: "" } } } }',
        [
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
        [
            "hidden",
            "mixed",
            "plain",
            "nulls",
            "other",
        ],
    ),
    "some": (
        f"{{ books: {{ some: {_A} }} }}",
        ["mixed", "plain", "nulls"],
        ["mixed", "plain", "nulls"],
    ),
    "none-allows-a-null-child": (
        f"{{ books: {{ none: {_A} }} }}",
        ["bare", "hidden", "other"],
        ["bare", "hidden", "other"],
    ),
    "every-fails-on-a-null-child": (
        f"{{ books: {{ every: {_A} }} }}",
        [
            "bare",
            "hidden",
            "mixed",
            "plain",
        ],
        ["bare", "plain"],
    ),
    "not-some": (
        f"{{ not: {{ books: {{ some: {_A} }} }} }}",
        ["bare", "hidden", "other"],
        ["bare", "hidden", "other"],
    ),
    "not-none": (
        f"{{ not: {{ books: {{ none: {_A} }} }} }}",
        ["mixed", "plain", "nulls"],
        ["mixed", "plain", "nulls"],
    ),
    "not-every": (
        f"{{ not: {{ books: {{ every: {_A} }} }} }}",
        ["nulls", "other"],
        [
            "hidden",
            "mixed",
            "nulls",
            "other",
        ],
    ),
    "some-and-every": (
        f"{{ books: {{ some: {_A}, every: {_A} }} }}",
        ["mixed", "plain"],
        ["plain"],
    ),
    "some-any-and-none": (
        f"{{ books: {{ some: {{}}, none: {_A} }} }}",
        ["other"],
        ["hidden", "other"],
    ),
    "all-three-operators": (
        f"{{ books: {{ every: {{}}, none: {_TITLED_PERSUASION}, some: {_A} }} }}",
        ["mixed", "plain"],
        ["mixed", "plain"],
    ),
    "and-arms": (
        f"{{ and: [{{ books: {{ some: {_A} }} }}, {{ books: {{ none: {_TITLED_PERSUASION} }} }}] }}",
        ["mixed", "plain"],
        ["mixed", "plain"],
    ),
    "or-arms": (
        f"{{ or: [{{ books: {{ none: {{}} }} }}, {{ books: {{ some: {_TITLED_PERSUASION} }} }}] }}",
        [
            "bare",
            "hidden",
            "nulls",
            "other",
        ],
        ["bare", "nulls", "other"],
    ),
    "nested-wrappers": (
        '{ books: { every: { genres: { some: { name: { exact: "plain" } } } } } }',
        [
            "bare",
            "hidden",
            "mixed",
            "plain",
        ],
        ["bare", "plain"],
    ),
    "nested-none-under-some": (
        '{ books: { some: { genres: { none: { name: { exact: "plain" } } } } } }',
        ["nulls", "other"],
        [
            "hidden",
            "mixed",
            "nulls",
            "other",
        ],
    ),
    "empty-wrapper": ("{ books: {} }", _GENRES, _GENRES),
    "null-operator": ("{ books: { some: null } }", _GENRES, _GENRES),
    "null-wrapper": ("{ books: null }", _GENRES, _GENRES),
    "not-an-empty-wrapper": ("{ not: { books: {} } }", _GENRES, _GENRES),
    "not-every-empty": ("{ not: { books: { every: {} } } }", [], []),
    "or-an-empty-wrapper": (f"{{ or: [{{ books: {{}} }}, {_NAMED_BARE}] }}", ["bare"], ["bare"]),
    "or-every-empty": (
        f"{{ or: [{{ books: {{ every: {{}} }} }}, {_NAMED_BARE}] }}",
        _GENRES,
        _GENRES,
    ),
}


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [(where, anonymous) for where, anonymous, _staff in _GENRE_ROWS.values()],
    ids=list(_GENRE_ROWS),
)
def test_a_many_to_many_quantifier_counts_the_books_an_anonymous_viewer_sees(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """A ``repair`` book is no book: ``none`` keeps its genre and ``every`` never fails on it."""
    _genres()
    _assert_rows("allLibraryGenres", "name", where, expected, transport=transport)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [(where, staff) for where, _anonymous, staff in _GENRE_ROWS.values()],
    ids=list(_GENRE_ROWS),
)
def test_a_many_to_many_quantifier_counts_every_book_for_staff(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """Staff sees the ``repair`` book, so it satisfies ``some`` and fails ``every``."""
    _genres()
    _assert_rows("allLibraryGenres", "name", where, expected, transport=transport, staff=True)


#: The branches ``_branches`` seeds, in the order the root lists them.
_BRANCHES = [
    "Full",
    "Mixed",
    "Other",
    "Outside",
    "Secret",
    "Shelfless",
]


def _branches() -> None:
    """Seed branches over admitted (``permanent collection``), secret and seasonal shelves."""
    shelves = (
        (("A", "permanent collection"),),
        (("A", "permanent collection"), ("Z", "secret"), ("Y", "seasonal")),
        (("B", "permanent collection"),),
        (("A", "seasonal"),),
        (("A", "secret"),),
        (),
    )
    for name, held in zip(_BRANCHES, shelves, strict=True):
        branch = models.Branch.objects.create(name=name, city="Boston")
        for code, topic in held:
            _ = models.Shelf.objects.create(code=code, topic=topic, branch=branch)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize("staff", [False, True], ids=["anonymous", "staff"])
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ some: {} }", ["Full", "Mixed", "Other"], id="some-empty"),
        pytest.param("{ none: {} }", ["Outside", "Secret", "Shelfless"], id="none-empty"),
        pytest.param("{ every: {} }", _BRANCHES, id="every-empty"),
        pytest.param('{ some: { code: { exact: "A" } } }', ["Full", "Mixed"], id="some"),
        pytest.param(
            '{ none: { code: { exact: "A" } } }',
            [
                "Other",
                "Outside",
                "Secret",
                "Shelfless",
            ],
            id="none",
        ),
        pytest.param(
            '{ every: { code: { exact: "A" } } }',
            [
                "Full",
                "Mixed",
                "Outside",
                "Secret",
                "Shelfless",
            ],
            id="every",
        ),
    ],
)
def test_a_reverse_key_quantifier_counts_the_shelves_the_declaration_admits(
    where: str,
    expected: list[str],
    *,
    staff: bool,
    transport: str,
) -> None:
    """A shelf outside ``BranchFilter.shelves``'s ``queryset=`` is no shelf, for staff too.

    ``Mixed`` holds an admitted ``A`` beside two unadmitted shelves of other codes, so
    ``every`` keeps it; ``Outside`` holds an unadmitted ``A`` alone, so ``some`` drops it.
    """
    _branches()
    _assert_rows(
        "allLibraryBranches",
        "name",
        f"{{ shelves: {where} }}",
        expected,
        transport=transport,
        staff=staff,
    )


#: One ``ShelfFilter`` input, the shelves an anonymous viewer gets and the ones staff gets.
#: ``closed`` stands at a ``restricted`` branch, which ``BranchType`` hides from non-staff.
_SHELF_ROWS: dict[str, tuple[str, list[str], list[str]]] = {
    "flag-true": ("{ branchIsNull: true }", ["closed"], []),
    "flag-false": ("{ branchIsNull: false }", ["open"], ["open", "closed"]),
    "flag-null": ("{ branchIsNull: null }", ["open", "closed"], ["open", "closed"]),
    "not-flag-true": ("{ not: { branchIsNull: true } }", ["open"], ["open", "closed"]),
    "not-flag-false": ("{ not: { branchIsNull: false } }", ["closed"], []),
    "flag-beside-its-branch": (
        '{ branchIsNull: false, branch: { name: { exact: "Closed" } } }',
        [],
        ["closed"],
    ),
    "empty-branch": ("{ branch: {} }", ["open", "closed"], ["open", "closed"]),
    "null-leaf-branch": ("{ branch: { name: null } }", ["open", "closed"], ["open", "closed"]),
    "empty-text-branch": (
        '{ branch: { name: { iContains: "" } } }',
        ["open", "closed"],
        ["open", "closed"],
    ),
    "empty-wrapper-branch": (
        "{ branch: { shelves: {} } }",
        ["open", "closed"],
        ["open", "closed"],
    ),
    "not-an-empty-branch": ("{ not: { branch: {} } }", ["open", "closed"], ["open", "closed"]),
    "every-under-a-branch-tests-the-row": (
        "{ branch: { shelves: { every: {} } } }",
        ["open"],
        ["open", "closed"],
    ),
    "named-branch": ('{ branch: { name: { iContains: "o" } } }', ["open"], ["open", "closed"]),
}


def _shelves() -> None:
    """Seed ``open`` at a public branch and ``closed`` at one hidden from non-staff."""
    for code, name, city in (("open", "Open", "Boston"), ("closed", "Closed", "restricted")):
        branch = models.Branch.objects.create(name=name, city=city)
        shelf = models.Shelf.objects.create(code=code, topic="general", branch=branch)
        _ = models.Book.objects.create(title=code, shelf=shelf)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [(where, anonymous) for where, anonymous, _staff in _SHELF_ROWS.values()],
    ids=list(_SHELF_ROWS),
)
def test_a_to_one_flag_reads_a_hidden_branch_as_none_for_an_anonymous_viewer(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """``branchIsNull: true`` keeps a shelf whose branch is hidden; an empty ``branch`` is no test."""
    _shelves()
    _assert_rows("allLibraryShelves", "code", where, expected, transport=transport)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [(where, staff) for where, _anonymous, staff in _SHELF_ROWS.values()],
    ids=list(_SHELF_ROWS),
)
def test_a_to_one_flag_reads_every_branch_for_staff(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """No shelf stands at a branch staff cannot see, so ``branchIsNull: true`` keeps none."""
    _shelves()
    _assert_rows("allLibraryShelves", "code", where, expected, transport=transport, staff=True)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        pytest.param("{ shelf: { branch: {} } }", ["open", "closed"], id="nested-empty-branch"),
        pytest.param("{ shelf: { branchIsNull: true } }", ["closed"], id="nested-flag"),
        pytest.param("{ shelfIsNull: true }", [], id="own-flag"),
    ],
)
def test_an_empty_to_one_branch_constrains_nothing_through_another_branch(
    where: str,
    expected: list[str],
    transport: str,
) -> None:
    """``shelf: { branch: {} }`` keeps every book, one on a shelf of a hidden branch included."""
    _shelves()
    _assert_rows("allLibraryBooks", "title", where, expected, transport=transport)


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "form_key"),
    [
        pytest.param("{ loans: { some: LEAF } }", "loans__some", id="some"),
        pytest.param("{ loans: { none: LEAF } }", "loans__none", id="none"),
        pytest.param("{ loans: { every: LEAF } }", "loans__every", id="every"),
        pytest.param("{ or: [{ loans: { every: LEAF } }] }", "or_0__loans__every", id="or-arm"),
        pytest.param("{ not: { loans: { none: LEAF } } }", "not__loans__none", id="not-arm"),
        pytest.param(
            "{ shelf: { books: { some: { loans: { every: LEAF } } } } }",
            "shelf__books__some__loans__every",
            id="under-a-to-one-branch",
        ),
    ],
)
def test_a_leaf_refused_under_a_quantifier_names_the_operator_in_its_error_key(
    where: str,
    form_key: str,
    transport: str,
) -> None:
    """The error key is the path from the request root, the operator included."""
    leaf = '{ patron: { emailMustHaveAtSign: { exact: "nobody" } } }'
    payload, _sql = _post(
        f"{{ allLibraryBooks(filter: {where.replace('LEAF', leaf)}) {{ title }} }}",
        transport=transport,
    )
    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {
            f"{form_key}__patron__email_must_have_at_sign": [
                {"message": "missing @", "code": "missing_at_sign"},
            ],
        },
    }, payload


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("document", "message"),
    [
        pytest.param(
            '{ allLibraryBranches(filter: { shelves: { code: { exact: "A" } } }) { name } }',
            "Expected value of type 'ShelfFilterListRelationInputType' not to include unknown field 'code'",
            id="leaf-without-an-operator",
        ),
        pytest.param(
            "{ allLibraryBranches(filter: { shelves: { isNull: true } }) { name } }",
            "Expected value of type 'ShelfFilterListRelationInputType' not to include unknown field 'isNull'",
            id="null-test-in-the-wrapper",
        ),
        pytest.param(
            "{ allLibraryBranches(filter: { shelvesIsNull: true }) { name } }",
            "Expected value of type 'BranchFilterInputType' not to include unknown field 'shelvesIsNull'",
            id="flag-over-a-to-many-branch",
        ),
        pytest.param(
            "{ allLibraryShelves(filter: { branch: { some: {} } }) { code } }",
            "Expected value of type 'BranchFilterInputType' not to include unknown field 'some'",
            id="operator-over-a-to-one-branch",
        ),
        pytest.param(
            '{ allLibraryShelves(filter: { branchIsNull: "yes" }) { code } }',
            'Boolean cannot represent a non boolean value: "yes"',
            id="flag-of-another-type",
        ),
    ],
)
def test_a_shape_the_relation_does_not_take_fails_validation(
    document: str,
    message: str,
    transport: str,
) -> None:
    """Each relation takes one shape, and the schema refuses the other before any read."""
    payload, sql = _post(document, transport=transport)
    assert payload["data"] is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_str(errors[0], "message").startswith(message), payload
    assert sql == []


@pytest.mark.django_db
@_transports
@pytest.mark.parametrize(
    ("where", "total", "page"),
    [
        pytest.param(
            '{ some: { title: { iContains: "" } } }',
            4,
            [("mixed", ["Emma"]), ("nulls", ["Emma", "Persuasion"])],
            id="some",
        ),
        pytest.param(
            "{ every: { subtitle: { isNull: true } } }",
            3,
            [("bare", _NO_BOOK), ("hidden", _NO_BOOK)],
            id="every",
        ),
    ],
)
def test_a_quantified_connection_pages_and_counts_each_parent_once(
    where: str,
    total: int,
    page: list[tuple[str, list[str]]],
    transport: str,
) -> None:
    """A genre matching through two books is one edge and one of ``totalCount``.

    The filter adds no statement to the genre page, the optimizer's one books read and the count.
    """
    _genres()
    payload, sql = _post(
        "{ allLibraryGenresConnection("
        f"filter: {{ books: {where} }}, orderBy: [{{ name: ASC }}], first: 2) "
        "{ totalCount edges { node { name books { title } } } } }",
        transport=transport,
    )
    assert "errors" not in payload, payload
    genres = json_object(payload, "data", "allLibraryGenresConnection")
    assert genres["totalCount"] == total, payload
    # A genre's books carry no order of their own.
    assert [
        (
            json_at(edge, "node", "name"),
            sorted(json_str(book, "title") for book in json_list(edge, "node", "books")),
        )
        for edge in json_list(genres, "edges")
    ] == page, payload
    assert [statement_table(statement) for statement in sql] == [
        "library_genre",
        "library_book",
        "library_genre",
    ], sql

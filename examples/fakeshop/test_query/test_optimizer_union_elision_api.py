"""Live GraphQL HTTP tests: FK-id elision below a union-typed list root.

The branches reach the same ``loansConnection`` response path with
different sub-selections below ``patron``: the Book branch selects only
``patron { id }``, which the optimizer may elide to a pk-only stub, while
the Patron branch selects ``patron { id name }``. Execution order within
the operation must not change either answer: the id-only branch's stub
never serves the fuller branch, whose ``name`` is the patron's real name.
The same document runs on the sync route and, with an ``async def`` root,
on the async route.
"""

import asyncio
from typing import Annotated

import pytest
import strawberry
from apps.library.models import Book, Branch, Loan, Patron, Shelf
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_success,
    json_list,
    json_object,
    response_json,
)
from strategy_schemas import make_django_type

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.testing import AsyncTestClient

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("private_registry")]

_MOUNT = SchemaMount(
    __name__,
    "graphql-union-elision/",
    async_route="graphql-union-elision-async/",
)
urlpatterns = _MOUNT.urlpatterns

#: Both branches, differing only below ``patron``.
_QUERY = """
query($order: String!) { parents(order: $order) {
  ... on BookType { loansConnection { edges { node { note patron { id } } } } }
  ... on PatronType { loansConnection { edges { node { note patron { id name } } } } }
} }
"""

_ASYNC_QUERY = _QUERY.replace("parents(order:", "parentsAsync(order:")


def _seed() -> None:
    """One branch, one book, one patron and the loan joining them."""
    shelf = Shelf.objects.create(code="A1", branch=Branch.objects.create(name="central"))
    book = Book.objects.create(title="t1", shelf=shelf)
    patron = Patron.objects.create(name="Ada")
    Loan.objects.create(book=book, patron=patron, note="n1")


def _schema(*, async_root: bool = False) -> DjangoSchema:
    """The union-list schema over the library models, optimizer mounted."""
    book_type = make_django_type("BookType", Book, ("id", "title", "loans"))
    patron_type = make_django_type("PatronType", Patron, ("id", "name", "loans"))
    make_django_type(
        "LoanType",
        Loan,
        (
            "id",
            "note",
            "book",
            "patron",
        ),
    )
    finalize_django_types()
    union_type = Annotated[book_type | patron_type, strawberry.union("BookOrPatron")]

    def _parents(order: str) -> list[Book | Patron | None]:
        one_book = Book.objects.order_by("pk").first()
        one_patron = Patron.objects.order_by("pk").first()
        return [one_book, one_patron] if order == "book-first" else [one_patron, one_book]

    async def _parents_async(order: str) -> list[Book | Patron | None]:
        one_book = await Book.objects.order_by("pk").afirst()
        one_patron = await Patron.objects.order_by("pk").afirst()
        return [one_book, one_patron] if order == "book-first" else [one_patron, one_book]

    if async_root:
        fields = {
            "__annotations__": {"parentsAsync": list[union_type]},
            "parentsAsync": strawberry.field(resolver=_parents_async),
        }
    else:
        fields = {
            "__annotations__": {"parents": list[union_type]},
            "parents": strawberry.field(resolver=_parents),
        }
    query_cls = strawberry.type(type("Query", (), fields))
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _patron_names(data: JSONObject, root_key: str) -> list[object]:
    """Each parent's loan patron ``name``, or ``"<absent>"`` when unselected."""
    names: list[object] = []
    for item in json_list(data, root_key):
        for edge in json_list(item, "loansConnection", "edges"):
            patron = json_object(json_object(edge, "node"), "patron")
            names.append(patron.get("name", "<absent>"))
    return names


@pytest.mark.parametrize(
    ("order", "expected"),
    [("book-first", ["<absent>", "Ada"]), ("patron-first", ["Ada", "<absent>"])],
)
def test_union_branches_keep_their_own_patron_selection(order: str, expected: list[str]) -> None:
    """The id-only branch never stubs the fuller branch, in either order."""
    _seed()
    with _MOUNT.serving(_schema()):
        data = assert_graphql_success(
            _QUERY,
            variables={"order": order},
            url="/graphql-union-elision/",
        )
    assert _patron_names(data, "parents") == expected


@pytest.mark.django_db(transaction=True)
def test_union_branches_keep_their_own_patron_selection_async() -> None:
    """The same document on the async executor, book executed first."""
    _seed()

    async def send() -> JSONObject:
        result = await AsyncTestClient(path="/graphql-union-elision-async/").query(
            _ASYNC_QUERY,
            variables={"order": "book-first"},
        )
        return response_json(result.response)

    with _MOUNT.serving(_schema(async_root=True)):
        payload = asyncio.run(send())
    assert "errors" not in payload, payload
    assert _patron_names(json_object(payload, "data"), "parentsAsync") == ["<absent>", "Ada"]

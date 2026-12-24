"""Live HTTP form tests: omitted, supplied, replaced and null-cleaned relation keys, refusals."""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from typing import TypeAlias

import pytest
import strawberry
from apps.library import models
from apps.products import models as product_models
from apps.products.services import seed_data
from django import forms
from django.db import connection
from django.db.models import ForeignKey, Model, QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    json_at,
    json_list,
    post_lock_rereads,
    statement_counts,
    table_reads,
)
from strawberry import relay
from strawberry.utils.str_converters import to_camel_case
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import (
    call_method,
    dict_of,
    get_item,
    pk_of,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result
from tests._catalog_data import categories_from_seed
from tests._idioms import PingQuery

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-form-relations/")
urlpatterns = _MOUNT.urlpatterns


def _schema(mutation: type[object]) -> DjangoSchema:
    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(query=PingQuery, mutation=mutation, extensions=[lambda: optimizer])


_post = _MOUNT.payload


def _relation_error(field: str) -> JSONObject:
    """The independent public relation decode error selected by these operations."""
    return {
        "field": field,
        "messages": [f"Invalid id for relation {field!r}."],
        "codes": ["invalid"],
        "path": [field],
    }


def _book() -> models.Book:
    branch = models.Branch.objects.create(name="Form relation branch")
    shelf = models.Shelf.objects.create(code="Form relation shelf", branch=branch)
    return models.Book.objects.create(title="Original", shelf=shelf)


def _book_schema() -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    class GenreNode(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)

    class BookNode(DjangoType):
        class Meta:
            model = models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    class BookForm(forms.ModelForm[models.Book]):
        genres = forms.ModelMultipleChoiceField(
            queryset=models.Genre.objects.all(),
            to_field_name="name",
            required=False,
        )

        class Meta:
            model = models.Book
            fields = ("title", "shelf", "genres")

    class UpdateBook(DjangoModelFormMutation):
        class Meta:
            form_class = BookForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_book = DjangoMutationField(UpdateBook)

    assert registry.get(models.Shelf) is ShelfNode
    return _schema(Mutation), BookNode, GenreNode


_BOOK_UPDATE = (
    "mutation($id: ID!, $d: BookFormPartialInput!){ updateBook(id:$id, data:$d){ "
    "node{ title } errors{ field messages codes path } } }"
)


#: Marks a ``genres`` value the update sends as the Relay id list of the ``Selected genre``.
_SEND_SELECTED = "selected"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored", "sent", "members"),
    [
        pytest.param("Selected genre", {}, ["Selected genre"], id="omitted"),
        pytest.param(
            "Previous genre",
            {"genres": _SEND_SELECTED},
            ["Selected genre"],
            id="supplied",
        ),
        pytest.param("Selected genre", {"genres": []}, [], id="empty-list"),
        pytest.param("Selected genre", {"genres": None}, [], id="explicit-null"),
    ],
)
def test_form_m2m_name_keys_preserve_omission_and_obey_explicit_replacement(
    stored: str,
    sent: dict[str, object],
    members: list[str],
) -> None:
    """An omitted name-keyed set survives, a supplied set replaces, and either empty shape clears."""
    book = _book()
    selected = models.Genre.objects.create(name="Selected genre")
    _ = models.Genre.objects.create(name="Previous genre")
    book.genres.add(models.Genre.objects.get(name=stored))
    schema, book_type, genre_type = _book_schema()
    selected_ids = [global_id_for(genre_type, selected.pk)]
    data: dict[str, object] = {
        "title": "Renamed",
        **{key: selected_ids if value == _SEND_SELECTED else value for key, value in sent.items()},
    }

    payload = _post(
        schema,
        _BOOK_UPDATE,
        {"id": global_id_for(book_type, book.pk), "d": data},
    )
    assert payload == {"data": {"updateBook": {"node": {"title": "Renamed"}, "errors": []}}}
    book.refresh_from_db()
    assert book.title == "Renamed"
    assert list(book.genres.order_by("pk").values_list("name", flat=True)) == members
    assert book.shelf_id == models.Shelf.objects.get().pk
    assert list(models.Genre.objects.order_by("pk").values_list("name", flat=True)) == [
        "Selected genre",
        "Previous genre",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("value", "genre_reads", "locked_reads"),
    [pytest.param("omitted", 3, 0, id="omitted"), pytest.param("supplied", 4, 1, id="supplied")],
)
def test_form_m2m_member_with_an_empty_name_is_preserved_or_attached(
    value: str,
    genre_reads: int,
    locked_reads: int,
) -> None:
    """An empty form key names a real M2M member, omitted or supplied.

    An omitted ``genres`` cleans its initial, the stored members (three genre reads); a
    supplied one decodes its member first (four, plus the post-lock re-read where rows lock).
    """
    book = _book()
    empty = models.Genre.objects.create(name="")
    schema, book_type, genre_type = _book_schema()
    data: dict[str, object] = {"title": "Renamed"}
    if value == "omitted":
        book.genres.add(empty)
    else:
        data["genres"] = [global_id_for(genre_type, empty.pk)]
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            _BOOK_UPDATE,
            {"id": global_id_for(book_type, book.pk), "d": data},
        )
    assert payload == {"data": {"updateBook": {"node": {"title": "Renamed"}, "errors": []}}}
    book.refresh_from_db()
    assert book.title == "Renamed"
    assert list(book.genres.values_list("pk", flat=True)) == [empty.pk]
    reads = [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("SELECT")
        and 'FROM "library_genre"' in query["sql"]
    ]
    assert len(reads) == genre_reads + post_lock_rereads(locked_reads), reads


def _hiding_genre_book_schema() -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    """A ``ModelForm`` create over ``Book`` whose Relay ``genres`` target hides ``Hidden*`` rows."""

    class GenreNode(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Genre],
            info: strawberry.Info,
        ) -> QuerySet[models.Genre]:
            del cls, info
            return queryset.exclude(name__startswith="Hidden")

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)

    class BookNode(DjangoType):
        class Meta:
            model = models.Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    class BookForm(forms.ModelForm[models.Book]):
        class Meta:
            model = models.Book
            fields = ("title", "shelf", "genres")

    class CreateBook(DjangoModelFormMutation):
        class Meta:
            form_class = BookForm
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_book = DjangoMutationField(CreateBook)

    del BookNode
    return _schema(Mutation), ShelfNode, GenreNode


def _create_book_with_relay_genre(name: str) -> tuple[JSONObject, models.Genre]:
    """Create a book over a hook hiding ``Hidden*`` genres, sending the genre ``name``."""
    shelf = models.Shelf.objects.create(
        code="Relay hidden shelf",
        branch=models.Branch.objects.create(name="Relay hidden branch"),
    )
    genre = models.Genre.objects.create(name=name)
    schema, shelf_type, genre_type = _hiding_genre_book_schema()
    payload = _post(
        schema,
        "mutation($d: BookFormInput!){ createBook(data:$d){ node{ title } "
        "errors{ field messages codes path } } }",
        {
            "d": {
                "title": "Relay member",
                "shelfId": global_id_for(shelf_type, shelf.pk),
                "genres": [global_id_for(genre_type, genre.pk)],
            },
        },
    )
    return payload, genre


@pytest.mark.django_db
def test_form_relay_m2m_member_the_target_hook_hides_is_refused() -> None:
    """A Relay ``GlobalID`` M2M member the target type hides is the ``genres`` relation error.

    The form's multi-relation decode checks every member against ``GenreNode.get_queryset``:
    a hidden genre answers the relation's ``invalid`` error keyed ``genres`` and no book is
    written. The same request over a visible genre attaches it
    (``test_form_relay_m2m_member_the_target_hook_shows_is_attached``).
    """
    payload, _ = _create_book_with_relay_genre("Hidden genre")
    assert payload == {
        "data": {"createBook": {"node": None, "errors": [_relation_error("genres")]}},
    }
    assert not models.Book.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("length", [1, 5, 20])
def test_form_m2m_members_are_read_in_one_visibility_query(length: int) -> None:
    """A form's M2M id list is visibility-checked in one query, however many ids it carries.

    Every read through ``GenreNode.get_queryset`` carries its ``Hidden`` predicate, so the
    count is the decode's alone: one read, plus its post-lock re-read where rows lock.
    """
    shelf = models.Shelf.objects.create(
        code="Batched shelf",
        branch=models.Branch.objects.create(name="Batched branch"),
    )
    genres = [models.Genre.objects.create(name=f"Batched {index}") for index in range(length)]
    schema, shelf_type, genre_type = _hiding_genre_book_schema()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($d: BookFormInput!){ createBook(data:$d){ errors{ field } } }",
            {
                "d": {
                    "title": "Batched",
                    "shelfId": global_id_for(shelf_type, shelf.pk),
                    "genres": [global_id_for(genre_type, genre.pk) for genre in genres],
                },
            },
        )
    assert payload == {"data": {"createBook": {"errors": []}}}
    assert set(models.Book.objects.get().genres.all()) == set(genres)
    visibility_reads = [sql for sql in captured_sql(captured) if "Hidden" in sql]
    assert len(visibility_reads) == 1 + post_lock_rereads(1), visibility_reads


@pytest.mark.django_db
def test_form_relay_m2m_member_the_target_hook_shows_is_attached() -> None:
    """A Relay ``GlobalID`` M2M member the target type shows is attached to the created book."""
    payload, genre = _create_book_with_relay_genre("Shown")
    assert payload == {
        "data": {"createBook": {"node": {"title": "Relay member"}, "errors": []}},
    }
    assert list(models.Book.objects.get().genres.values_list("pk", flat=True)) == [genre.pk]


@pytest.mark.django_db
def test_sync_form_create_meeting_an_async_relation_hook_is_a_sync_misuse_error() -> None:
    """A sync form create whose relation target declares ``async def get_queryset`` fails loudly.

    The sync pipeline cannot await the hook's coroutine while it decodes ``categoryId``, so it
    closes it and raises: a top-level error naming the hook, ``data`` null, no row.
    """
    seed_data(0)
    (category,) = categories_from_seed(("Async hook category", False))

    async def _async_get_queryset(
        cls: type[DjangoType],
        queryset: QuerySet[product_models.Category],
        info: strawberry.Info,
    ) -> QuerySet[product_models.Category]:
        del cls, info
        return queryset

    # Built by ``type()``: an ``async def`` cannot override the base's sync hook in a class body.
    category_node = type(
        "CategoryNode",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": product_models.Category,
                    "fields": ("id", "name"),
                    "interfaces": (relay.Node,),
                },
            ),
            "get_queryset": classmethod(_async_get_queryset),
        },
    )
    assert issubclass(category_node, DjangoType)

    class ItemNode(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class ItemForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    class CreateItem(DjangoModelFormMutation):
        class Meta:
            form_class = ItemForm
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)

    del ItemNode
    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})

    payload = _post(
        schema,
        "mutation($d: ItemFormInput!){ createItem(data:$d){ node{ name } errors{ field } } }",
        {"d": {"name": "Async", "categoryId": global_id_for(category_node, category.pk)}},
    )

    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [
        (
            (
                "CategoryNode.get_queryset returned a coroutine in a sync resolver context. A "
                "form mutation runs its ORM pipeline synchronously (under one sync_to_async "
                "call on the async surface), so it cannot await an async get_queryset hook; "
                "redefine the target type's get_queryset as a sync method."
            ),
            ["createItem"],
        ),
    ], payload
    assert not product_models.Item.objects.filter(name="Async").exists()


def _loan_schema() -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    class PatronNode(DjangoType):
        class Meta:
            model = models.Patron
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class LoanNode(DjangoType):
        class Meta:
            model = models.Loan
            fields = ("id", "note")
            interfaces = (relay.Node,)

    class LoanForm(forms.ModelForm[models.Loan]):
        patron = forms.ModelChoiceField(queryset=models.Patron.objects.all(), to_field_name="name")

        class Meta:
            model = models.Loan
            fields = ("note", "patron")

    class UpdateLoan(DjangoModelFormMutation):
        class Meta:
            form_class = LoanForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_loan = DjangoMutationField(UpdateLoan)

    return _schema(Mutation), LoanNode, PatronNode


def _update_loan(
    patron_offset: int | None,
) -> tuple[JSONObject, models.Loan, list[str]]:
    """Update a ``Previous patron`` loan's note, ``patronId`` naming ``Selected patron``'s pk.

    ``patron_offset`` ``None`` omits ``patronId``; otherwise it is added to that pk. Returns the
    payload, the refreshed loan and the ``UPDATE`` statements naming ``library_loan``.
    """
    book = _book()
    previous = models.Patron.objects.create(name="Previous patron")
    selected = models.Patron.objects.create(name="Selected patron")
    loan = models.Loan.objects.create(book=book, patron=previous, note="Original")
    schema, loan_type, patron_type = _loan_schema()
    data: dict[str, object] = {"note": "Renamed"}
    if patron_offset is not None:
        assert selected.pk is not None
        data["patronId"] = global_id_for(patron_type, selected.pk + patron_offset)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($id: ID!, $d: LoanFormPartialInput!){ updateLoan(id:$id, data:$d){ "
            "node{ note } errors{ field messages codes path } } }",
            {"id": global_id_for(loan_type, loan.pk), "d": data},
        )
    loan.refresh_from_db()
    assert read_attr(loan, "book_id") == book.pk
    updates = [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("UPDATE") and '"library_loan"' in query["sql"]
    ]
    return payload, loan, updates


@pytest.mark.django_db
def test_form_fk_name_key_omitted_keeps_the_stored_relation() -> None:
    """An omitted name-keyed FK survives a note-only update."""
    payload, loan, _ = _update_loan(None)
    assert payload == {"data": {"updateLoan": {"node": {"note": "Renamed"}, "errors": []}}}
    assert loan.note == "Renamed"
    assert loan.patron.name == "Previous patron"


@pytest.mark.django_db
def test_form_fk_name_key_supplied_changes_the_relation() -> None:
    """A supplied name-keyed FK replaces the stored relation."""
    payload, loan, _ = _update_loan(0)
    assert payload == {"data": {"updateLoan": {"node": {"note": "Renamed"}, "errors": []}}}
    assert loan.note == "Renamed"
    assert loan.patron.name == "Selected patron"


@pytest.mark.django_db
def test_form_fk_name_key_naming_a_missing_target_writes_nothing() -> None:
    """A supplied name-keyed FK no row holds is the ``patronId`` relation error, no loan update."""
    payload, loan, updates = _update_loan(1000)
    assert payload == {
        "data": {"updateLoan": {"node": None, "errors": [_relation_error("patronId")]}},
    }
    assert loan.note == "Original"
    assert loan.patron.name == "Previous patron"
    assert updates == [], updates


def _shelf_schema(*, read_bound_initial: bool) -> tuple[DjangoSchema, type[DjangoType]]:
    """A name-keyed ``branch`` Shelf update whose ``get_form`` may read the bound initial."""

    class BranchNode(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name")

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)

    class ShelfForm(forms.ModelForm[models.Shelf]):
        branch = forms.ModelChoiceField(queryset=models.Branch.objects.all(), to_field_name="name")

        class Meta:
            model = models.Shelf
            fields = ("code", "branch")

    class UpdateShelf(DjangoModelFormMutation):
        class Meta:
            form_class = ShelfForm
            operation = "update"
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: Model | None = None,
        ) -> forms.ModelForm[models.Shelf]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            if read_bound_initial:
                # Django caches ``BoundField.initial`` on this first read: the stored pk.
                assert read_attr(form["branch"], "initial") == read_attr(instance, "branch_id")
            return form

    @strawberry.type
    class Mutation:
        update_shelf = DjangoMutationField(UpdateShelf)

    del BranchNode
    return _schema(Mutation), ShelfNode


@pytest.mark.django_db
@pytest.mark.parametrize("read", [False, True], ids=["unread", "read-before-validation"])
def test_form_fk_name_key_omitted_after_a_bound_initial_read_keeps_the_relation(
    *,
    read: bool,
) -> None:
    """An omitted name-keyed FK cleans its name even when the built form read its bound initial.

    Under ``to_field_name="name"`` the omitted relation's initial is the related row's name
    (spec-038 Decision 8). Reading ``form["branch"].initial`` on the built form caches the
    stored pk on the bound field Django's cleaning reads; the code-only update still keeps
    the branch. The unread row is the control.
    """
    branch = models.Branch.objects.create(name="Bound initial branch")
    shelf = models.Shelf.objects.create(code="Before", branch=branch)
    schema, shelf_type = _shelf_schema(read_bound_initial=read)
    payload = _post(
        schema,
        "mutation($id: ID!, $d: ShelfFormPartialInput!){ updateShelf(id:$id, data:$d){ "
        "node{ code } errors{ field messages codes path } } }",
        {"id": global_id_for(shelf_type, shelf.pk), "d": {"code": "After"}},
    )
    assert payload == {"data": {"updateShelf": {"node": {"code": "After"}, "errors": []}}}
    shelf.refresh_from_db()
    assert (shelf.code, shelf.branch_id) == ("After", branch.pk)


def _pick_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    class GenreNode(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class PickForm(forms.Form):
        genre = forms.ModelChoiceField(queryset=models.Genre.objects.all())

    class Pick(DjangoFormMutation):
        class Meta:
            form_class = PickForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            genre = dict_of(form.cleaned_data)["genre"]
            assert isinstance(genre, models.Genre)
            models.Branch.objects.create(name=genre.name)

    @strawberry.type
    class Mutation:
        pick = DjangoMutationField(Pick)

    return _schema(Mutation), GenreNode


def _pick_genre(pk_offset: int) -> tuple[JSONObject, list[str]]:
    """Pick the ``Picked genre``'s pk plus ``pk_offset`` through a plain form.

    Its ``perform_mutate`` stores a branch named after the picked genre. Returns the payload
    and the ``INSERT`` statements naming ``library_branch``.
    """
    genre = models.Genre.objects.create(name="Picked genre")
    schema, genre_type = _pick_schema()
    assert genre.pk is not None
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($d: PickFormInput!){ pick(data:$d){ ok errors{ field messages codes path } } }",
            {"d": {"genreId": global_id_for(genre_type, genre.pk + pk_offset)}},
        )
    inserts = [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("INSERT")
        and '"library_branch"' in query["sql"]
    ]
    return payload, inserts


@pytest.mark.django_db
def test_plain_form_saved_relation_reaches_the_consumer_write() -> None:
    """A saved relation reaches the plain form's ``perform_mutate``, which writes once."""
    payload, inserts = _pick_genre(0)
    assert payload == {"data": {"pick": {"ok": True, "errors": []}}}
    assert list(models.Branch.objects.values_list("name", flat=True)) == ["Picked genre"]
    assert len(inserts) == 1, inserts


@pytest.mark.django_db
def test_plain_form_relation_decode_refusal_skips_the_write_and_returns_not_ok() -> None:
    """A missing relation returns its field error and ``ok: false`` before any write."""
    payload, inserts = _pick_genre(1000)
    assert payload == {
        "data": {"pick": {"ok": False, "errors": [_relation_error("genreId")]}},
    }
    assert list(models.Branch.objects.values_list("name", flat=True)) == []
    assert inserts == [], inserts


def _printing_schema(*, hides_empty: bool) -> DjangoSchema:
    class EditionNode(DjangoType):
        class Meta:
            model = models.Edition
            fields = ("isbn_13",)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Edition],
            info: strawberry.Info,
        ) -> QuerySet[models.Edition]:
            del cls, info
            if hides_empty:
                return queryset.exclude(isbn_13="").exclude(isbn_13__startswith="hidden")
            return queryset

    class PrintingNode(DjangoType):
        class Meta:
            model = models.Printing
            fields = ("id", "run_size")
            interfaces = (relay.Node,)

    class PrintingForm(forms.ModelForm[models.Printing]):
        class Meta:
            model = models.Printing
            fields = ("edition", "run_size", "bound_with")

    class CreatePrinting(DjangoModelFormMutation):
        class Meta:
            form_class = PrintingForm
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_printing = DjangoMutationField(CreatePrinting)

    assert registry.get(models.Edition) is EditionNode
    assert registry.get(models.Printing) is PrintingNode
    return _schema(Mutation)


_SHOWN_ISBN = "9780000000268"


def _create_printing_bound_with(
    *isbns: str,
    hides_empty: bool,
) -> tuple[JSONObject, CaptureQueriesContext]:
    """Create a printing of the shown edition, ``boundWith`` the editions keyed ``isbns``.

    Stores an edition keyed ``""`` and one keyed ``_SHOWN_ISBN``; with ``hides_empty`` the
    edition type's hook hides the empty key. Returns the payload and the captured queries.
    """
    publisher = models.Publisher.objects.create(name="Form publisher", house_code="FORM")
    _ = models.Edition.objects.create(isbn_13="", isbn_10="0000000000", publisher=publisher)
    _ = models.Edition.objects.create(isbn_13=_SHOWN_ISBN, publisher=publisher)
    schema = _printing_schema(hides_empty=hides_empty)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($d: PrintingFormInput!){ createPrinting(data:$d){ "
            "node{ runSize } errors{ field messages codes path } } }",
            {"d": {"editionId": _SHOWN_ISBN, "runSize": 1, "boundWith": list(isbns)}},
        )
    return payload, captured


@pytest.mark.django_db
@pytest.mark.parametrize("isbn", ["", _SHOWN_ISBN], ids=["visible-empty", "visible-text"])
def test_form_raw_text_m2m_members_are_decoded_even_when_the_key_is_empty(isbn: str) -> None:
    """An empty ISBN element is decoded like text: a visible one attaches, never clears."""
    payload, _ = _create_printing_bound_with(isbn, hides_empty=False)
    assert payload == {"data": {"createPrinting": {"node": {"runSize": 1}, "errors": []}}}
    assert list(models.Printing.objects.values_list("run_size", "edition_id")) == [
        (1, _SHOWN_ISBN),
    ]
    assert list(
        models.Printing.bound_with.through.objects.values_list("edition_id", flat=True),
    ) == [isbn]


_UNENCODABLE_ISBN = "978\ud800"

_UNENCODABLE_MEMBER_ERROR: JSONObject = {
    "field": "boundWith.1",
    "messages": ["Text contains invalid Unicode (unpaired surrogate code points)."],
    "codes": ["invalid"],
    "path": ["boundWith", "1"],
}


@pytest.mark.django_db
@pytest.mark.parametrize("unseen", ["", "9789999999999"], ids=["hidden", "missing"])
@pytest.mark.parametrize("unseen_first", [True, False], ids=["unseen-first", "unencodable-first"])
def test_form_m2m_refusal_is_the_first_failing_member_in_list_order(
    unseen: str,
    *,
    unseen_first: bool,
) -> None:
    """An unseen member before an unencodable one is the relation error; after it, the text error.

    A hidden member and a missing one answer alike on either side.
    """
    failing = (unseen, _UNENCODABLE_ISBN) if unseen_first else (_UNENCODABLE_ISBN, unseen)
    payload, _ = _create_printing_bound_with(_SHOWN_ISBN, *failing, hides_empty=True)
    error = _relation_error("boundWith") if unseen_first else _UNENCODABLE_MEMBER_ERROR
    assert payload == {"data": {"createPrinting": {"node": None, "errors": [error]}}}
    assert not models.Printing.objects.exists()


@pytest.mark.django_db
def test_form_raw_text_m2m_member_with_a_hidden_empty_key_is_refused() -> None:
    """An empty ISBN element the target hook hides is the ``boundWith`` error, nothing written.

    The decode reads the edition table twice (plus the post-lock re-read where rows lock)
    and inserts no printing.
    """
    payload, captured = _create_printing_bound_with("", hides_empty=True)
    assert payload == {
        "data": {"createPrinting": {"node": None, "errors": [_relation_error("boundWith")]}},
    }
    assert list(models.Printing.objects.values_list("run_size", "edition_id")) == []
    assert (
        list(
            models.Printing.bound_with.through.objects.values_list("edition_id", flat=True),
        )
        == []
    )
    reads = [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("SELECT")
        and 'FROM "library_edition"' in query["sql"]
    ]
    assert len(reads) == 2 + post_lock_rereads(1), reads
    assert not [
        query["sql"]
        for query in captured.captured_queries
        if query["sql"].lstrip().upper().startswith("INSERT")
        and '"library_printing"' in query["sql"]
    ]


def _nullable_relation_cleaning(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    operation: str,
    *,
    authority: str = "field",
    mode: str = "null",
) -> None:
    """Exercise a real native form, then the same declared behavior over HTTP once."""
    # A remapping field cleans every value, the stored row's key included, to ``first``.
    remap = mode in {"disabled-remap", "omitted-remap"}
    if shape == "pk":
        first = models.Publisher.objects.create(name="Relation A", house_code="relation-a")
        other = models.Publisher.objects.create(name="Relation B", house_code="relation-b")
        row_model = models.Edition
        target = models.Publisher
        field_name = "publisher_2"
        wire_name = "publisher2Id"
        to_field_name = None
        form_fields = ("isbn_13", "publisher", "publisher_2")
        target_fields = ("id", "name", "house_code")
        result_fields = ("isbn_13",)
        ordinary_data: dict[str, object] = {
            "isbn_13": "relation-created",
            "publisher": first.pk,
            "publisher_2": None,
        }
        sent: dict[str, object] = {
            "isbn13": "relation-created",
            "publisherId": first.pk,
            wire_name: None,
        }
        row = (
            models.Edition.objects.create(
                isbn_13="relation-existing",
                publisher=first,
                publisher_2=None if mode in {"disabled-null", "omitted-null"} else other,
            )
            if operation == "update"
            else None
        )
        if row is not None:
            ordinary_data["isbn_13"] = row.pk
    else:
        first = models.Branch.objects.create(name="Relation A", isil="RELATION-A")
        other = models.Branch.objects.create(name="Relation B", isil="RELATION-B")
        row_model = models.InterlibraryLoan
        target = models.Branch
        field_name = "lender"
        wire_name = "lenderId"
        to_field_name = "isil"
        form_fields = ("title", "lender")
        target_fields = ("id", "name", "isil")
        result_fields = ("id", "title")
        ordinary_data = {form_fields[0]: "Relation created", field_name: None}
        sent = {form_fields[0]: "Relation created", wire_name: None}
        row = (
            models.InterlibraryLoan.objects.create(
                title="Relation existing",
                lender=None if mode in {"disabled-null", "omitted-null"} else other,
            )
            if operation == "update"
            else None
        )
    fk = row_model._meta.get_field(field_name)
    assert isinstance(fk, ForeignKey)
    first_key = get_item(call_method(fk, "get_foreign_related_value", first), 0)
    other_key = get_item(call_method(fk, "get_foreign_related_value", other), 0)
    calls: list[object] = []
    returned_keys: list[object] = []
    returned_models: list[Model] = []
    seen: list[forms.ModelForm[Model]] = []

    class DefaultRelatedField(forms.ModelChoiceField[Model]):
        @override
        def clean(self, value: object) -> Model:
            calls.append(value)
            parsed = object_result(super().clean, value)
            answer = (
                type(first).objects.get(pk=first.pk)
                if parsed is None or remap
                else require_instance(parsed, Model)
            )
            returned_keys.append(get_item(call_method(fk, "get_foreign_related_value", answer), 0))
            returned_models.append(answer)
            return answer

    def related_field() -> forms.ModelChoiceField[Model]:
        selected = (
            forms.ModelChoiceField[Model](
                queryset=target.objects.all(),
                to_field_name=to_field_name,
                required=False,
            )
            if mode == "ordinary"
            else DefaultRelatedField(
                queryset=target.objects.all(),
                to_field_name=to_field_name,
                required=False,
            )
        )
        selected.disabled = mode in {"disabled-null", "disabled-remap"}
        return selected

    selected_model = row_model
    selected_fields = form_fields

    class RelationForm(forms.ModelForm[Model]):
        @override
        def clean(self) -> dict[str, object]:
            cleaned: dict[str, object] = {}
            for name, value in dict_of(object_result(super().clean)).items():
                assert isinstance(name, str)
                cleaned[name] = value
            seen.append(self)
            if authority == "form-distinct":
                cleaned[field_name] = other
            elif authority == "form-same":
                cleaned[field_name] = target.objects.get(pk=first.pk)
            elif authority == "form-mutated-key":
                related = require_instance(cleaned[field_name], models.Branch)
                related.isil = require_instance(other, models.Branch).isil
            return cleaned

    if shape == "pk":

        class PublisherRelationForm(RelationForm):
            publisher_2 = related_field()

            class Meta:
                model = models.Edition
                fields = selected_fields

        selected_form = PublisherRelationForm
    else:

        class LenderRelationForm(RelationForm):
            lender = related_field()

            class Meta:
                model = models.InterlibraryLoan
                fields = selected_fields

        selected_form = LenderRelationForm

    if authority == "model-distinct":
        original_clean = row_model.clean

        def model_clean(instance: Model) -> None:
            _ = object_result(original_clean, instance)
            setattr(instance, field_name, other)

        monkeypatch.setattr(row_model, "clean", model_clean)

    if operation == "update":
        sent = {wire_name: first.pk if mode == "provided" else None}
    if mode in {"omitted-null", "omitted-remap"}:
        # The input omits the relation; an update sends another field in its place.
        del sent[wire_name]
        if operation == "update":
            sent = {"publisherId": first.pk} if shape == "pk" else {"title": "Relation existing"}
    if mode == "provided":
        ordinary_data[field_name] = first_key

    native = selected_form(
        data=ordinary_data,
        instance=row_model.objects.get(pk=row.pk) if row is not None else None,
    )
    assert native.is_valid(), native.errors
    native_saved = native.save(commit=False)
    distinct = authority in {"form-distinct", "model-distinct", "form-mutated-key"}
    assert object_result(fk.value_from_object, native_saved) == (
        other_key if distinct else None if mode == "ordinary" else first_key
    )
    if mode != "ordinary":
        assert len(calls) == 1
        assert returned_keys == [first_key]
    calls.clear()
    returned_keys.clear()
    returned_models.clear()
    seen.clear()

    class RelationTarget(DjangoType):
        class Meta:
            model = target
            fields = target_fields
            primary = True

    class RelationRow(DjangoType):
        class Meta:
            model = selected_model
            fields = result_fields
            primary = True

    _ = RelationTarget, RelationRow

    class CreateRelation(DjangoModelFormMutation):
        class Meta:
            form_class = selected_form
            operation = "create"
            permission_classes = []

    class UpdateRelation(DjangoModelFormMutation):
        class Meta:
            form_class = selected_form
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_relation = DjangoMutationField(CreateRelation)
        update_relation = DjangoMutationField(UpdateRelation)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})
    input_name = selected_form.__name__ + ("PartialInput" if operation == "update" else "Input")
    inspected = _post(
        schema,
        '{ __type(name: "' + input_name + '") { inputFields { name type { kind name } } } }',
        {},
    )
    exposed = next(
        field
        for field in json_list(inspected, "data", "__type", "inputFields")
        if json_at(field, "name") == wire_name
    )
    assert json_at(exposed, "type", "kind") == "SCALAR"
    assert json_at(exposed, "type", "name") == "Int"
    mutation_name = "updateRelation" if operation == "update" else "createRelation"
    identifier = "$id: ID!, " if operation == "update" else ""
    located = "id: $id, " if operation == "update" else ""
    document = (
        "mutation("
        + identifier
        + "$data: "
        + input_name
        + "!) { "
        + mutation_name
        + "("
        + located
        + "data: $data) { result { __typename } errors { field codes messages } } }"
    )
    variables: dict[str, object] = {"data": sent}
    if row is not None:
        variables["id"] = str(row.pk)
    before = row_model.objects.count()
    payload = _post(schema, document, variables)
    assert len(seen) == 1
    actual = seen[0]
    if mode != "provided":
        assert actual.data.get(field_name) is None
    if mode != "ordinary":
        assert len(calls) == 1
        if mode != "provided":
            # Django cleans a disabled or omitted field's initial: the stored key.
            assert calls == [other_key if remap else None]
        assert returned_keys == [first_key]
    if authority == "form-same":
        assert actual.cleaned_data[field_name] is not returned_models[0]
        assert (
            read_attr(require_instance(get_item(actual.cleaned_data, field_name), Model), "pk")
            == first.pk
        )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", mutation_name, "errors") == []
    assert json_at(payload, "data", mutation_name, "result") is not None
    if row is None:
        saved = row_model.objects.get()
        assert row_model.objects.count() == before + 1
    else:
        row.refresh_from_db()
        saved = row
        assert row_model.objects.count() == before
    assert object_result(fk.value_from_object, saved) == (
        other_key if distinct or remap else first_key if mode == "provided" else None
    )
    assert (
        get_item(
            call_method(fk, "get_foreign_related_value", target.objects.get(pk=first.pk)),
            0,
        )
        == first_key
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["pk", "to-field"])
@pytest.mark.parametrize(
    ("operation", "mode"),
    [
        pytest.param("create", "null", id="create"),
        pytest.param("update", "null", id="update"),
        pytest.param("create", "omitted-null", id="create-omitted"),
    ],
)
def test_a_nullable_fk_field_default_cannot_replace_explicit_null(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    operation: str,
    mode: str,
) -> None:
    """Both FK storage keys store NULL for a null, or a create's omission, one field cleans."""
    _nullable_relation_cleaning(monkeypatch, shape, operation, mode=mode)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shape", "authority"),
    [
        pytest.param("to-field", "form-distinct", id="form-distinct"),
        pytest.param("to-field", "model-distinct", id="model-distinct"),
        pytest.param("pk", "form-same", id="same-pk"),
        pytest.param("to-field", "form-same", id="same-to-field"),
        pytest.param("to-field", "form-mutated-key", id="mutated-to-field"),
    ],
)
def test_nullable_fk_cleaning_keeps_distinct_storage_authority(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    authority: str,
) -> None:
    """Subsequent cleaning owns a distinct stored key, including an in-place to_field change."""
    _nullable_relation_cleaning(monkeypatch, shape, "update", authority=authority)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shape", "mode"),
    [
        pytest.param("pk", "disabled-null", id="disabled-pk"),
        pytest.param("to-field", "disabled-null", id="disabled-to-field"),
        pytest.param("pk", "omitted-null", id="omitted-pk"),
        pytest.param("to-field", "omitted-null", id="omitted-to-field"),
        pytest.param("pk", "provided", id="provided-pk"),
        pytest.param("to-field", "provided", id="provided-to-field"),
        pytest.param("to-field", "ordinary", id="ordinary"),
    ],
)
def test_nullable_fk_cleaning_keeps_a_stored_null_and_a_supplied_key(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    mode: str,
) -> None:
    """A disabled or omitted field keeps a stored NULL; a sent key and a stock field are written."""
    _nullable_relation_cleaning(monkeypatch, shape, "update", mode=mode)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shape", "mode"),
    [
        pytest.param("pk", "disabled-remap", id="disabled-pk"),
        pytest.param("to-field", "omitted-remap", id="omitted-to-field"),
    ],
)
def test_a_remapping_fk_field_keeps_the_stored_row_it_would_rewrite(
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    mode: str,
) -> None:
    """A disabled or omitted field whose own cleaning rewrites a stored row keeps that row."""
    _nullable_relation_cleaning(monkeypatch, shape, "update", mode=mode)


@pytest.mark.django_db
def test_an_omitted_fk_field_cleaning_a_stored_null_to_an_unsaved_row_keeps_the_null() -> None:
    """An unsaved row is the field's own cleaning only as the object it returned, never a copy."""
    publisher = models.Publisher.objects.create(name="Relation A", house_code="relation-a")
    edition = models.Edition.objects.create(isbn_13="unsaved-relation", publisher=publisher)

    class UnsavedRelatedField(forms.ModelChoiceField[models.Publisher]):
        @override
        def clean(self, value: object) -> models.Publisher:
            parsed = object_result(super().clean, value)
            if parsed is None:
                return models.Publisher(name="Unsaved", house_code="unsaved")
            return require_instance(parsed, models.Publisher)

    class UnsavedRelationForm(forms.ModelForm[models.Edition]):
        publisher_2 = UnsavedRelatedField(
            queryset=models.Publisher.objects.all(),
            required=False,
        )

        class Meta:
            model = models.Edition
            fields = ("isbn_13", "publisher", "publisher_2")

    class UnsavedRelationTarget(DjangoType):
        class Meta:
            model = models.Publisher
            fields = ("id", "name")
            primary = True

    class UnsavedRelationRow(DjangoType):
        class Meta:
            model = models.Edition
            fields = ("isbn_13",)
            primary = True

    _ = UnsavedRelationTarget, UnsavedRelationRow

    class UpdateUnsavedRelation(DjangoModelFormMutation):
        class Meta:
            form_class = UnsavedRelationForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_unsaved_relation = DjangoMutationField(UpdateUnsavedRelation)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})
    payload = _post(
        schema,
        "mutation($id: ID!, $data: UnsavedRelationFormPartialInput!) { "
        "updateUnsavedRelation(id: $id, data: $data) { result { __typename } errors { field } } }",
        {"id": edition.pk, "data": {"publisherId": publisher.pk}},
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateUnsavedRelation", "errors") == []
    edition.refresh_from_db()
    assert read_attr(edition, "publisher_2_id") is None
    assert not models.Publisher.objects.filter(house_code="unsaved").exists()


@pytest.mark.django_db
def test_an_omitted_stock_fk_field_keeps_a_stored_null() -> None:
    """A stock field cleans an omitted foreign key's stored NULL to None, and NULL is kept."""
    publisher = models.Publisher.objects.create(name="Relation A", house_code="relation-a")
    edition = models.Edition.objects.create(isbn_13="stock-relation", publisher=publisher)

    class StockRelationForm(forms.ModelForm[models.Edition]):
        class Meta:
            model = models.Edition
            fields = ("isbn_13", "publisher", "publisher_2")

    class StockRelationTarget(DjangoType):
        class Meta:
            model = models.Publisher
            fields = ("id", "name")
            primary = True

    class StockRelationRow(DjangoType):
        class Meta:
            model = models.Edition
            fields = ("isbn_13",)
            primary = True

    _ = StockRelationTarget, StockRelationRow

    class UpdateStockRelation(DjangoModelFormMutation):
        class Meta:
            form_class = StockRelationForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_stock_relation = DjangoMutationField(UpdateStockRelation)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "mutation($id: ID!, $data: StockRelationFormPartialInput!) { "
            "updateStockRelation(id: $id, data: $data) { result { __typename } errors { field } } }",
            {"id": edition.pk, "data": {"publisherId": publisher.pk}},
        )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateStockRelation", "errors") == []
    sql = captured_sql(captured)
    assert statement_counts(sql) == {
        "SAVEPOINT": 3,
        "RELEASE": 3,
        "library_edition": 3 + post_lock_rereads(1),
        "library_publisher": 3 + post_lock_rereads(1),
    }, sql
    edition.refresh_from_db()
    assert read_attr(edition, "publisher_2_id") is None


def _update_row(
    row_form: type[forms.BaseForm],
    row: Model,
    data: Mapping[str, object],
    **hooks: object,
) -> JSONObject:
    """Update ``row`` with ``data`` through ``row_form``, on a mutation declaring ``hooks``.

    The row's type publishes the first column ``row_form`` names, and the request selects it.
    """
    published = str(get_item(read_attr(read_attr(row_form, "_meta"), "fields"), 0))
    type_meta = type("Meta", (), {"model": type(row), "fields": (published,), "primary": True})
    _ = type("RowType", (DjangoType,), {"Meta": type_meta})
    meta = type(
        "Meta",
        (),
        {"form_class": row_form, "operation": "update", "permission_classes": []},
    )
    mutation = type("UpdateRow", (DjangoModelFormMutation,), {"Meta": meta, **hooks})

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    return _post(
        _schema(Mutation),
        f"mutation($id: ID!, $data: {row_form.__name__}PartialInput!) {{ "
        f"write(id: $id, data: $data) {{ result {{ {to_camel_case(published)} }} "
        "errors { field messages codes path } } }",
        {"id": str(pk_of(row)), "data": data},
    )


def _invalid_choice(field: str) -> JSONObject:
    """The write payload refusing ``field`` with the form field's own ``invalid_choice`` error."""
    error = {
        "field": field,
        "messages": ["Select a valid choice. That choice is not one of the available choices."],
        "codes": ["invalid_choice"],
        "path": [field],
    }
    return {"data": {"write": {"result": None, "errors": [error]}}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "field"),
    [
        pytest.param(
            "extra_choice",
            forms.ModelChoiceField(
                queryset=product_models.Category.objects.all(),
                to_field_name="name",
                required=False,
            ),
            id="extra-field",
        ),
        pytest.param(
            "entries",
            forms.ModelChoiceField(queryset=product_models.Entry.objects.all(), required=False),
            id="named-after-a-reverse-relation",
        ),
    ],
)
def test_an_update_omitting_a_choice_field_over_no_column_writes_the_sent_column(
    name: str,
    field: forms.Field,
) -> None:
    """An omitted choice field no column backs cleans its empty initial, and the row is written.

    An extra field and one named after a reverse relation alike: the item keeps its category
    and its entries.
    """
    seed_data(1)
    item = product_models.Item.objects.order_by("pk")[0]
    entries = list(product_models.Entry.objects.order_by("pk").values())
    category_id = item.category_id
    meta = type(
        "Meta",
        (),
        {"model": product_models.Item, "fields": ("name", "category", name)},
    )
    item_form = type("ItemForm", (forms.ModelForm,), {name: field, "Meta": meta})

    payload = _update_row(item_form, item, {"name": "Renamed"})

    assert payload == {"data": {"write": {"result": {"name": "Renamed"}, "errors": []}}}
    item.refresh_from_db()
    assert (item.name, item.category_id) == ("Renamed", category_id)
    assert entries
    assert list(product_models.Entry.objects.order_by("pk").values()) == entries


@pytest.mark.django_db
@pytest.mark.parametrize("key", [None, "pk"], ids=["default", "named-pk"])
def test_an_omitted_fk_a_pk_keyed_field_resolves_is_kept_in_two_reads(key: str | None) -> None:
    """An omitted foreign key whose field resolves its choice by the pk cleans the stored pk.

    ``Book.shelf`` stores the shelf pk, so the stored value is the field's own key (no
    ``to_field_name``, or ``"pk"``): the shelf is kept, in two shelf reads either way. A field
    keyed by another column than the stored one cleans the related row's key
    (``test_an_omitted_fk_stored_by_another_column_than_its_field_reads_is_kept``).
    """
    book = _book()
    shelf_id = book.shelf_id

    class BookForm(forms.ModelForm[models.Book]):
        shelf = forms.ModelChoiceField(queryset=models.Shelf.objects.all(), to_field_name=key)

        class Meta:
            model = models.Book
            fields = ("title", "shelf")

    with CaptureQueriesContext(connection) as captured:
        payload = _update_row(BookForm, book, {"title": "Renamed"})

    assert payload == {"data": {"write": {"result": {"title": "Renamed"}, "errors": []}}}
    assert table_reads(captured_sql(captured), "library_shelf") == {"library_shelf": 2}
    assert list(models.Book.objects.values_list("title", "shelf_id")) == [("Renamed", shelf_id)]


class _GenreByIdProfileForm(forms.ModelForm[models.PatronProfile]):
    """``PatronProfile.favorite_genre``, stored by genre name, resolved by genre id."""

    favorite_genre = forms.ModelChoiceField(queryset=models.Genre.objects.all(), required=False)

    class Meta:
        model = models.PatronProfile
        fields = ("address_2", "favorite_genre")


#: The pks of the genres ``_genre_profile`` stores; the favorite's name reads as the other's pk.
_OTHER_GENRE_PK = 801
_FAVORITE_GENRE_PK = 802


def _genre_profile(favorite_genre_id: str | None) -> models.PatronProfile:
    """A profile at ``Suite 1`` whose favorite genre is stored as ``favorite_genre_id``."""
    _ = models.Genre.objects.create(pk=_OTHER_GENRE_PK, name="Other genre")
    _ = models.Genre.objects.create(pk=_FAVORITE_GENRE_PK, name=str(_OTHER_GENRE_PK))
    patron = models.Patron.objects.create(name="Profile patron")
    return models.PatronProfile.objects.create(
        patron=patron,
        address_2="Suite 1",
        favorite_genre_id=favorite_genre_id,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored", "reads"),
    [pytest.param(None, 0, id="null"), pytest.param("801", 3, id="genre")],
)
def test_an_omitted_fk_stored_by_another_column_than_its_field_reads_is_kept(
    stored: str | None,
    reads: int,
) -> None:
    """An omitted foreign key whose stored key names a row, or is ``NULL``, is kept.

    ``favorite_genre`` stores the genre name and the field resolves a genre by id, so the
    omitted field cleans the related row's id, never the stored name read as one (here another
    genre's id). The update reads no genre over ``NULL`` and three over a stored genre.
    """
    profile = _genre_profile(stored)

    with CaptureQueriesContext(connection) as captured:
        payload = _update_row(_GenreByIdProfileForm, profile, {"address2": "Suite 9"})

    assert payload == {"data": {"write": {"result": {"address2": "Suite 9"}, "errors": []}}}
    assert list(models.PatronProfile.objects.values_list("address_2", "favorite_genre_id")) == [
        ("Suite 9", stored),
    ]
    assert table_reads(captured_sql(captured), "library_genre") == {"library_genre": reads}


@contextmanager
def _genre_missing(genre: models.Genre) -> Generator[None]:
    """Remove ``genre`` alone for the block, leaving the keys that name it, then put it back."""
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM library_genre WHERE id = %s", [genre.pk])
    try:
        yield
    finally:
        genre.save(force_insert=True)


@pytest.mark.django_db
def test_an_omitted_fk_naming_no_row_is_refused_and_the_stored_key_is_kept() -> None:
    """An omitted foreign key whose stored key names no row is refused, never cleaned by that key.

    ``favorite_genre`` stores the genre name and the field resolves a genre by id. A stored
    name no genre carries has no id: neither that name, read as an id (here another genre's),
    nor the empty value, which would clear the relation, is cleaned. The answer is the field's
    own ``invalid_choice`` error with nothing written, in one genre read.
    """
    profile = _genre_profile("801")
    favorite = models.Genre.objects.get(pk=_FAVORITE_GENRE_PK)
    before = list(models.PatronProfile.objects.values())

    with _genre_missing(favorite), CaptureQueriesContext(connection) as captured:
        payload = _update_row(_GenreByIdProfileForm, profile, {"address2": "Suite 9"})
        sql = captured_sql(captured)

    assert payload == _invalid_choice("favoriteGenreId")
    assert list(models.PatronProfile.objects.values()) == before
    assert table_reads(sql, "library_genre") == {"library_genre": 1}


def _name_keyed_loan(patron_name: str) -> tuple[type[forms.ModelForm[models.Loan]], models.Loan]:
    """A ``Loan`` form resolving ``patron`` by name, and a loan of the patron ``patron_name``."""

    class LoanForm(forms.ModelForm[models.Loan]):
        patron = forms.ModelChoiceField(queryset=models.Patron.objects.all(), to_field_name="name")

        class Meta:
            model = models.Loan
            fields = ("note", "patron")

    patron = models.Patron.objects.create(name=patron_name)
    return LoanForm, models.Loan.objects.create(book=_book(), patron=patron, note="Original")


@pytest.mark.django_db
def test_an_omitted_fk_whose_form_key_is_empty_is_refused_and_kept() -> None:
    """An omitted relation whose related row's form key is ``""`` is refused, never cleared.

    ``Loan.patron`` stores the patron pk and the field resolves its choice by name, so the
    omitted field cleans the related patron's name, ``""``, which a choice field reads as no
    choice.
    """
    loan_form, loan = _name_keyed_loan("")
    before = list(models.Loan.objects.values())

    payload = _update_row(loan_form, loan, {"note": "Renamed"})

    assert payload == _invalid_choice("patronId")
    assert list(models.Loan.objects.values()) == before


@pytest.mark.django_db
def test_an_omitted_name_keyed_fk_takes_the_initial_a_get_form_kwargs_hook_gives() -> None:
    """A ``get_form_kwargs`` initial for an omitted foreign key is cleaned, never replaced.

    The initial names another patron in the field's own key column, so the loan moves to that
    patron; the related row's key replaces only the initial Django read off the row.
    """

    def get_form_kwargs(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: Model | None = None,
    ) -> dict[str, object]:
        kwargs = DjangoModelFormMutation.get_form_kwargs(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        return {**kwargs, "initial": {"patron": "Chosen patron"}}

    loan_form, loan = _name_keyed_loan("Previous patron")
    _ = models.Patron.objects.create(name="Chosen patron")

    payload = _update_row(loan_form, loan, {"note": "Renamed"}, get_form_kwargs=get_form_kwargs)

    assert payload == {"data": {"write": {"result": {"note": "Renamed"}, "errors": []}}}
    assert list(models.Loan.objects.values_list("note", "patron__name")) == [
        ("Renamed", "Chosen patron"),
    ]


#: What a ``clean_<field>`` was handed: the value bound for the field (``None`` when nothing
#: was) and the value it cleaned to.
_Handed: TypeAlias = "list[tuple[object, object]]"


def _shelf_id_form(handed: _Handed) -> type[forms.BaseForm]:
    """A ``Book`` form reading ``shelf`` as an integer and resolving the shelf itself."""

    class ShelfIdForm(forms.ModelForm[models.Book]):
        shelf = forms.IntegerField()

        class Meta:
            model = models.Book
            fields = ("title", "shelf")

        def clean_shelf(self) -> models.Shelf:
            handed.append((self.data.get("shelf"), dict_of(self.cleaned_data)["shelf"]))
            return models.Shelf.objects.get(pk=self.cleaned_data["shelf"])

    return ShelfIdForm


def _genre_name_form(handed: _Handed) -> type[forms.BaseForm]:
    """A ``PatronProfile`` form reading ``favorite_genre`` as text and resolving it by name."""

    class GenreNameForm(forms.ModelForm[models.PatronProfile]):
        favorite_genre = forms.CharField()

        class Meta:
            model = models.PatronProfile
            fields = ("address_2", "favorite_genre")

        def clean_favorite_genre(self) -> models.Genre:
            name = dict_of(self.cleaned_data)["favorite_genre"]
            handed.append((self.data.get("favorite_genre"), name))
            return models.Genre.objects.get(name=self.cleaned_data["favorite_genre"])

    return GenreNameForm


def _genre_choices_form(handed: _Handed) -> type[forms.BaseForm]:
    """A ``Book`` form reading ``genres`` as plain choices and resolving the rows itself."""

    class GenreChoicesForm(forms.ModelForm[models.Book]):
        genres = forms.MultipleChoiceField(
            choices=lambda: [(genre.pk, genre.name) for genre in models.Genre.objects.all()],
        )

        class Meta:
            model = models.Book
            fields = ("title", "genres")

        def clean_genres(self) -> QuerySet[models.Genre]:
            handed.append((self.data.get("genres"), dict_of(self.cleaned_data)["genres"]))
            return models.Genre.objects.filter(pk__in=self.cleaned_data["genres"])

    return GenreChoicesForm


def _publish_raw_keys(*targets: type[Model]) -> None:
    """Register an id-only primary type for each of ``targets``, taking raw pks as ids."""
    for target in targets:
        meta = type("Meta", (), {"model": target, "fields": ("id",), "primary": True})
        _ = type(f"{target.__name__}Keyed", (DjangoType,), {"Meta": meta})


#: Beyond any pk the shelf ``_book`` stores takes: a PostgreSQL sequence never rewinds.
_SENT_SHELF_PK = 1_900_701


def _unfavored_profile() -> models.PatronProfile:
    """A profile whose favorite genre is ``NULL``."""
    return _genre_profile(None)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "build_form",
        "make_row",
        "sent",
        "handed",
        "stored",
    ),
    [
        pytest.param(
            _shelf_id_form,
            _book,
            ("title", "shelfId", _SENT_SHELF_PK),
            (_SENT_SHELF_PK, _SENT_SHELF_PK),
            ("shelf_id", [_SENT_SHELF_PK]),
            id="integer-over-fk",
        ),
        pytest.param(
            _genre_name_form,
            _unfavored_profile,
            ("address2", "favoriteGenreId", 801),
            ("Other genre", "Other genre"),
            ("favorite_genre_id", ["Other genre"]),
            id="text-over-to-field-fk",
        ),
        pytest.param(
            _genre_choices_form,
            _book,
            ("title", "genres", [811, 812]),
            ([811, 812], ["811", "812"]),
            ("genres", [811, 812]),
            id="multiple-choice-over-m2m",
        ),
    ],
)
def test_a_scalar_field_over_a_relation_is_handed_the_sent_rows_stored_key(
    build_form: Callable[[_Handed], type[forms.BaseForm]],
    make_row: Callable[[], Model],
    sent: tuple[str, str, object],
    handed: tuple[object, object],
    stored: tuple[str, list[object]],
) -> None:
    """A sent relation id reaches a field that is no model-choice field as its row's key.

    The field resolves the key itself, so it is handed what an HTML form posts for the row:
    the key the relation stores (the pk for ``Book.shelf`` and ``Book.genres``, the genre name
    for ``PatronProfile.favorite_genre``), never the row object. The row stores that key.
    """
    _publish_raw_keys(models.Shelf, models.Genre)
    branch = models.Branch.objects.create(name="Sent shelf branch")
    _ = models.Shelf.objects.create(pk=_SENT_SHELF_PK, code="Sent shelf", branch=branch)
    _ = models.Genre.objects.create(pk=811, name="First genre")
    _ = models.Genre.objects.create(pk=812, name="Second genre")
    seen: _Handed = []
    row = make_row()
    text, relation, value = sent

    payload = _update_row(build_form(seen), row, {text: "Sent", relation: value})

    assert payload == {"data": {"write": {"result": {text: "Sent"}, "errors": []}}}
    assert seen == [handed]
    column, keys = stored
    rows = type(row)._base_manager.order_by(column).values_list(column, flat=True)
    assert list(rows) == keys


@pytest.mark.django_db
def test_an_omitted_multiple_choice_field_over_an_m2m_keeps_the_stored_rows() -> None:
    """An update omitting a ``MultipleChoiceField`` over ``Book.genres`` keeps the stored genres.

    Django reads the relation's initial as its related rows; the field reads keys, so it cleans
    each stored row's key, as it does a sent value.
    """
    _publish_raw_keys(models.Genre)
    book = _book()
    book.genres.add(models.Genre.objects.create(pk=811, name="Stored genre"))
    _ = models.Genre.objects.create(pk=812, name="Other genre")
    seen: _Handed = []

    payload = _update_row(_genre_choices_form(seen), book, {"title": "Renamed"})

    assert payload == {"data": {"write": {"result": {"title": "Renamed"}, "errors": []}}}
    assert seen == [(None, ["811"])]
    assert list(models.Book.objects.values_list("title", "genres")) == [("Renamed", 811)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("build_field", "handed"),
    [
        pytest.param(forms.IntegerField, "patron_id", id="integer"),
        pytest.param(
            lambda: forms.ModelChoiceField(
                queryset=models.Patron.objects.all(),
                to_field_name="name",
            ),
            "patron",
            id="name-keyed-choice",
        ),
    ],
)
def test_an_omitted_field_named_by_a_foreign_keys_column_cleans_the_stored_key(
    build_field: Callable[[], forms.Field],
    handed: str,
) -> None:
    """An update may omit a required ``patron_id`` field: it cleans the row's stored patron.

    The input types the field by ``Loan.patron`` and makes it optional, so the omitted field
    takes that column's stored value as one named ``patron`` does.
    """

    class PatronColumnForm(forms.ModelForm[models.Loan]):
        patron_id = build_field()

        class Meta:
            model = models.Loan
            fields = ("note",)

        def clean_patron_id(self) -> object:
            value = dict_of(self.cleaned_data)["patron_id"]
            seen.append(value)
            return value

    seen: list[object] = []
    _publish_raw_keys(models.Patron)
    _, loan = _name_keyed_loan("Stored patron")

    payload = _update_row(PatronColumnForm, loan, {"note": "Renamed"})

    assert payload == {"data": {"write": {"result": {"note": "Renamed"}, "errors": []}}}
    assert seen == [read_attr(loan, handed)]
    assert list(models.Loan.objects.values_list("note", "patron__name")) == [
        ("Renamed", "Stored patron"),
    ]

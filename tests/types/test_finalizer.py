"""Finalizer malformed-state boundaries and the sidecar family bind order.

Live schema composition is ``examples/fakeshop/test_query/test_schema_composition_api.py``.
This file keeps finalize-time diagnostics that never become a GraphQL response.
"""

from __future__ import annotations

from collections.abc import Callable
from types import new_class

import pytest
import strawberry
from apps.library.models import Book, Edition, Genre, Shelf
from apps.scalars.models import MediaSpecimen
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.exceptions import MissingReturnAnnotationError
from strawberry.extensions import FieldExtension
from strawberry.permission import BasePermission
from strawberry.types.base import get_object_definition, has_object_definition
from strawberry.types.field import StrawberryField
from typing_extensions import override

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, filter_input_type
from django_strawberry_framework.orders import OrderSet, order_input_type
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils.typing import object_result

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


class _Denied(BasePermission):
    @override
    def has_permission(self, source: object, info: object, **kwargs: object) -> bool:
        return False


@pytest.mark.parametrize("name", ["title", "genres"], ids=["scalar", "relation"])
def test_a_generated_field_never_replaces_a_guarded_interface_field(name: str) -> None:
    """Selecting a column or relation an interface guards raises instead of dropping the guard."""

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    @strawberry.interface
    class Guarded:
        title: str = strawberry.field(permission_classes=[_Denied])
        genres: list[GenreType] = strawberry.field(permission_classes=[_Denied])

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", name)
            interfaces = (Guarded,)

    assert registry.get(Book) is BookType
    with pytest.raises(
        ConfigurationError,
        match=rf"BookType: Meta\.fields selects '{name}', which Guarded declares with permission",
    ):
        finalize_django_types()


class _Passing(FieldExtension):
    """An extension a consumer declares on a field."""


class _ProjectField(StrawberryField):
    """A project's own field class."""


def _guarded() -> object:
    """A field with a permission class."""
    return object_result(strawberry.field, permission_classes=[_Denied])


def _guarded_method() -> object:
    """A guarded field over a method, as ``@strawberry.field(...)`` builds it."""

    def method(self: object) -> str:
        return str(self)

    return strawberry.field(method, permission_classes=[_Denied])


def _no_names() -> list[str]:
    """Resolve to nothing."""
    return []


def _base(
    field: object,
    *bases: type[object],
    name: str = "genres",
    called: str = "Guarded",
) -> type[object]:
    """A class assigning ``field`` to ``name``."""
    return type(called, bases, {name: field})


def _book_type(
    *bases: type[object],
    fields: tuple[str, ...] = ("id", "genres"),
    node: bool = False,
    **namespace: object,
) -> type[object]:
    """Declare ``BookType`` on ``bases``, with the types its relations reach."""
    _ = make_django_type("GenreType", Genre, ("id", "name"), node=node)
    _ = make_django_type("ShelfType", Shelf, ("id", "code"), node=node)
    interfaces = (relay.Node,) if node else ()
    meta = type("Meta", (), {"model": Book, "fields": fields, "interfaces": interfaces})
    return new_class(
        "BookType",
        (*bases, DjangoType),
        exec_body=lambda body: body.update({"Meta": meta, **namespace}),
    )


def _published(type_cls: type[object]) -> dict[str, StrawberryField]:
    """Finalize, and return the fields ``type_cls`` publishes by Python name."""
    finalize_django_types()
    return {
        field.python_name: field for field in get_object_definition(type_cls, strict=True).fields
    }


@pytest.mark.parametrize(
    "guarded",
    [
        _guarded,
        lambda: object_result(strawberry.field, extensions=[_Passing()]),
        _guarded_method,
        lambda: _ProjectField(permission_classes=[_Denied]),
        lambda: object_result(
            relay.connection,
            relay.ListConnection[relay.Node],
            permission_classes=[_Denied],
        ),
    ],
    ids=[
        "permission_classes",
        "extensions",
        "method",
        "field_class",
        "relay_connection",
    ],
)
@pytest.mark.parametrize("name", ["genres", "shelf", "title"])
def test_a_generated_field_never_replaces_a_guarded_base_class_field(
    name: str,
    guarded: Callable[[], object],
) -> None:
    """Selecting a name a plain base class guards raises, naming the type, field and base."""
    _ = _book_type(_base(guarded(), name=name), fields=("id", name))

    with pytest.raises(
        ConfigurationError,
        match=rf"BookType: Meta\.fields selects '{name}', which Guarded declares with .* Leave "
        r"the name out of Meta\.fields, or assign the field on the type itself",
    ):
        finalize_django_types()


@pytest.mark.parametrize(
    "bases",
    [
        lambda: (_base(_guarded(), DjangoType),),
        lambda: (type("Nearer", (_base(_guarded()),), {}),),
        lambda: (type("First", (), {}), _base(_guarded())),
        lambda: (_base(_guarded(), strawberry.type(type("Decorated", (), {}))),),
        lambda: (
            type("Nearer", (_base(_guarded()),), {"__annotations__": {"genres": list[str]}}),
        ),
    ],
    ids=[
        "abstract-type",
        "grandparent",
        "second-base",
        "child-of-strawberry-type",
        "re-annotated",
    ],
)
def test_a_guarded_field_is_found_on_every_base(
    bases: Callable[[], tuple[type[object], ...]],
) -> None:
    """The base may sit anywhere in the MRO, and a nearer annotation alone does not replace it."""
    _ = _book_type(*bases())

    with pytest.raises(ConfigurationError, match="'genres', which Guarded declares"):
        finalize_django_types()


def test_a_type_annotation_alone_does_not_take_over_a_guarded_relation() -> None:
    """An annotated relation keeps the generated resolver, which would replace the base's field."""
    _ = _book_type(_base(_guarded()), __annotations__={"genres": list[str]})

    with pytest.raises(ConfigurationError, match="'genres', which Guarded declares"):
        finalize_django_types()


@pytest.mark.parametrize(
    "nearer",
    [lambda: object_result(strawberry.field), lambda: None],
    ids=["field", "none"],
)
def test_a_nearer_base_replaces_a_farther_guarded_field(nearer: Callable[[], object]) -> None:
    """The nearest base decides: an unguarded field or a plain value leaves the generated one."""
    book_type = _book_type(_base(nearer(), _base(_guarded()), called="Nearer"))

    assert not _published(book_type)["genres"].extensions


def test_a_field_assigned_on_the_type_replaces_a_guarded_base_class_field() -> None:
    """The type's own assignment is the override, whatever the base declares."""
    own = _guarded_method()

    assert _published(_book_type(_base(_guarded()), genres=own))["genres"] is own


@pytest.mark.parametrize(
    "unguarded",
    [
        lambda: strawberry.field(resolver=_no_names),
        lambda: object_result(relay.connection, relay.ListConnection[relay.Node]),
        relay.node,
    ],
    ids=["resolver", "relay_connection", "relay_node"],
)
def test_an_unguarded_base_class_field_leaves_the_generated_relation(
    unguarded: Callable[[], object],
) -> None:
    """A base's field without permission classes or extensions of its own refuses nothing."""
    field = unguarded()

    assert _published(_book_type(_base(field)))["genres"] is not field


def test_an_unguarded_base_class_column_without_a_default_raises() -> None:
    """The column cannot be published over it, which the error says before ``dataclasses`` fails."""
    _ = _book_type(
        _base(object_result(strawberry.field, description="A title"), name="title"),
        fields=("title",),
    )

    with pytest.raises(ConfigurationError, match="'title', which Guarded declares"):
        finalize_django_types()


def test_a_base_class_column_with_a_default_is_published_as_the_base_declares_it() -> None:
    """The generated annotation takes the base's field over, permission classes included."""
    declared = object_result(strawberry.field, default="", permission_classes=[_Denied])
    book_type = _book_type(_base(declared, name="title"), fields=("title",))

    assert _published(book_type)["title"] is declared


def _child_of(parent: type[object], name: str) -> type[object]:
    """Declare ``ChildType``, a second type of the parent's model selecting ``name`` again."""
    meta = type("Meta", (), {"model": Book, "fields": ("id", name)})
    return type("ChildType", (parent,), {"Meta": meta})


_PRIMARY_META = type("Meta", (), {"model": Book, "fields": ("id", "title"), "primary": True})


@pytest.mark.parametrize("declared_on", ["parent", "mixin above the parent"])
def test_a_column_never_replaces_the_guarded_field_a_concrete_parent_publishes(
    declared_on: str,
) -> None:
    """The parent is decorated first and publishes its guard, which the child's column drops."""
    guarded = object_result(strawberry.field, default="", permission_classes=[_Denied])
    if declared_on == "parent":
        parent = _book_type(Meta=_PRIMARY_META, title=guarded, __annotations__={"title": str})
    else:
        parent = _book_type(_base(guarded, name="title"), Meta=_PRIMARY_META)
    _ = _child_of(parent, "title")

    owner = "BookType" if declared_on == "parent" else "Guarded"
    with pytest.raises(
        ConfigurationError,
        match=f"ChildType: .* 'title', which {owner} declares",
    ):
        finalize_django_types()


def test_a_relation_never_replaces_the_guarded_field_of_a_concrete_parent() -> None:
    """A parent's own guarded relation is refused on every Strawberry, as an interface's is."""
    parent = _book_type(Meta=_PRIMARY_META, genres=_guarded_method())
    _ = _child_of(parent, "genres")

    with pytest.raises(ConfigurationError, match=r"ChildType: .* 'genres', which BookType"):
        finalize_django_types()


def test_a_child_selects_again_what_a_concrete_parent_generated() -> None:
    """A parent's generated relation, connection and file column carry no guard to lose."""

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

    book_types: list[type[object]] = []
    media_types: list[type[object]] = []
    for primary in (True, False):
        for types, model, name in (
            (book_types, Book, "genres"),
            (media_types, MediaSpecimen, "attachment"),
        ):
            meta = {
                "model": model,
                "fields": ("id", name),
                "interfaces": (relay.Node,),
                "relation_shapes": {name: "both"} if model is Book else None,
                "primary": primary,
            }
            namespace = {"Meta": type("Meta", (), meta)}
            parent = types[0] if types else DjangoType
            types.append(type(f"{model.__name__}{primary}", (parent,), namespace))

    assert registry.get(Genre) is GenreType
    assert set(_published(book_types[1])) == {"_id", "genres", "genres_connection"}
    assert set(_published(media_types[1])) == {"_id", "attachment"}


def test_a_guarded_base_class_field_over_a_file_column_raises() -> None:
    """A file column has a generated resolver, which replaces even a field with a default."""
    declared = object_result(strawberry.field, default="", permission_classes=[_Denied])

    class MediaType(_base(declared, DjangoType, name="attachment")):
        class Meta:
            model = MediaSpecimen
            fields = ("id", "attachment")

    assert registry.get(MediaSpecimen) is MediaType
    with pytest.raises(ConfigurationError, match="'attachment', which Guarded declares"):
        finalize_django_types()


def test_a_synthesized_connection_never_replaces_a_guarded_base_class_field() -> None:
    """The relation's generated connection collides with a guarded field of its name on a base."""
    _ = _book_type(_base(_guarded(), name="genres_connection"), node=True)

    with pytest.raises(
        ConfigurationError,
        match=r"BookType: .* 'genres_connection' collides with the existing field of that name "
        r"on Guarded\. Rename the colliding attribute, or opt out",
    ):
        finalize_django_types()


def test_a_synthesized_connection_replaces_an_unguarded_base_class_field() -> None:
    """An unguarded field of the connection's name on a plain base refuses nothing."""
    unguarded = object_result(relay.connection, relay.ListConnection[relay.Node])
    book_type = _book_type(_base(unguarded, name="genres_connection"), node=True)

    assert _published(book_type)["genres_connection"] is not unguarded


@pytest.mark.parametrize("fields", [("id", "title"), ("title",)], ids=["selected", "unselected"])
def test_a_relay_id_never_replaces_a_guarded_base_class_id(fields: tuple[str, ...]) -> None:
    """``relay.Node`` supplies the id whatever ``Meta.fields`` selects, so a guarded one raises."""
    with pytest.raises(
        ConfigurationError,
        match=r"BookType: Guarded declares id with permission classes or extensions.*\(id: ID!\)",
    ):
        _ = _book_type(_base(_guarded(), name="id"), fields=fields, node=True)


def test_an_unguarded_base_class_id_leaves_the_relay_id() -> None:
    """A plain base's unguarded ``id`` is not published, and refuses nothing."""
    book_type = _book_type(
        _base(object_result(strawberry.field), name="id"),
        fields=("id",),
        node=True,
    )

    assert list(_published(book_type)) == ["_id"]


def test_a_guarded_name_of_an_unpublished_relay_key_refuses_nothing() -> None:
    """A Relay type drops its key column, so nothing is generated over the base's field."""

    class EditionType(_base(_guarded(), DjangoType, name="isbn_13")):
        class Meta:
            model = Edition
            fields = ("isbn_13", "imprint")
            interfaces = (relay.Node,)

    assert list(_published(EditionType)) == ["_id", "imprint"]


def _types_with_a_refused_secondary() -> list[type[DjangoType]]:
    """Declare a genre, a primary book and a secondary book guarding a generated field."""

    class Shared(DjangoType):
        genres = _guarded()

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    class BookType(Shared):
        class Meta:
            model = Book
            fields = ("id", "title")
            primary = True

    class SecondBookType(Shared):
        class Meta:
            model = Book
            fields = ("id", "genres")

    return [GenreType, BookType, SecondBookType]


_REFUSED_SECONDARY = r"SecondBookType: .* 'genres', which Shared"


def test_a_refused_secondary_type_leaves_every_type_undecorated() -> None:
    """The refusal precedes decoration, the sibling types' included."""
    declared = _types_with_a_refused_secondary()

    with pytest.raises(ConfigurationError, match=_REFUSED_SECONDARY):
        finalize_django_types()

    assert [type_cls for type_cls in declared if has_object_definition(type_cls)] == []


def test_a_refused_secondary_type_is_refused_by_a_second_finalize() -> None:
    """A second call cannot publish the refused type, nor decorate its siblings."""
    declared = _types_with_a_refused_secondary()
    with pytest.raises(ConfigurationError, match=_REFUSED_SECONDARY):
        finalize_django_types()

    with pytest.raises(ConfigurationError, match=_REFUSED_SECONDARY):
        finalize_django_types()

    assert [type_cls for type_cls in declared if has_object_definition(type_cls)] == []


def test_filterset_multi_owner_model_mismatch_raises_on_secondary_owner() -> None:
    """A secondary owner with an incompatible model is rejected during FilterSet binding."""

    class GenreFilterSet(FilterSet):
        class Meta:
            model = Genre
            fields = {"name": ["exact"]}

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")
            filterset_class = GenreFilterSet

    assert registry.get(Genre) is GenreType

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            filterset_class = GenreFilterSet

    assert registry.get(Book) is BookType

    with pytest.raises(
        ConfigurationError,
        match=r"A filterset's Meta\.model must be its owner's model",
    ):
        finalize_django_types()


def test_orderset_non_class_meta_model_is_typed_at_finalize() -> None:
    """A non-class OrderSet ``Meta.model`` is a typed finalize failure, not a ``TypeError``.

    The order side reads the RAW ``Meta.model`` (no metaclass validation, unlike
    the filter side's django-filter-validated ``_meta.model``), so the Django
    lazy-ref string idiom reaches the owner-binding model-compat guard. The
    guard must raise the family model-mismatch ``ConfigurationError`` naming
    the declared value instead of leaking ``issubclass()``'s raw ``TypeError``.
    """

    class GenreOrderSet(OrderSet):
        class Meta:
            model = "library.Genre"
            fields = ("name",)

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")
            orderset_class = GenreOrderSet

    assert registry.get(Genre) is GenreType

    with pytest.raises(
        ConfigurationError,
        match=r"An orderset's Meta\.model must be its owner's model",
    ) as excinfo:
        finalize_django_types()
    # The shared template names the declared VALUE by its repr.
    assert "'library.Genre'" in str(excinfo.value)


def test_orderset_multi_owner_model_mismatch_raises_on_secondary_owner() -> None:
    """A secondary owner with an incompatible model is rejected during OrderSet binding."""

    class GenreOrderSet(OrderSet):
        class Meta:
            model = Genre
            fields = ("name",)

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")
            orderset_class = GenreOrderSet

    assert registry.get(Genre) is GenreType

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            orderset_class = GenreOrderSet

    assert registry.get(Book) is BookType

    with pytest.raises(
        ConfigurationError,
        match=r"An orderset's Meta\.model must be its owner's model",
    ):
        finalize_django_types()


def test_finalize_rerun_after_phase3_raise_keeps_finalized_sets_wired() -> None:
    """A recover-in-place rerun does not orphan sets wired via finalized types.

    Pass 1 finalizes ``AType`` then raises mid-Phase-3 decorating ``BType``;
    the rerun must resume instead of flagging ``AFilter`` orphan because
    subpass 1 skipped its finalized owner.
    """

    class AFilter(FilterSet):
        class Meta:
            model = Book
            fields = {"title": ["exact"]}

    class AType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            filterset_class = AFilter

    class BType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

        def label_resolver(self: BType) -> str:
            del self  # Strawberry binds the root to ``self``; the resolver never reads it
            return "x"

        # A method resolver with no return annotation, named as the field it backs: Strawberry
        # refuses it while decorating.
        del label_resolver.__annotations__["return"]
        label_resolver.__qualname__ = label_resolver.__qualname__.removesuffix("_resolver")
        label = strawberry.field(label_resolver)

    filter_input_type(AFilter)

    with pytest.raises(
        MissingReturnAnnotationError,
        match='Return annotation missing for field "label"',
    ):
        finalize_django_types()
    a_def = registry.get_definition(AType)
    assert a_def is not None
    assert a_def.finalized
    b_def = registry.get_definition(BType)
    assert b_def is not None
    assert not b_def.finalized
    assert not registry.is_finalized()

    def _fixed_label(self: BType) -> str:
        del self  # Strawberry binds the root to ``self``; the fixed resolver never reads it
        return "x"

    # basedpyright: the fixture replaces the decoration-failing field with the
    # fixed one; the assignment intentionally changes the attribute's type
    BType.label = strawberry.field(resolver=_fixed_label)  # pyright: ignore[reportAttributeAccessIssue]

    finalize_django_types()

    b_def = registry.get_definition(BType)
    assert b_def is not None
    assert b_def.finalized
    assert registry.is_finalized()


def test_finalize_binds_the_filter_family_before_the_order_family() -> None:
    """Filtersets bind before ordersets in one finalize (spec-028 Decision 6).

    Both families hold an orphan helper reference; each family's binder refuses its
    own orphan, so the error the finalize raises names the family that bound first.
    """

    class StandaloneFilter(FilterSet):
        class Meta:
            model = Book
            fields = {"title": ["exact"]}

    class StandaloneOrder(OrderSet):
        class Meta:
            model = Book
            fields = ("title",)

    # Helper-reference both sets without wiring either to a DjangoType.
    filter_input_type(StandaloneFilter)
    order_input_type(StandaloneOrder)

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    assert registry.get(Genre) is GenreType

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()
    msg = str(exc_info.value)
    assert "filterset_class = StandaloneFilter" in msg
    assert "StandaloneOrder" not in msg

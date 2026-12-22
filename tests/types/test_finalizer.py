"""Finalizer malformed-state boundaries and the sidecar family bind order.

Live schema composition is ``examples/fakeshop/test_query/test_schema_composition_api.py``.
This file keeps finalize-time diagnostics that never become a GraphQL response.
"""

from __future__ import annotations

import pytest
import strawberry
from apps.library.models import Book, Genre
from strawberry.exceptions import MissingReturnAnnotationError
from strawberry.permission import BasePermission
from typing_extensions import override

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, filter_input_type
from django_strawberry_framework.orders import OrderSet, order_input_type
from django_strawberry_framework.registry import registry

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

"""DjangoType tests for GenericForeignKey rejection and GenericRelation support.

``content_object`` auto-map refusal is class-creation time. Reverse GenericRelation
payloads over HTTP live in
``examples/fakeshop/test_query/test_library_api.py``
(``test_generic_relation_tags_resolve_over_http_with_optimizer``). This module
keeps the GFK auto-map refusal, exclude-and-finalize field set, and the
``list[TaggedItemType]`` annotation rewrite, and the refusal of the reverse
``GenericRel`` a ``related_query_name`` makes visible on the generic-key model. The rows an
annotated key serves are live in ``examples/fakeshop/test_query/test_generic_key_api.py``; here a
key holds a row of an unmanaged multi-table child whose own key is not its published parent's.
"""

import re

import pytest
import strawberry
from apps.library.models import Branch, TaggedItem
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Model, QuerySet
from strawberry import relay
from strawberry.types import get_object_definition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import definition_raises
from tests._relation_fixtures import RpGenericTag
from tests.optimizer._link_models import (
    LnkBoth,
    LnkLeft,
    LnkOwnKey,
    LnkRight,
    grandchild_tables,
)

_REVERSE_GENERIC_REFUSAL = (
    "RpGenericTag.holder is the reverse side of a GenericRelation (its related_query_name). "
    "Django can neither select_related it nor read it as a related object, so it cannot be "
    "auto-mapped to a GraphQL type. Exclude it via Meta.exclude, or supply an explicit "
    "annotation or resolver."
)


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def test_generic_foreign_key_raises_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="cannot be auto-mapped to a single GraphQL type"):

        @definition_raises
        class TaggedItemType(DjangoType):
            class Meta:
                model = TaggedItem
                fields = "__all__"


@pytest.mark.parametrize(
    ("fields", "exclude"),
    [(("id", "holder"), None), (None, ("content_object", "content_type"))],
    ids=["named_in_fields", "left_in_by_exclude"],
)
def test_visible_reverse_generic_relation_is_refused_at_declaration(
    fields: tuple[str, ...] | None,
    exclude: tuple[str, ...] | None,
) -> None:
    """The reverse ``GenericRel`` is no related object Django can join or read.

    ``select_related`` refuses it and its instance accessor is the holder's
    manager, so a type that selects it is refused when it is declared, never
    published as a single related object that fails every query reading it.
    """
    meta_attrs = {"model": RpGenericTag, "fields": fields, "exclude": exclude}
    meta = type("Meta", (), {k: v for k, v in meta_attrs.items() if v is not None})
    with pytest.raises(ConfigurationError, match=re.escape(_REVERSE_GENERIC_REFUSAL)):
        type("RpGenericTagType", (DjangoType,), {"__module__": __name__, "Meta": meta})
    assert registry.get(RpGenericTag) is None


def test_visible_reverse_generic_relation_names_its_shape_in_relation_shapes() -> None:
    """A ``relation_shapes`` entry over it is the single-valued refusal, naming the shape."""
    with pytest.raises(
        ConfigurationError,
        match=re.escape("names single-valued relation 'holder' (reverse GenericRelation)"),
    ):

        @definition_raises
        class RpGenericTagType(DjangoType):
            class Meta:
                model = RpGenericTag
                fields = ("id", "holder")
                interfaces = (relay.Node,)
                relation_shapes = {"holder": "connection"}


def test_consumer_authored_reverse_generic_relation_is_exempt() -> None:
    """A consumer-authored field over it owns its shape, so the declaration stands."""

    class RpGenericTagType(DjangoType):
        holder: str

        class Meta:
            model = RpGenericTag
            fields = ("id", "holder")

    assert registry.get(RpGenericTag) is RpGenericTagType


def test_generic_foreign_key_works_if_excluded() -> None:
    class ContentTypeType(DjangoType):
        class Meta:
            model = ContentType
            fields = ("id", "app_label", "model")

    assert registry.get(ContentType) is ContentTypeType

    class TaggedItemType(DjangoType):
        class Meta:
            model = TaggedItem
            exclude = ("content_object",)

    finalize_django_types()

    assert hasattr(TaggedItemType, "__strawberry_definition__")
    field_names = {
        field.python_name for field in get_object_definition(TaggedItemType, strict=True).fields
    }
    assert "content_object" not in field_names
    assert {
        "id",
        "tag",
        "content_type",
        "object_id",
    } <= field_names


def test_generic_relation_reverse_side_finalizes_to_list_target() -> None:
    class BranchType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name", "tags")

    class TaggedItemType(DjangoType):
        class Meta:
            model = TaggedItem
            fields = ("id", "tag")

    finalize_django_types()
    assert BranchType.__annotations__["tags"] == list[TaggedItemType]


@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize(
    ("child", "parent"),
    [
        pytest.param(LnkBoth, LnkRight, id="second-parent"),
        pytest.param(LnkOwnKey, LnkLeft, id="child-with-its-own-key"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_child_row_meets_the_parents_hook_by_the_parents_key(
    child: type[Model],
    parent: type[Model],
    *,
    optimizer: bool,
) -> None:
    """The hook is asked about the child's own parent row, not the one its key happens to name.

    Hidden parent rows of no child come first, so each child's key is the key of one of them.
    """

    class ParentType(DjangoType):
        class Meta:
            model = parent
            fields = (parent._meta.pk.name,)

        @classmethod
        @override
        def get_queryset(cls, queryset: QuerySet[Model], info: object) -> QuerySet[Model]:
            del info
            shown.append(sorted(queryset.values_list("pk", flat=True)))
            return queryset.exclude(pk__in=hidden)

    class TaggedItemType(DjangoType):
        content_object: ParentType | None

        class Meta:
            model = TaggedItem
            fields = ("tag", "content_object")

    @strawberry.type
    class Query:
        tags: list[TaggedItemType] = DjangoListField(TaggedItemType)

    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )
    shown: list[list[object]] = []
    with grandchild_tables(connection):
        for _ in range(3):
            _ = parent._default_manager.create()
        hidden = list(parent._default_manager.values_list("pk", flat=True))
        rows = [child._default_manager.create() for _ in range(2)]
        for row in rows:
            _ = TaggedItem.objects.create(tag="t", content_object=row)
        result = schema.execute_sync("{ tags { contentObject { __typename } } }")
        TaggedItem.objects.all().delete()

    assert result.errors is None
    assert result.data == {"tags": [{"contentObject": {"__typename": "ParentType"}}] * 2}
    key = parent._meta.pk.attname
    # The tags are read in no declared order, and the hook is asked in theirs.
    assert sorted(shown, key=str) == sorted(([read_attr(row, key)] for row in rows), key=str)
    assert all(read_attr(row, "pk") in hidden for row in rows)

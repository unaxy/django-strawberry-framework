"""Converter tests for the DRF serializer-field -> Strawberry annotation registry.

Covers ``django_strawberry_framework/rest_framework/serializer_converter.py``:

- ``convert_serializer_field`` scalar mappings + required-ness for every supported
  ``serializers.Field`` class (text-like -> ``str`` via the MRO walk, the numeric /
  temporal / uuid / json / list / multi-choice cases);
- the fail-loud dispatch: a custom ``serializers.Field`` subclass with no supported
  ancestor raises ``ConfigurationError`` (the load-bearing no-catch-all assertion -
  no silent ``String`` fallback), and a nested serializer / a relation-child or
  nested-serializer-child ``ListField`` raise (the nested child's message naming the field and
  its opt-in remedy, spelled for the nested level holding the field; a refusal inside a list
  of lists naming the outermost field and no remedy);
- the relation / file kind flags the input builder finalizes;
- the renamed-field reverse map (declared name -> GraphQL name; backing column via
  ``source``, a reverse relation by its accessor; declared name preserved as
  ``target_name``), the id-like-suffix rule,
  the dotted-``source`` rejection, the serializer-only relation (``queryset.model``),
  and the missing-primary-DjangoType raise;
- a field whose kind (scalar / file / relation) disagrees with the column it writes (refused:
  a relation over a scalar, file or scalar-key column, the ``pk`` alias included, a file field
  over a scalar column, any other field over a file column) beside the matching-kind controls
  and a ``SlugRelatedField`` over a scalar column keeping its own refusal;
- a choice field admitting a value (a declared choice, or ``""`` from ``allow_blank``) its
  choice column does not list (refused: declared, ``source``-mapped, ``extra_kwargs``, an
  integer column) beside the accepted ``blank=True`` column, the read-back comparison and the
  serializer-only field;
- a grouped choice column: a declared flat ``ChoiceField`` checked against the column's
  flattened values (accepted, or refused for a value the column does not list), an
  ``ArrayField`` whose ``base_field`` is grouped (a declared ``MultipleChoiceField`` or
  ``ListField(child=ChoiceField)`` checked the same way per element), and the refusal of every
  field that would take the column's read enum, naming the declared field that writes the
  column's value;
- a ``Choices.__empty__`` ``(None, label)`` pair left to ``allow_null``: the auto
  ``ModelSerializer`` field, a serializer-only ``ChoiceField`` / ``MultipleChoiceField`` and an
  ``ArrayField`` element build with no ``_None`` member;
- a ``MultipleChoiceField`` over a single-value choice column (refused: declared,
  ``source``-mapped, ``serializer_choice_field``-generated) beside the accepted
  ``ArrayField`` (element values checked against its ``base_field``), ``JSONField`` and
  non-choice text columns.

The relation id-type (Relay-``GlobalID`` vs raw pk, single + multi) is pinned at
the ``resolve_serializer_field`` build site over a real model's primary
``DjangoType``; those assertions live here (where the converter resolves the id)
and in ``test_inputs.py`` (where the built input field's type is asserted).
Live input shapes: ``examples/fakeshop/test_query/test_library_api.py`` serializer
introspection rows.

System-under-test runs against the products ``Item`` / ``Category`` fixtures per
``AGENTS.md``, a package-local Relay ``DjangoType`` over library ``Genre``,
``Book.circulation_status`` as the choices column and ``scalars.MediaSpecimen``
as the file column.
"""

from __future__ import annotations

import datetime
import decimal
import re
import tempfile
import uuid
from collections.abc import Callable, Iterator
from enum import Enum
from typing import TYPE_CHECKING, NewType, NoReturn, get_origin

import pytest
import strawberry
from apps.library import models as library_models
from apps.library.models import Book
from apps.products import models as product_models
from apps.scalars import models as scalar_models
from apps.scalars.models import MediaSpecimen, ScalarSpecimen
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.functional import SimpleLazyObject
from rest_framework import serializers
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import DjangoType
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import model_column_write_kind
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework import serializer_converter
from django_strawberry_framework.rest_framework.accessors import base_fields, bound_fields
from django_strawberry_framework.rest_framework.serializer_converter import (
    SerializerFieldConversion,
    backing_model_field,
    convert_serializer_field,
    nested_serializer_child,
    normalize_serializer_source,
    register_serializer_field_converter,
    require_one_segment_source,
    resolve_serializer_field,
    serializer_field_description,
    serializer_field_input_attr,
    serializer_only_relation_annotation,
)
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import convert_choices_to_enum
from django_strawberry_framework.utils._narrowing import dict_of, enum_value, read_attr
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
)
from django_strawberry_framework.utils.typing import call_forwarded
from tests._idioms import (
    ModelSerializerBase,
    bind_parentless,
    concrete_field,
    make_relay_target,
    register_products_types,
    type_args,
    with_null,
)
from tests._postgres_fields import FakeArrayField, patch_array_field

if TYPE_CHECKING:
    from pathlib import Path
    from typing import TypeAlias, TypeVar

    from django_strawberry_framework.rest_framework.serializer_converter import DRFField

    _M = TypeVar("_M", bound=models.Model)
    # DRF's stubs type a related field's constructor as returning it or a ``ManyRelatedField``.
    _PkRelation: TypeAlias = (
        serializers.RelatedField[_M, _M, object] | serializers.ManyRelatedField
    )
    _SlugRelation: TypeAlias = (
        serializers.RelatedField[_M, str, str] | serializers.ManyRelatedField
    )

    # A column's descriptor types as django-stubs declares them (set type, get type), spelled out
    # because the checker runs without the django-stubs mypy plugin that would infer them.
    _Char: TypeAlias = models.CharField[str | int, str]
    _Int: TypeAlias = models.IntegerField[float | int | str, int]


def _enum_members(enum_cls: object) -> dict[str, object]:
    """``{name: value}`` for every member of ``enum_cls``, which must be an ``Enum`` class."""
    assert isinstance(enum_cls, type)
    assert issubclass(enum_cls, Enum)
    return {member.name: enum_value(member) for member in enum_cls}


@pytest.fixture
def _restore_converter_registry() -> Iterator[None]:
    """Snapshot + restore the module converter registry so a test registration cannot leak.

    The serializer-field converter registry mirrors the read-side ``SCALAR_MAP``: a
    mutable module dict NOT reset by ``registry.clear()``, so a test that registers a
    converter restores the snapshot on teardown.
    """
    snapshot = dict(serializer_converter._SERIALIZER_FIELD_CONVERTERS)
    yield
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.clear()
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.update(snapshot)


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# ---------------------------------------------------------------------------
# Scalar field annotations + required-ness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (serializers.CharField(), str),
        (serializers.EmailField(), str),
        (serializers.SlugField(), str),
        (serializers.URLField(), str),
        (serializers.RegexField(regex=r".*"), str),
        (serializers.ChoiceField(choices=["a", "b"]), str),
        (serializers.IntegerField(), int),
        (serializers.FloatField(), float),
        (serializers.DecimalField(max_digits=5, decimal_places=2), decimal.Decimal),
        (serializers.BooleanField(), bool),
        (serializers.UUIDField(), uuid.UUID),
        (serializers.DateField(), datetime.date),
        (serializers.DateTimeField(), datetime.datetime),
        (serializers.TimeField(), datetime.time),
        (serializers.JSONField(), strawberry.scalars.JSON),
    ],
)
def test_scalar_field_annotations(field: DRFField, expected: object) -> None:
    """Each supported scalar serializer field maps to its Strawberry annotation, kind ``scalar``."""
    conversion = convert_serializer_field(bind_parentless(field, "f"))
    assert conversion.annotation == expected
    assert conversion.kind == SCALAR


def test_required_ness_reflects_field_required() -> None:
    """``required`` mirrors ``field.required`` for both states."""
    assert (
        convert_serializer_field(
            bind_parentless(serializers.CharField(required=True), "f"),
        ).required
        is True
    )
    assert (
        convert_serializer_field(
            bind_parentless(serializers.CharField(required=False), "f"),
        ).required
        is False
    )


def test_bound_field_name_refuses_an_unbound_field() -> None:
    """A field no serializer has bound carries no name; reading one raises ``TypeError``."""
    assert (
        serializer_converter._bound_field_name(bind_parentless(serializers.CharField(), "f"))
        == "f"
    )
    with pytest.raises(TypeError, match="expected an instance of str, got NoneType"):
        serializer_converter._bound_field_name(serializers.CharField())


def test_email_field_maps_via_mro_under_charfield() -> None:
    """A known subclass (``EmailField``) resolves to its ``CharField`` parent's scalar (MRO walk)."""
    assert (
        convert_serializer_field(bind_parentless(serializers.EmailField(), "f")).annotation is str
    )


def test_converting_one_field_twice_yields_the_same_scalar_conversion() -> None:
    """The input-only converter takes the field alone and answers it the same way each call."""
    a = convert_serializer_field(bind_parentless(serializers.CharField(), "f"))
    b = convert_serializer_field(bind_parentless(serializers.CharField(), "f"))
    assert a.annotation is b.annotation is str
    assert a.kind == b.kind == SCALAR


# ---------------------------------------------------------------------------
# List / multi-choice
# ---------------------------------------------------------------------------


def test_list_field_scalar_child_maps_to_list() -> None:
    """``ListField(child=IntegerField())`` -> ``list[int]`` (recursive through the scalar registry)."""
    field = bind_parentless(serializers.ListField(child=serializers.IntegerField()), "nums")
    conversion = convert_serializer_field(field)
    assert conversion.annotation == list[int]
    assert conversion.kind == SCALAR


def test_multiple_choice_field_maps_to_list_str() -> None:
    """``MultipleChoiceField`` -> ``list[str]`` (precedes the scalar ``ChoiceField`` -> ``str``)."""
    field = bind_parentless(serializers.MultipleChoiceField(choices=["a", "b"]), "tags")
    conversion = convert_serializer_field(field)
    assert conversion.annotation == list[str]
    assert conversion.kind == SCALAR


def test_list_field_relation_child_raises() -> None:
    """A ``ListField`` whose child is a relation raises (only a scalar child is supported)."""
    register_products_types()
    field = bind_parentless(
        serializers.ListField(
            child=serializers.PrimaryKeyRelatedField(
                queryset=product_models.Category.objects.all(),
            ),
        ),
        "cats",
    )
    with pytest.raises(ConfigurationError, match="ListField whose child"):
        convert_serializer_field(field)


def test_list_field_nested_serializer_child_raises() -> None:
    """A ``ListField`` whose child is a nested serializer raises."""

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    field = bind_parentless(serializers.ListField(child=Inner()), "items")
    message = (
        "Serializer field 'items' is a ListField whose child is a nested Inner; only a scalar "
        "child is supported. Declare the field as Inner(many=True) and opt it in through the "
        "mutation's Meta.nested_fields ({'items': NestedSerializerConfig(...)}) - the serializer "
        "must implement create()/update() for the nested write."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        convert_serializer_field(field)


class _ListChild(serializers.Serializer[object]):
    x = serializers.CharField()


def _many_category_ids() -> DRFField:
    """A ``PrimaryKeyRelatedField(many=True)``: DRF builds a ``ManyRelatedField`` around it."""
    many: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=product_models.Category.objects.all(),
    )
    return many


_NO_LIST_OF_LISTS_OF_OBJECTS = (
    "only a scalar child is supported. A list of lists of nested objects has no input shape."
)
_NO_LIST_OF_LISTS_OF_IDS = (
    "only a scalar child is supported. A list of lists of relation ids has no input shape."
)


@pytest.mark.parametrize(
    ("make_child", "message"),
    [
        pytest.param(
            lambda: serializers.ListField(child=_ListChild()),
            "Serializer field 'items' nests a ListField whose child is a nested _ListChild; "
            + _NO_LIST_OF_LISTS_OF_OBJECTS,
            id="list-of-list-of-nested",
        ),
        pytest.param(
            lambda: _ListChild(many=True),
            "Serializer field 'items' is a ListField whose child is a nested "
            "_ListChild(many=True); " + _NO_LIST_OF_LISTS_OF_OBJECTS,
            id="list-of-many-nested",
        ),
        pytest.param(
            lambda: serializers.ListField(
                child=serializers.PrimaryKeyRelatedField(
                    queryset=product_models.Category.objects.all(),
                ),
            ),
            "Serializer field 'items' nests a ListField whose child is a PrimaryKeyRelatedField "
            "(a relation); " + _NO_LIST_OF_LISTS_OF_IDS,
            id="list-of-list-of-relation",
        ),
        pytest.param(
            _many_category_ids,
            "Serializer field 'items' is a ListField whose child is a ManyRelatedField "
            "(a relation); " + _NO_LIST_OF_LISTS_OF_IDS,
            id="list-of-many-relation",
        ),
        pytest.param(
            serializers.ListField,
            "Serializer field 'items' nests a ListField with no explicit child field; a GraphQL "
            "list input requires a typed scalar child "
            "(e.g. ListField(child=serializers.CharField())).",
            id="list-of-untyped-list",
        ),
    ],
)
def test_list_field_refusal_names_the_outermost_field_and_a_list_of_lists_has_no_remedy(
    make_child: Callable[[], DRFField],
    message: str,
) -> None:
    """A refusal inside a list of lists names the serializer field, never DRF's empty child name.

    DRF binds a ``ListField`` child under ``''``. A list of lists of objects or ids has no input
    shape, so the refusal names no remedy: ``many=True`` would change the data shape, and
    dropping the field is refused while the serializer requires it.
    """
    field = bind_parentless(serializers.ListField(child=make_child()), "items")
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        convert_serializer_field(field)


def test_a_refusal_inside_an_opted_in_nested_serializer_spells_the_opt_in_at_its_level() -> None:
    """A field of a nested serializer is opted in through the enclosing ``NestedSerializerConfig``.

    Both nested refusals (a ``ListField`` of nested objects and an un-opted nested serializer)
    spell the mutation's ``Meta.nested_fields`` value from the top, wrapping every enclosing
    nested field; the ``many=True`` item DRF binds under ``''`` adds no level.
    """

    class Leaf(serializers.Serializer[object]):
        code = serializers.CharField()

    class Kid(serializers.Serializer[object]):
        extra = serializers.ListField(child=Leaf())
        sub = Leaf()

    class Top(ModelSerializerBase[product_models.Category]):
        kids = Kid(many=True)

        class Meta:
            model = product_models.Category
            fields = ("name", "kids")

    kid, many = nested_serializer_child(bound_fields(Top())["kids"])
    assert many
    kid_fields = bound_fields(kid)
    list_message = (
        "Serializer field 'extra' is a ListField whose child is a nested Leaf; only a scalar "
        "child is supported. Declare the field as Leaf(many=True) and opt it in through the "
        "mutation's Meta.nested_fields ({'kids': NestedSerializerConfig(nested_fields="
        "{'extra': NestedSerializerConfig(...)})}) - the serializer "
        "must implement create()/update() for the nested write."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(list_message)}$"):
        convert_serializer_field(kid_fields["extra"])
    with pytest.raises(ConfigurationError) as nested:
        resolve_serializer_field(kid_fields["sub"], None, "KidInput")
    assert (
        "Declare it in the mutation's Meta.nested_fields ({'kids': NestedSerializerConfig("
        "nested_fields={'sub': NestedSerializerConfig(...)})})"
    ) in str(nested.value)


def test_list_field_file_child_raises() -> None:
    """A ``ListField`` whose child is a ``FileField`` raises (a FILE-kind child is not a scalar).

    A ``FileField`` child is neither a relation nor a nested serializer (those raise
    earlier), so it reaches the scalar-child guard: ``convert_serializer_field`` returns
    a ``FILE`` kind with a ``None`` annotation, which is rejected.
    """
    field = bind_parentless(serializers.ListField(child=serializers.FileField()), "files")
    with pytest.raises(ConfigurationError, match="does not resolve to a scalar"):
        convert_serializer_field(field)


def test_serializer_only_many_related_field_maps_to_id_list() -> None:
    """A serializer-only ``PrimaryKeyRelatedField(many=True)`` -> ``list[ID]``.

    This is the column-less M2M annotation.

    The ``many=True`` (``ManyRelatedField``) analog of the single serializer-only relation:
    no backing column, so the related model resolves from ``child_relation.queryset.model``
    and the id type follows the Relay-vs-raw-pk rule against the target's primary.
    """
    relay_target, _ = make_relay_target()
    field: _PkRelation[library_models.Genre] = bind_parentless(
        serializers.PrimaryKeyRelatedField(many=True, queryset=relay_target.objects.all()),
        "targets",
    )
    input_attr, annotation, related_model = serializer_only_relation_annotation(
        field,
        RELATION_MULTI,
    )
    assert input_attr == "targets"
    assert annotation == list[strawberry.ID]
    assert related_model is relay_target


def test_nested_serializer_field_raises() -> None:
    """A nested ``Serializer`` field raises (a nested write is an explicit opt-in)."""

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    with pytest.raises(ConfigurationError, match="nested"):
        convert_serializer_field(bind_parentless(Inner(), "inner"))


def test_list_serializer_field_raises() -> None:
    """A ``ListSerializer`` (a ``many=True`` nested serializer) raises."""

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    with pytest.raises(ConfigurationError, match="nested"):
        convert_serializer_field(bind_parentless(Inner(many=True), "items"))


def test_nested_serializer_child_reports_single_vs_many() -> None:
    """``nested_serializer_child`` peels a ``ListSerializer`` to its child, a single one to itself.

    ``many=True`` peels to the child; ``many=False`` returns the serializer itself.
    """

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    single = bind_parentless(Inner(), "single")
    child_single, many_single = serializer_converter.nested_serializer_child(single)
    assert child_single is single
    assert many_single is False

    many = bind_parentless(Inner(many=True), "many")
    child_many, many_flag = serializer_converter.nested_serializer_child(many)
    assert isinstance(child_many, Inner)
    assert many_flag is True


def test_resolve_serializer_field_rejects_nested_over_relation_column() -> None:
    """A nested serializer over a REVERSE-relation column fails loud, not misrouted as a relation.

    ``resolve_serializer_field`` rejects a nested serializer FIRST, before the backing-column
    lookup - so a ``CategorySerializer.items = ItemInline(many=True)`` (whose ``items`` source
    resolves to the reverse-relation column) is a clear opt-in error, never silently typed as a
    relation-id input.
    """

    class ItemInline(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name",)

    class CategorySer(ModelSerializerBase[product_models.Category]):
        items = ItemInline(many=True)

        class Meta:
            model = product_models.Category
            fields = ("name", "items")

    field = bound_fields(CategorySer())["items"]
    with pytest.raises(ConfigurationError) as exc:
        resolve_serializer_field(field, product_models.Category, "CategorySerInput")
    assert str(exc.value) == (
        "Serializer field 'items' is a nested ListSerializer; nested serializer writes are "
        "opt-in only. Declare it in the mutation's Meta.nested_fields "
        "({'items': NestedSerializerConfig(...)}) - the serializer must implement "
        "create()/update() for the nested write - or model the relation with a "
        "PrimaryKeyRelatedField."
    )


# ---------------------------------------------------------------------------
# Relation / file kind flags
# ---------------------------------------------------------------------------


def test_primary_key_related_field_is_relation_single() -> None:
    """``PrimaryKeyRelatedField`` -> kind ``relation_single`` (annotation finalized at build site)."""
    register_products_types()
    field: _PkRelation[product_models.Category] = bind_parentless(
        serializers.PrimaryKeyRelatedField(queryset=product_models.Category.objects.all()),
        "category",
    )
    conversion = convert_serializer_field(field)
    assert conversion.kind == RELATION_SINGLE
    assert conversion.annotation is None


def test_many_related_field_is_relation_multi() -> None:
    """``PrimaryKeyRelatedField(many=True)`` (a ``ManyRelatedField``) -> kind ``relation_multi``."""
    register_products_types()
    field: _PkRelation[product_models.Category] = bind_parentless(
        serializers.PrimaryKeyRelatedField(
            many=True,
            queryset=product_models.Category.objects.all(),
        ),
        "cats",
    )
    conversion = convert_serializer_field(field)
    assert conversion.kind == RELATION_MULTI
    assert conversion.annotation is None


def test_slug_related_field_raises_non_pk_relation() -> None:
    """A writable ``SlugRelatedField`` (a non-PK relation) fails loud.

    Only ``PrimaryKeyRelatedField`` decodes to a primary key; a slug-expecting field has
    no pk-based input shape, so it raises rather than silently misdecoding a pk.
    """
    register_products_types()
    field: _SlugRelation[product_models.Category] = bind_parentless(
        serializers.SlugRelatedField(
            slug_field="name",
            queryset=product_models.Category.objects.all(),
        ),
        "category",
    )
    with pytest.raises(ConfigurationError, match="PrimaryKeyRelatedField"):
        convert_serializer_field(field)


def test_many_related_field_non_pk_child_raises() -> None:
    """A ``ManyRelatedField`` wrapping a non-PK child (``SlugRelatedField(many=True)``) fails loud."""
    register_products_types()
    field: _SlugRelation[product_models.Category] = bind_parentless(
        serializers.SlugRelatedField(
            many=True,
            slug_field="name",
            queryset=product_models.Category.objects.all(),
        ),
        "cats",
    )
    with pytest.raises(ConfigurationError, match="PrimaryKeyRelatedField"):
        convert_serializer_field(field)


def test_file_and_image_fields_are_file_kind() -> None:
    """``FileField`` / ``ImageField`` -> kind ``file`` (the ``Upload`` annotation is build-site)."""
    assert convert_serializer_field(bind_parentless(serializers.FileField(), "f")).kind == FILE
    # ``ImageField`` requires Pillow at validate time, but construction +
    # conversion only read the class, so no Pillow dependency here.
    assert convert_serializer_field(bind_parentless(serializers.ImageField(), "f")).kind == FILE


# ---------------------------------------------------------------------------
# Fail-loud dispatch - no base-Field catch-all (the load-bearing assertion)
# ---------------------------------------------------------------------------


def test_unknown_custom_field_subclass_raises() -> None:
    """A custom ``serializers.Field`` subclass with no supported ancestor raises ``ConfigurationError``.

    The catch-all-shadowing regression: a ``serializers.Field -> str`` catch-all
    would make this silently become ``String``. The raise proves no such catch-all
    exists - there is no silent ``String`` fallback.
    """

    class CustomField(serializers.Field[object, object, object, object]):
        @override
        def to_internal_value(self, data: object) -> object:  # never called in conversion.
            return data

        @override
        def to_representation(self, value: object) -> object:  # never called in conversion.
            return value

    with pytest.raises(ConfigurationError) as exc_info:
        convert_serializer_field(bind_parentless(CustomField(), "x"))
    assert str(exc_info.value) == (
        "Unsupported serializer field type 'CustomField' on serializer field 'x'. "
        "convert_serializer_field has no mapping for it and no supported ancestor; register a "
        "converter for it with register_serializer_field_converter, or, if the field is "
        "optional, drop it via Meta.fields / Meta.exclude."
    )


# ---------------------------------------------------------------------------
# id-like suffix rule (declared-name driven, no doubled _id_id / _pk_id)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "expected_attr"),
    [("category", "category_id"), ("category_id", "category_id"), ("category_pk", "category_pk")],
)
def test_id_like_suffix_rule(declared: str, expected_attr: str) -> None:
    """A single relation's declared name drives the input attr (no doubling)."""
    assert serializer_field_input_attr(declared, RELATION_SINGLE) == expected_attr


def test_multi_relation_keeps_plain_name() -> None:
    """A multi relation keeps the plain declared name (already a collection of ids)."""
    assert serializer_field_input_attr("cats", RELATION_MULTI) == "cats"


# ---------------------------------------------------------------------------
# Renamed fields - the source axis
# ---------------------------------------------------------------------------


def test_renamed_scalar_resolves_backing_column_via_source() -> None:
    """``full_name = CharField(source="name")`` resolves the ``name`` column, keeps the declared name."""
    register_products_types()

    class RenamedSer(ModelSerializerBase[product_models.Item]):
        full_name = serializers.CharField(source="name")

        class Meta:
            model = product_models.Item
            fields = ("full_name",)

    field = bound_fields(RenamedSer())["full_name"]
    # Backing column resolved via source, not declared name.
    column = backing_model_field(product_models.Item, field)
    assert column is not None
    assert column.name == "name"
    python_attr, _annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert python_attr == "full_name"
    assert spec.graphql_name == "fullName"
    assert spec.target_name == "full_name"  # declared name preserved in reverse map
    assert spec.source == "name"
    assert spec.kind == SCALAR


def test_renamed_relation_resolves_backing_column_and_id_like_name() -> None:
    """``category_pk = PrimaryKeyRelatedField(source="category")`` -> ``categoryPk``, column via source."""
    register_products_types()

    class RenamedSer(ModelSerializerBase[product_models.Item]):
        category_pk: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            queryset=product_models.Category.objects.all(),
            source="category",
        )

        class Meta:
            model = product_models.Item
            fields = ("category_pk",)

    field = bound_fields(RenamedSer())["category_pk"]
    python_attr, _annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert python_attr == "category_pk"  # already id-like, no doubling
    assert spec.graphql_name == "categoryPk"
    assert spec.target_name == "category_pk"
    assert spec.source == "category"
    assert spec.kind == RELATION_SINGLE
    # The relation's target model is recorded on the spec at build time.
    assert spec.related_model is product_models.Category


def test_model_backed_relation_cardinality_mismatch_raises() -> None:
    """A DRF ``many=True`` relation cannot masquerade as a scalar FK input."""
    register_products_types()

    class MismatchedSer(ModelSerializerBase[product_models.Item]):
        category_ids: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            many=True,
            queryset=product_models.Category.objects.all(),
            source="category",
        )

        class Meta:
            model = product_models.Item
            fields = ("category_ids",)

    field = bound_fields(MismatchedSer())["category_ids"]
    with pytest.raises(ConfigurationError, match="cardinality"):
        resolve_serializer_field(field, product_models.Item, "X")


def test_many_relation_bound_to_an_attname_reports_the_cardinality_mismatch() -> None:
    """A ``many=True`` field over an FK's ``attname`` is refused for its cardinality first.

    The cardinality guard runs before the attname guard, so the consumer is told the shape is
    wrong (one id, not a list) rather than only the spelling.
    """
    relation_field: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=product_models.Category.objects.all(),
        source="category_id",
    )
    field = bound_fields(_relation_field_serializer(product_models.Item, "cat", relation_field)())[
        "cat"
    ]
    message = (
        "Serializer relation field 'cat' has a cardinality mismatch: it declares many=True, "
        "but its backing model relation Item.category requires a single related object. "
        "Align the serializer relation's many= shape with the model relation, or map the "
        "field to a serializer-only target with an explicit queryset."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, product_models.Item, "X")


def _relation_field_serializer(
    model: type[models.Model],
    name: str,
    field: DRFField,
) -> type[serializers.ModelSerializer[models.Model]]:
    """A ``ModelSerializer`` over ``model`` declaring (and listing only) ``name = field``."""
    meta = type("Meta", (), {"model": model, "fields": (name,)})
    return type(
        f"{model.__name__}RelationSer",
        (serializers.ModelSerializer,),
        {name: field, "Meta": meta},
    )


@pytest.mark.parametrize(
    (
        "model",
        "name",
        "source",
        "target",
        "relation",
    ),
    [
        pytest.param(
            product_models.Item,
            "cat",
            "category_id",
            product_models.Category,
            "Item.category",
            id="fk-renamed",
        ),
        pytest.param(
            product_models.Item,
            "category_id",
            None,
            product_models.Category,
            "Item.category",
            id="fk-declared-attname",
        ),
        pytest.param(
            library_models.MembershipCard,
            "pat",
            "patron_id",
            library_models.Patron,
            "MembershipCard.patron",
            id="one-to-one",
        ),
        pytest.param(
            library_models.PatronProfile,
            "fav",
            "favorite_genre_id",
            library_models.Genre,
            "PatronProfile.favorite_genre",
            id="to-field-fk",
        ),
        pytest.param(
            library_models.TaggedItem,
            "ct",
            "content_type_id",
            ContentType,
            "TaggedItem.content_type",
            id="generic-fk-content-type",
        ),
        pytest.param(
            library_models.LendingDesk,
            "ptr",
            "venue_ptr_id",
            library_models.Venue,
            "LendingDesk.venue_ptr",
            id="mti-parent-link",
        ),
    ],
)
def test_relation_bound_to_its_attname_is_refused(
    model: type[models.Model],
    name: str,
    source: str | None,
    target: type[models.Model],
    relation: str,
) -> None:
    """A ``PrimaryKeyRelatedField`` whose source is a forward relation's ``attname`` fails loud.

    It validates to the related instance, which DRF writes under the attname: the default
    ``create()`` cannot insert it and ``update()`` leaves it in the column attribute. The
    remedy binds the relation by name, so the declared name (and GraphQL name) stays.
    """
    kwargs: dict[str, object] = {"queryset": target._default_manager.all()}
    if source is not None:
        kwargs["source"] = source
    relation_field: _PkRelation[models.Model] = serializers.PrimaryKeyRelatedField(**kwargs)
    field = bound_fields(_relation_field_serializer(model, name, relation_field)())[name]
    attname = source or name
    relation_name = relation.split(".")[1]
    message = (
        f"Serializer relation field {name!r} binds source {attname!r}, the column (attname) of "
        f"relation {relation}. A PrimaryKeyRelatedField validates to the related instance, "
        "which DRF writes under the source as spelled: Django cannot insert an instance into "
        f"{attname!r} (every create fails) and an update leaves the instance in that "
        f"attribute. Bind the relation instead: source={relation_name!r} (the declared name, "
        "and so the GraphQL input name, stays)."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, model, "ProbeInput")


@pytest.mark.parametrize(
    (
        "model",
        "target",
        "relation",
        "attname",
    ),
    [
        pytest.param(
            library_models.PatronProfile,
            library_models.Patron,
            "PatronProfile.patron",
            "patron_id",
            id="one-to-one-key",
        ),
        pytest.param(
            library_models.LendingDesk,
            library_models.Venue,
            "LendingDesk.venue_ptr",
            "venue_ptr_id",
            id="mti-parent-link",
        ),
    ],
)
@pytest.mark.parametrize(
    ("name", "declared"),
    [
        pytest.param("pid", {"source": "pk"}, id="renamed"),
        pytest.param("pk", {}, id="declared-pk"),
        pytest.param("pids", {"source": "pk", "many": True}, id="many"),
    ],
)
def test_relation_bound_to_the_pk_alias_of_its_key_is_refused(
    model: type[models.Model],
    target: type[models.Model],
    relation: str,
    attname: str,
    name: str,
    declared: dict[str, object],
) -> None:
    """A ``PrimaryKeyRelatedField`` over ``pk`` where the primary key is a relation fails loud.

    ``Options.get_field`` has no ``pk``, but Django's ``pk`` alias writes the key relation's
    column: DRF hands ``pk=<instance>`` to the create, as with the ``attname``. The remedy binds
    the relation by name, so the declared name (and GraphQL name) stays.
    """
    relation_field: _PkRelation[models.Model] = serializers.PrimaryKeyRelatedField(
        queryset=target._default_manager.all(),
        **declared,
    )
    field = bound_fields(_relation_field_serializer(model, name, relation_field)())[name]
    relation_name = relation.split(".")[1]
    message = (
        f"Serializer relation field {name!r} binds source 'pk', the primary-key alias of the "
        f"column (attname {attname!r}) of relation {relation}. A PrimaryKeyRelatedField "
        "validates to the related instance, which DRF writes under the source as spelled: "
        "Django cannot insert an instance into 'pk' (every create fails) and an update leaves "
        f"the instance in that attribute. Bind the relation instead: source={relation_name!r} "
        "(the declared name, and so the GraphQL input name, stays)."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, model, "ProbeInput")


def test_file_field_over_the_pk_alias_of_a_relation_key_is_refused() -> None:
    """A ``FileField`` over ``pk`` where the primary key is a relation fails loud.

    ``Options.get_field`` has no ``pk``, but the alias writes the key relation's
    column: DRF hands ``pk=<uploaded file>`` to the create, which no key column
    can hold. A scalar over the same alias keeps the model-less scalar path (it
    writes the attname value); only the file kind is refused.
    """
    field = bound_fields(
        _relation_field_serializer(
            library_models.PatronProfile,
            "attachment",
            serializers.FileField(source="pk"),
        )(),
    )["attachment"]
    message = _kind_mismatch_message(
        "attachment",
        "FileField",
        "pk",
        "PatronProfile.patron",
        ("file", "scalar"),
    )

    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, library_models.PatronProfile, "ProbeInput")


def _categories() -> models.QuerySet[product_models.Category]:
    """The ``Category`` queryset a probe relation field validates against."""
    return product_models.Category.objects.all()


def _pk_relation(**kwargs: object) -> DRFField:
    """A ``PrimaryKeyRelatedField`` over ``Category`` (``many=True`` builds a ``ManyRelatedField``)."""
    relation: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
        queryset=_categories(),
        **kwargs,
    )
    return relation


def _slug_relation(**kwargs: object) -> DRFField:
    """A ``SlugRelatedField`` over ``Category.name``."""
    relation: _SlugRelation[product_models.Category] = serializers.SlugRelatedField(
        slug_field="name",
        queryset=_categories(),
        **kwargs,
    )
    return relation


def _kind_mismatch_message(
    name: str,
    field_class: str,
    source: str,
    column: str,
    kinds: tuple[str, str],
) -> str:
    """The full kind-mismatch refusal for ``name``; ``kinds`` is (field kind, column kind)."""
    field_kind, column_kind = kinds
    if column_kind == "file":
        consequence = f"whose input is an Upload the {field_class} cannot validate"
    else:
        validated = "uploaded file" if field_kind == "file" else "related instance"
        consequence = f"which cannot hold the {validated} DRF validates the field to"
    return (
        f"Serializer field {name!r} ({field_class}, source {source!r}) is a {field_kind} field, "
        f"but the model column it writes, {column}, is a {column_kind} column, {consequence}. "
        f"Declare a {column_kind} field for that column, or point source at a {field_kind} "
        "column."
    )


@pytest.mark.parametrize(
    (
        "name",
        "make_field",
        "field_class",
        "source",
        "column",
        "kinds",
    ),
    [
        pytest.param(
            "ref",
            lambda: _pk_relation(source="description"),
            "PrimaryKeyRelatedField",
            "description",
            "Item.description",
            ("relation", "scalar"),
            id="rel-over-text",
        ),
        pytest.param(
            "refs",
            lambda: _pk_relation(source="description", many=True),
            "ManyRelatedField",
            "description",
            "Item.description",
            ("relation", "scalar"),
            id="rel-many-over-text",
        ),
        pytest.param(
            "ref",
            lambda: _pk_relation(source="is_private"),
            "PrimaryKeyRelatedField",
            "is_private",
            "Item.is_private",
            ("relation", "scalar"),
            id="rel-over-bool",
        ),
        pytest.param(
            "ref",
            lambda: _pk_relation(source="attachment"),
            "PrimaryKeyRelatedField",
            "attachment",
            "Item.attachment",
            ("relation", "file"),
            id="rel-over-file",
        ),
        pytest.param(
            "refs",
            lambda: _pk_relation(source="attachment", many=True),
            "ManyRelatedField",
            "attachment",
            "Item.attachment",
            ("relation", "file"),
            id="rel-many-over-file",
        ),
        pytest.param(
            "ref",
            lambda: _pk_relation(source="id"),
            "PrimaryKeyRelatedField",
            "id",
            "Item.id",
            ("relation", "scalar"),
            id="rel-over-pk-column",
        ),
        pytest.param(
            "ref",
            lambda: _pk_relation(source="pk"),
            "PrimaryKeyRelatedField",
            "pk",
            "Item.id",
            ("relation", "scalar"),
            id="rel-over-pk-alias",
        ),
        pytest.param(
            "refs",
            lambda: _pk_relation(source="pk", many=True),
            "ManyRelatedField",
            "pk",
            "Item.id",
            ("relation", "scalar"),
            id="rel-many-over-pk-alias",
        ),
        pytest.param(
            "attachment",
            lambda: serializers.FileField(source="name"),
            "FileField",
            "name",
            "Item.name",
            ("file", "scalar"),
            id="file-over-text",
        ),
        pytest.param(
            "picture",
            lambda: serializers.ImageField(source="description"),
            "ImageField",
            "description",
            "Item.description",
            ("file", "scalar"),
            id="image-over-text",
        ),
        pytest.param(
            "upload",
            lambda: serializers.FileField(source="id"),
            "FileField",
            "id",
            "Item.id",
            ("file", "scalar"),
            id="file-over-pk-column",
        ),
        pytest.param(
            "upload",
            lambda: serializers.FileField(source="pk"),
            "FileField",
            "pk",
            "Item.id",
            ("file", "scalar"),
            id="file-over-pk-alias",
        ),
        pytest.param(
            "label",
            lambda: serializers.CharField(source="attachment"),
            "CharField",
            "attachment",
            "Item.attachment",
            ("scalar", "file"),
            id="char-over-file",
        ),
        pytest.param(
            "count",
            lambda: serializers.IntegerField(source="attachment"),
            "IntegerField",
            "attachment",
            "Item.attachment",
            ("scalar", "file"),
            id="int-over-file",
        ),
        pytest.param(
            "ref",
            lambda: _slug_relation(source="attachment"),
            "SlugRelatedField",
            "attachment",
            "Item.attachment",
            ("relation", "file"),
            id="slug-over-file",
        ),
    ],
)
def test_field_whose_kind_disagrees_with_its_column_is_refused(
    name: str,
    make_field: Callable[[], DRFField],
    field_class: str,
    source: str,
    column: str,
    kinds: tuple[str, str],
) -> None:
    """A serializer field of another kind than the column it writes fails loud at build.

    The build would type the input as the column (a scalar, or ``Upload``) while DRF validates
    the declared field, so no write could store what it validates. The
    refusal names the field, its class, its ``source``, the column and both kinds, for a
    relation over a scalar or file column (``many=True`` included), a relation over the
    scalar primary key by its name or the ``pk`` alias, a file field over a scalar column
    (by the ``pk`` alias included), and any field but a ``FileField`` over a file column.
    """
    register_products_types()
    field = bound_fields(_relation_field_serializer(product_models.Item, name, make_field())())[
        name
    ]
    message = _kind_mismatch_message(name, field_class, source, column, kinds)

    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, product_models.Item, "ProbeInput")


def _get_fields_serializer(
    make_probe: Callable[[], DRFField],
) -> type[serializers.ModelSerializer[product_models.Item]]:
    """An ``Item`` serializer over ``name`` whose ``get_fields()`` adds ``probe`` undeclared."""

    class GetFieldsSer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name",)

        @override
        def get_fields(self) -> dict[str, DRFField]:
            fields = base_fields(super())
            fields["probe"] = make_probe()
            return fields

    return GetFieldsSer


def _field_mapping_serializer() -> type[serializers.ModelSerializer[models.Model]]:
    """An ``Item`` serializer whose ``serializer_field_mapping`` builds a ``BooleanField`` as a file."""
    mapping = dict_of(read_attr(serializers.ModelSerializer, "serializer_field_mapping"))
    mapping[models.BooleanField] = serializers.FileField
    meta = type("Meta", (), {"model": product_models.Item, "fields": ("is_private",)})
    return type(
        "FieldMappingSer",
        (serializers.ModelSerializer,),
        {"serializer_field_mapping": mapping, "Meta": meta},
    )


@pytest.mark.parametrize(
    (
        "make_serializer",
        "name",
        "field_class",
        "source",
        "column",
        "kinds",
    ),
    [
        pytest.param(
            lambda: _get_fields_serializer(lambda: _pk_relation(source="description")),
            "probe",
            "PrimaryKeyRelatedField",
            "description",
            "Item.description",
            ("relation", "scalar"),
            id="get-fields-rel-over-text",
        ),
        pytest.param(
            lambda: _get_fields_serializer(lambda: serializers.FileField(source="description")),
            "probe",
            "FileField",
            "description",
            "Item.description",
            ("file", "scalar"),
            id="get-fields-file-over-text",
        ),
        pytest.param(
            _field_mapping_serializer,
            "is_private",
            "FileField",
            "is_private",
            "Item.is_private",
            ("file", "scalar"),
            id="field-mapping-file-over-bool",
        ),
    ],
)
def test_undeclared_field_whose_kind_disagrees_with_its_column_is_refused(
    make_serializer: Callable[[], type[serializers.ModelSerializer[models.Model]]],
    name: str,
    field_class: str,
    source: str,
    column: str,
    kinds: tuple[str, str],
) -> None:
    """A field the serializer builds without declaring it is kind-checked like a declared one.

    ``get_fields()`` can add a relation or file field, and a ``serializer_field_mapping``
    override can build a file field for a scalar column; neither is in ``_declared_fields``,
    yet DRF writes what it validates the field to into the column all the same.
    """
    register_products_types()
    field = bound_fields(make_serializer()())[name]
    message = _kind_mismatch_message(name, field_class, source, column, kinds)

    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, product_models.Item, "ProbeInput")


@pytest.mark.parametrize(
    ("name", "declared", "field_class"),
    [
        pytest.param(
            "ref",
            {"source": "pk"},
            "PrimaryKeyRelatedField",
            id="rel-over-text-pk-alias",
        ),
        pytest.param(
            "refs",
            {"source": "pk", "many": True},
            "ManyRelatedField",
            id="rel-many-over-text-pk-alias",
        ),
    ],
)
def test_relation_over_the_pk_alias_of_a_text_key_is_refused(
    name: str,
    declared: dict[str, object],
    field_class: str,
) -> None:
    """A relation over ``pk`` where the primary key is a text column is a kind mismatch.

    DRF would write the related instance under ``pk``, and a text key stores its ``str()``.
    """
    relation: _PkRelation[library_models.Publisher] = serializers.PrimaryKeyRelatedField(
        queryset=library_models.Publisher.objects.all(),
        **declared,
    )
    field = bound_fields(_relation_field_serializer(library_models.Edition, name, relation)())[
        name
    ]
    message = _kind_mismatch_message(
        name,
        field_class,
        "pk",
        "Edition.isbn_13",
        ("relation", "scalar"),
    )

    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, library_models.Edition, "ProbeInput")


@pytest.mark.parametrize(
    ("make_field", "kind", "annotation"),
    [
        pytest.param(
            lambda: serializers.FileField(source="attachment"),
            FILE,
            Upload,
            id="file-over-file",
        ),
        pytest.param(
            lambda: serializers.ImageField(source="attachment"),
            FILE,
            Upload,
            id="image-over-file",
        ),
        pytest.param(
            lambda: serializers.CharField(source="description"),
            SCALAR,
            str,
            id="char-over-text",
        ),
    ],
)
def test_field_whose_kind_matches_its_column_builds(
    make_field: Callable[[], DRFField],
    kind: str,
    annotation: object,
) -> None:
    """A file field over a file column and a scalar over a scalar column both build."""
    register_products_types()
    field = bound_fields(_relation_field_serializer(product_models.Item, "probe", make_field())())[
        "probe"
    ]

    _attr, built, spec = resolve_serializer_field(field, product_models.Item, "ProbeInput")

    assert (spec.kind, built) == (kind, annotation)


def test_pk_relation_over_a_relation_column_passes_the_kind_check() -> None:
    """A ``PrimaryKeyRelatedField`` over a foreign key builds its relation input."""
    register_products_types()
    field = bound_fields(
        _relation_field_serializer(product_models.Item, "cat", _pk_relation(source="category"))(),
    )["cat"]

    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "ProbeInput")

    assert (spec.kind, spec.related_model, annotation) == (
        RELATION_SINGLE,
        product_models.Category,
        int,
    )


def test_slug_relation_over_a_scalar_column_keeps_the_pk_relation_refusal() -> None:
    """A ``SlugRelatedField`` over a scalar column keeps the conversion's own refusal text."""
    register_products_types()
    field = bound_fields(
        _relation_field_serializer(
            product_models.Item,
            "ref",
            _slug_relation(source="description"),
        )(),
    )["ref"]
    message = (
        "Serializer relation field 'ref' is a SlugRelatedField; only PrimaryKeyRelatedField is "
        "supported (the relation input decodes to a primary key). A slug / URL / custom related "
        "field has no pk-based input shape - use a PrimaryKeyRelatedField, or, if the field is "
        "optional, drop it via Meta.fields / Meta.exclude."
    )

    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, product_models.Item, "ProbeInput")


@pytest.mark.parametrize(
    ("name", "input_attr", "graphql_name"),
    [
        pytest.param("cat", "cat_id", "catId", id="renamed"),
        pytest.param("category_id", "category_id", "categoryId", id="declared-attname"),
    ],
)
def test_relation_bound_by_name_keeps_its_graphql_name(
    name: str,
    input_attr: str,
    graphql_name: str,
) -> None:
    """The remedy ``source="category"`` builds, and the declared name keeps its GraphQL name."""
    register_products_types()
    relation_field: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
        queryset=product_models.Category.objects.all(),
        source="category",
    )
    field = bound_fields(_relation_field_serializer(product_models.Item, name, relation_field)())[
        name
    ]
    python_attr, _annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert python_attr == input_attr
    assert spec.graphql_name == graphql_name
    assert spec.target_name == name
    assert spec.source == "category"
    assert spec.kind == RELATION_SINGLE


def _register_tagged_item_primary() -> None:
    class TaggedItemProbeType(DjangoType):
        class Meta:
            model = library_models.TaggedItem
            fields = ("id",)
            primary = True

    assert registry.get(library_models.TaggedItem) is TaggedItemProbeType


def _register_membership_card_primary() -> None:
    class MembershipCardProbeType(DjangoType):
        class Meta:
            model = library_models.MembershipCard
            fields = ("id", "barcode")
            primary = True

    assert registry.get(library_models.MembershipCard) is MembershipCardProbeType


def test_many_pk_related_field_over_generic_relation_column_emits_multi() -> None:
    """A many relation over a ``GenericRelation`` column emits a list id input, not one id.

    ``Branch.tags`` is collection-shaped (``one_to_many=True``) but not a many-to-many; the
    runtime ``ManyRelatedField`` validates a list of pks, so the generated input is a list.
    """
    _register_tagged_item_primary()
    tags_rel = library_models.Branch._meta.get_field("tags")
    assert tags_rel.one_to_many is True
    assert tags_rel.many_to_many is False

    class BranchTagSer(ModelSerializerBase[library_models.Branch]):
        tagged: _PkRelation[library_models.TaggedItem] = serializers.PrimaryKeyRelatedField(
            many=True,
            source="tags",
            queryset=library_models.TaggedItem.objects.all(),
        )

        class Meta:
            model = library_models.Branch
            fields = ("name", "tagged")

    field = bound_fields(BranchTagSer())["tagged"]
    _attr, annotation, spec = resolve_serializer_field(
        field,
        library_models.Branch,
        "ProbeInput",
    )
    assert spec.kind == RELATION_MULTI
    assert spec.related_model is library_models.TaggedItem
    assert get_origin(annotation) is list


def _register_relay_branch_primary() -> None:
    class BranchProbeType(DjangoType, relay.Node):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")
            primary = True

    assert registry.get(library_models.Branch) is BranchProbeType


def test_generic_foreign_key_target_without_primary_type_is_refused() -> None:
    """The queryset's model is held to the serializer flavor's registered-primary rule."""

    class GfkSer(ModelSerializerBase[library_models.TaggedItem]):
        content_object: _PkRelation[library_models.Branch] = serializers.PrimaryKeyRelatedField(
            queryset=library_models.Branch.objects.all(),
        )

        class Meta:
            model = library_models.TaggedItem
            fields = ("content_object",)

    field = bound_fields(GfkSer())["content_object"]
    with pytest.raises(ConfigurationError, match="'Branch', which has no registered primary"):
        resolve_serializer_field(field, library_models.TaggedItem, "ProbeInput")


def _many_branch_relation() -> _PkRelation[library_models.Branch]:
    return serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=library_models.Branch.objects.all(),
    )


def _branch_slug_relation() -> _SlugRelation[library_models.Branch]:
    return serializers.SlugRelatedField(
        slug_field="name",
        queryset=library_models.Branch.objects.all(),
    )


@pytest.mark.parametrize(
    ("relation_field", "match"),
    [
        pytest.param(
            _many_branch_relation,
            "TaggedItem.content_object requires a single related object",
            id="many",
        ),
        pytest.param(
            _branch_slug_relation,
            "is a SlugRelatedField; only PrimaryKeyRelatedField is supported",
            id="slug",
        ),
        pytest.param(
            serializers.CharField,
            "is a CharField; only PrimaryKeyRelatedField is supported",
            id="scalar",
        ),
    ],
)
def test_non_single_pk_field_over_generic_foreign_key_is_refused(
    relation_field: Callable[[], DRFField],
    match: str,
) -> None:
    """A ``GenericForeignKey`` holds one object: only a single ``PrimaryKeyRelatedField`` writes it.

    DRF hands the validated value to the descriptor, which reads a content type and pk off
    it, so a list, a slug or a scalar would fail every write.
    """
    _register_relay_branch_primary()
    meta = type("Meta", (), {"model": library_models.TaggedItem, "fields": ("content_object",)})
    serializer_cls = type(
        "GfkSer",
        (ModelSerializerBase,),
        {"content_object": relation_field(), "Meta": meta},
    )

    field = bound_fields(serializer_cls())["content_object"]
    with pytest.raises(ConfigurationError, match=match):
        resolve_serializer_field(field, library_models.TaggedItem, "ProbeInput")


def test_single_pk_related_field_over_reverse_o2o_column_emits_single() -> None:
    """A single relation over a reverse OneToOneRel stays a single id input.

    A ``OneToOneRel`` reports ``one_to_many=False`` (it mirrors the forward field's
    ``many_to_one``), so the shared column classifier the guard compares against calls it
    single-valued: the single spelling passes and the emitted kind stays ``relation_single`` - the
    reverse-O2O sibling of the forward-FK shape.
    """
    _register_membership_card_primary()
    rel = library_models.Patron._meta.get_field("card")
    assert type(rel).__name__ == "OneToOneRel"
    assert model_column_write_kind(rel) == RELATION_SINGLE

    class PatronSer(ModelSerializerBase[library_models.Patron]):
        card: _PkRelation[library_models.MembershipCard] = serializers.PrimaryKeyRelatedField(
            queryset=library_models.MembershipCard.objects.all(),
        )

        class Meta:
            model = library_models.Patron
            fields = ("name", "card")

    field = bound_fields(PatronSer())["card"]
    _attr, _annotation, spec = resolve_serializer_field(
        field,
        library_models.Patron,
        "ProbeInput",
    )
    assert spec.kind == RELATION_SINGLE
    assert spec.input_attr == "card_id"
    assert spec.graphql_name == "cardId"
    assert spec.related_model is library_models.MembershipCard


def test_many_over_reverse_o2o_column_is_rejected() -> None:
    """many=True over a reverse OneToOneRel is a cardinality mismatch (a collection lie)."""

    class PatronSer(ModelSerializerBase[library_models.Patron]):
        card: _PkRelation[library_models.MembershipCard] = serializers.PrimaryKeyRelatedField(
            many=True,
            queryset=library_models.MembershipCard.objects.all(),
        )

        class Meta:
            model = library_models.Patron
            fields = ("name", "card")

    field = bound_fields(PatronSer())["card"]
    with pytest.raises(ConfigurationError, match="cardinality"):
        resolve_serializer_field(field, library_models.Patron, "ProbeInput")


@pytest.mark.parametrize(
    ("model_cls", "column_name", "related_cls"),
    [
        pytest.param(library_models.Branch, "shelves", library_models.Shelf, id="reverse-fk"),
        pytest.param(library_models.Book, "genres", library_models.Genre, id="m2m"),
        pytest.param(
            library_models.Venue,
            "repairticket_set",
            library_models.RepairTicket,
            id="reverse-fk-default-accessor",
        ),
    ],
)
def test_single_over_collection_column_is_rejected(
    model_cls: type[models.Model],
    column_name: str,
    related_cls: type[models.Model],
) -> None:
    """A single relation over a reverse FK or a many-to-many is a cardinality mismatch."""

    class SingleSer(ModelSerializerBase[models.Model]):
        target: _PkRelation[models.Model] = serializers.PrimaryKeyRelatedField(
            queryset=related_cls._default_manager.all(),
            source=column_name,
        )

        class Meta:
            model = model_cls
            fields = ("target",)

    field = bound_fields(SingleSer())["target"]
    assert not isinstance(field, serializers.ManyRelatedField)
    with pytest.raises(ConfigurationError, match="cardinality"):
        resolve_serializer_field(field, model_cls, "ProbeInput")


def test_many_over_a_default_reverse_accessor_resolves_the_reverse_relation() -> None:
    """A reverse FK with no ``related_name`` is resolved by its accessor, DRF's key for it.

    ``RepairTicket.venue`` declares no ``related_name``: ``Venue.repairticket_set`` is the
    accessor DRF's ``ModelSerializer`` writes, ``repairticket`` only the query name.
    """

    class RepairTicketProbeType(DjangoType):
        class Meta:
            model = library_models.RepairTicket
            fields = ("id", "code")
            primary = True

    class VenueSer(ModelSerializerBase[library_models.Venue]):
        repairticket_set: _PkRelation[library_models.RepairTicket] = (
            serializers.PrimaryKeyRelatedField(
                many=True,
                queryset=library_models.RepairTicket.objects.all(),
            )
        )

        class Meta:
            model = library_models.Venue
            fields = ("name", "repairticket_set")

    field = bound_fields(VenueSer())["repairticket_set"]
    assert backing_model_field(library_models.Venue, field) is (
        library_models.Venue._meta.get_field("repairticket")
    )
    _attr, _annotation, spec = resolve_serializer_field(field, library_models.Venue, "ProbeInput")
    assert spec.kind == RELATION_MULTI
    assert spec.related_model is library_models.RepairTicket
    assert registry.get(library_models.RepairTicket) is RepairTicketProbeType


def test_serializer_only_field_named_by_a_reverse_query_name_stays_a_scalar() -> None:
    """A reverse relation's query name is no attribute DRF reads or writes, so no column."""

    class VenueSer(ModelSerializerBase[library_models.Venue]):
        repairticket = serializers.CharField(write_only=True)

        class Meta:
            model = library_models.Venue
            fields = ("name", "repairticket")

    field = bound_fields(VenueSer())["repairticket"]
    assert backing_model_field(library_models.Venue, field) is None
    attr, annotation, spec = resolve_serializer_field(field, library_models.Venue, "ProbeInput")
    assert (
        attr,
        annotation,
        spec.kind,
        spec.related_model,
    ) == (
        "repairticket",
        str,
        SCALAR,
        None,
    )


@pytest.mark.parametrize("many", [False, True], ids=["single", "many"])
def test_a_relation_spelled_by_a_reverse_query_name_is_refused(*, many: bool) -> None:
    """``Model(**kwargs)`` takes a reverse query name and sets nothing, so the write loses it."""
    relation_field: _PkRelation[library_models.RepairTicket] = serializers.PrimaryKeyRelatedField(
        many=many,
        queryset=library_models.RepairTicket.objects.all(),
        source="repairticket",
    )
    field = bound_fields(
        _relation_field_serializer(library_models.Venue, "tickets", relation_field)(),
    )["tickets"]
    message = (
        "Serializer relation field 'tickets' binds source 'repairticket', the query name of a "
        "reverse relation of Venue, which a write drops without an error. Bind the relation by "
        "its accessor: source='repairticket_set'."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, library_models.Venue, "ProbeInput")


@pytest.mark.parametrize(
    (
        "model",
        "name",
        "queryset_model",
        "target",
        "many",
    ),
    [
        pytest.param(
            library_models.Shelf,
            "branch",
            library_models.VisibleBranch,
            "Branch",
            False,
            id="proxy-of-the-target",
        ),
        pytest.param(
            library_models.BranchNote,
            "branch",
            library_models.Branch,
            "ProxyBranch",
            False,
            id="concrete-model-of-a-proxy-target",
        ),
        pytest.param(
            library_models.Venue,
            "repairticket_set",
            library_models.Genre,
            "RepairTicket",
            True,
            id="another-model-many",
        ),
    ],
)
def test_a_relation_queryset_over_another_model_than_the_target_is_refused_at_build(
    model: type[models.Model],
    name: str,
    queryset_model: type[models.Model],
    target: str,
    *,
    many: bool,
) -> None:
    """The write refuses such a field on every request, so the schema does not build."""
    relation_field: _PkRelation[models.Model] = serializers.PrimaryKeyRelatedField(
        many=many,
        queryset=queryset_model._default_manager.all(),
    )
    field = bound_fields(_relation_field_serializer(model, name, relation_field)())[name]
    message = (
        f"Serializer relation field {name!r} looks its rows up among {queryset_model.__name__}, "
        f"but the input decodes its ids against {target}, the model its relation targets, so "
        "every write would be refused. Declare the field's queryset over "
        f"{target}, filtered as you need; a proxy or a subclass of it is not accepted."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        resolve_serializer_field(field, model, "ProbeInput")


def test_model_backed_slug_related_field_raises() -> None:
    """A ``SlugRelatedField`` over a model RELATION column fails loud at resolve.

    The model-backed relation branch (``column.is_relation``) would otherwise type the
    field as a pk-decoding GlobalID / raw-pk input, silently misdecoding a pk into a
    slug-expecting field. It fails loud instead.
    """
    register_products_types()

    class SlugSer(ModelSerializerBase[product_models.Item]):
        category: _SlugRelation[product_models.Category] = serializers.SlugRelatedField(
            slug_field="name",
            queryset=product_models.Category.objects.all(),
        )

        class Meta:
            model = product_models.Item
            fields = ("category",)

    field = bound_fields(SlugSer())["category"]
    with pytest.raises(ConfigurationError, match="PrimaryKeyRelatedField"):
        resolve_serializer_field(field, product_models.Item, "X")


def test_dotted_source_on_model_column_field_raises() -> None:
    """``backing_model_field`` refuses a dotted ``source`` with ``ConfigurationError``."""
    register_products_types()

    class DottedSer(ModelSerializerBase[product_models.Item]):
        nm = serializers.CharField(source="category.name")

        class Meta:
            model = product_models.Item
            fields = ("nm",)

    field = bound_fields(DottedSer())["nm"]
    with pytest.raises(ConfigurationError, match="dotted source"):
        backing_model_field(product_models.Item, field)


def test_star_source_on_model_column_field_raises() -> None:
    """``backing_model_field`` refuses ``source="*"`` with ``ConfigurationError``."""
    register_products_types()
    field = bind_parentless(serializers.CharField(source="*"), "whole")
    with pytest.raises(ConfigurationError, match="dotted source"):
        backing_model_field(product_models.Item, field)


def test_require_one_segment_source_rejects_star_and_dotted() -> None:
    """The shared one-segment source helper rejects ``source='*'`` and dotted sources.

    ``backing_model_field`` and the nested-input walk both call this owner; column /
    nested nouns stay at the call sites via ``field_label`` / ``must_map_to``.
    """
    star = bind_parentless(serializers.CharField(source="*"), "whole")
    with pytest.raises(ConfigurationError, match="dotted source / source='\\*'"):
        require_one_segment_source(
            star,
            field_label="Serializer field 'whole'",
            must_map_to="a model-column-backed field must map to a single concrete column",
        )
    dotted = bind_parentless(serializers.CharField(source="a.b"), "nm")
    with pytest.raises(ConfigurationError, match="a nested write must map to a single attribute"):
        require_one_segment_source(
            dotted,
            field_label="Nested serializer field 'nm'",
            must_map_to="a nested write must map to a single attribute",
        )
    # One-segment source is the allowed shape (no raise).
    require_one_segment_source(
        bind_parentless(serializers.CharField(source="name"), "nm"),
        field_label="Serializer field 'nm'",
        must_map_to="a model-column-backed field must map to a single concrete column",
    )


def test_normalize_serializer_source_records_explicit_source_else_none() -> None:
    """The shared source-axis helper keeps renamed sources and folds the rest to ``None``.

    ``resolve_serializer_field`` and the nested-input walk both call this owner:
    a renamed source is recorded, the bind-default (equal to the declared name)
    and a falsy source record ``None``.
    """
    renamed = bind_parentless(serializers.CharField(source="name"), "nm")
    assert normalize_serializer_source(renamed, "nm") == "name"
    bind_default = bind_parentless(serializers.CharField(), "nm")
    assert normalize_serializer_source(bind_default, "nm") is None
    falsy = bind_parentless(serializers.CharField(source=""), "nm")
    assert normalize_serializer_source(falsy, "nm") is None


# ---------------------------------------------------------------------------
# Serializer-only relation (queryset.model) + missing primary DjangoType
# ---------------------------------------------------------------------------


def test_serializer_only_relation_resolves_target_from_queryset_model() -> None:
    """A plain-``Serializer`` relation resolves its target from ``field.queryset.model``."""
    register_products_types()

    class PlainSer(serializers.Serializer[object]):
        cat: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            queryset=product_models.Category.objects.all(),
        )

    field = bound_fields(PlainSer())["cat"]
    python_attr, annotation, spec = resolve_serializer_field(field, None, "X")
    assert python_attr == "cat_id"
    assert spec.kind == RELATION_SINGLE
    # Category's primary DjangoType is non-Relay -> raw pk scalar (int).
    assert annotation is int


def test_serializer_only_relation_to_relay_target_uses_id() -> None:
    """A serializer-only relation to a Relay primary becomes ``ID``."""
    relay_target, _ = make_relay_target()

    class PlainSer(serializers.Serializer[object]):
        target: _PkRelation[library_models.Genre] = serializers.PrimaryKeyRelatedField(
            queryset=relay_target.objects.all(),
        )

    field = bound_fields(PlainSer())["target"]
    _python_attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    assert annotation is strawberry.ID


def test_relation_with_no_backing_column_and_no_queryset_raises() -> None:
    """A read-only-ish relation with no column and no concrete queryset.model raises.

    A ``read_only=True`` relation carries no queryset; routed through the
    column-less path (no model) it cannot resolve a target and raises.
    """
    register_products_types()

    class PlainSer(serializers.Serializer[object]):
        rel: _PkRelation[models.Model] = serializers.PrimaryKeyRelatedField(read_only=True)

    field = bound_fields(PlainSer())["rel"]
    with pytest.raises(ConfigurationError, match=r"no concrete queryset\.model"):
        resolve_serializer_field(field, None, "X")


def test_relation_target_with_no_registered_primary_raises() -> None:
    """A relation whose target model has no registered primary DjangoType raises."""

    # No DjangoType registered for Category in this test -> the raise fires.
    class ItemSer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("category",)

    field = bound_fields(ItemSer())["category"]
    with pytest.raises(ConfigurationError, match="no registered primary DjangoType"):
        resolve_serializer_field(field, product_models.Item, "X")


# ---------------------------------------------------------------------------
# Expanded DRF scalar capability matrix - no catch-all
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (serializers.DictField(), strawberry.scalars.JSON),
        (serializers.IPAddressField(), str),
        (serializers.FilePathField(path=tempfile.gettempdir()), str),
        (serializers.DurationField(), str),
    ],
)
def test_expanded_scalar_matrix(field: DRFField, expected: object) -> None:
    """Each expanded-matrix scalar maps to its EXPLICIT annotation, kind ``scalar``.

    ``DictField`` -> ``JSON``; ``IPAddressField`` / ``FilePathField`` -> ``str``;
    ``DurationField`` -> ``str`` (a DELIBERATE scalar - DRF renders a duration as
    Django's duration text by default, not an accidental fallthrough).
    """
    conversion = convert_serializer_field(bind_parentless(field, "f"))
    assert conversion.annotation == expected
    assert conversion.kind == SCALAR


def test_hstore_field_maps_to_json_via_mro() -> None:
    """``HStoreField`` (a ``DictField`` subclass) resolves to ``JSON`` through the MRO walk."""
    conversion = convert_serializer_field(bind_parentless(serializers.HStoreField(), "h"))
    assert conversion.annotation == strawberry.scalars.JSON
    assert conversion.kind == SCALAR


def test_model_field_maps_via_wrapped_model_field() -> None:
    """``ModelField`` resolves its scalar through the wrapped Django ``model_field``."""
    field = serializers.ModelField(model_field=concrete_field(product_models.Item, "name"))
    conversion = convert_serializer_field(bind_parentless(field, "nm"))
    assert conversion.annotation is str
    assert conversion.kind == SCALAR


def test_model_field_over_unsupported_column_fails_loud() -> None:
    """A ``ModelField`` over an UNsupported column type raises (via ``scalar_for_field``, no ``String``)."""

    class WeirdField(models.Field[object, object]):
        pass

    weird = WeirdField()
    weird.set_attributes_from_name("weird")
    field = serializers.ModelField(model_field=weird)
    field.field_name = "weird"
    with pytest.raises(ConfigurationError, match="Unsupported Django field type"):
        convert_serializer_field(field)


# ---------------------------------------------------------------------------
# Public converter registry - sanctioned extension, no catch-all
# ---------------------------------------------------------------------------


class _CustomHexField(serializers.Field[object, object, object, object]):
    """A custom DRF field whose MRO has NO supported ancestor (unregistered -> raises)."""

    @override
    def to_internal_value(self, data: object) -> object:  # never called in conversion.
        return data

    @override
    def to_representation(self, value: object) -> object:  # never called in conversion.
        return value


@pytest.mark.usefixtures("_restore_converter_registry")
def test_unregistered_custom_field_raises_then_registered_maps() -> None:
    """A custom field raises until a converter is registered, then maps - and no catch-all appears."""
    # Unregistered: the fail-loud raise (no silent ``String``).
    with pytest.raises(
        ConfigurationError,
        match="Unsupported serializer field type '_CustomHexField'",
    ):
        convert_serializer_field(bind_parentless(_CustomHexField(), "c"))

    register_serializer_field_converter(
        _CustomHexField,
        lambda field: SerializerFieldConversion(annotation=str, required=field.required),
    )
    conversion = convert_serializer_field(bind_parentless(_CustomHexField(), "c"))
    assert conversion.annotation is str
    assert conversion.kind == SCALAR


@pytest.mark.usefixtures("_restore_converter_registry")
def test_registered_converter_malformed_return_is_configuration_error() -> None:
    """A registered converter must return the typed scalar conversion value object."""
    # basedpyright: the converter returning None is the hostile input under test;
    # register_serializer_field_converter types the parameter as SerializerFieldConverter
    register_serializer_field_converter(_CustomHexField, lambda _field: None)  # pyright: ignore[reportArgumentType]
    with pytest.raises(ConfigurationError, match="must return SerializerFieldConversion"):
        convert_serializer_field(bind_parentless(_CustomHexField(), "c"))


@pytest.mark.usefixtures("_restore_converter_registry")
def test_registered_converter_exception_propagates() -> None:
    """A registered converter is consumer code: what it raises propagates unchanged."""

    def broken_converter(_field: DRFField) -> NoReturn:
        raise RuntimeError("converter failed")

    register_serializer_field_converter(_CustomHexField, broken_converter)
    with pytest.raises(RuntimeError, match="converter failed"):
        convert_serializer_field(bind_parentless(_CustomHexField(), "c"))


@pytest.mark.usefixtures("_restore_converter_registry")
def test_registered_converter_relation_kind_is_configuration_error() -> None:
    """A scalar registry extension cannot bypass framework-owned relation handling."""
    register_serializer_field_converter(
        _CustomHexField,
        lambda field: SerializerFieldConversion(
            annotation=None,
            kind=RELATION_SINGLE,
            required=field.required,
        ),
    )
    with pytest.raises(ConfigurationError, match="must return a scalar conversion"):
        convert_serializer_field(bind_parentless(_CustomHexField(), "c"))


@pytest.mark.usefixtures("_restore_converter_registry")
def test_register_converter_resolves_unregistered_subclass_via_mro() -> None:
    """A registered converter also covers the field class's unregistered subclasses (MRO walk)."""
    register_serializer_field_converter(
        _CustomHexField,
        lambda field: SerializerFieldConversion(annotation=str, required=field.required),
    )

    class _CustomHexSubclass(_CustomHexField):
        pass

    assert convert_serializer_field(bind_parentless(_CustomHexSubclass(), "c")).annotation is str


@pytest.mark.usefixtures("_restore_converter_registry")
def test_register_converter_override_guard() -> None:
    """Re-registering an already-mapped class raises unless ``override=True``."""

    def conv(field: DRFField) -> SerializerFieldConversion:
        return SerializerFieldConversion(annotation=int, required=field.required)

    with pytest.raises(ConfigurationError, match="already registered for 'CharField'"):
        register_serializer_field_converter(serializers.CharField, conv)
    # ``override=True`` replaces it.
    register_serializer_field_converter(serializers.CharField, conv, override=True)
    assert (
        convert_serializer_field(bind_parentless(serializers.CharField(), "f")).annotation is int
    )


@pytest.mark.parametrize(
    "field_class",
    [
        pytest.param(int, id="non-field-class"),
        # The likely slip: an instance where the class belongs. The class check runs
        # first, so ``issubclass`` never sees the instance and raises its bare ``TypeError``.
        pytest.param(serializers.CharField(), id="field-instance"),
    ],
)
@pytest.mark.usefixtures("_restore_converter_registry")
def test_register_converter_rejects_non_field_class(
    field_class: object,
) -> None:
    """``field_class`` must be a ``serializers.Field`` subclass."""
    with pytest.raises(ConfigurationError, match=r"must be a serializers\.Field subclass"):
        register_serializer_field_converter(
            # basedpyright: each non-class field_class is the hostile input under test;
            # register_serializer_field_converter types the parameter as type[object]
            field_class,  # pyright: ignore[reportArgumentType]
            lambda field: SerializerFieldConversion(annotation=str, required=field.required),
        )


@pytest.mark.usefixtures("_restore_converter_registry")
def test_register_converter_rejects_non_callable() -> None:
    """``converter`` must be callable."""
    with pytest.raises(ConfigurationError, match=r"must be a callable\(field\)"):
        # basedpyright: the non-callable converter is the hostile input under test;
        # register_serializer_field_converter types the parameter as SerializerFieldConverter
        register_serializer_field_converter(_CustomHexField, "not-a-callable")  # pyright: ignore[reportArgumentType]


# ---------------------------------------------------------------------------
# Serializer-only ChoiceField -> generated enum
# ---------------------------------------------------------------------------


def test_serializer_only_choicefield_becomes_enum() -> None:
    """A serializer-only ``ChoiceField`` resolves to a generated GraphQL enum (schema precision)."""

    class ChoiceSer(serializers.Serializer[object]):
        color = serializers.ChoiceField(choices=[("r", "Red"), ("g", "Green")])

    field = bound_fields(ChoiceSer())["color"]
    _attr, annotation, spec = resolve_serializer_field(field, None, "X")
    assert spec.kind == SCALAR
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert set(_enum_members(annotation).values()) == {"r", "g"}


def test_serializer_only_multiple_choicefield_becomes_list_enum() -> None:
    """A serializer-only ``MultipleChoiceField`` resolves to ``list[<enum>]``."""

    class MultiSer(serializers.Serializer[object]):
        tags = serializers.MultipleChoiceField(choices=[("a", "A"), ("b", "B")])

    field = bound_fields(MultiSer())["tags"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    assert get_origin(annotation) is list
    (inner,) = type_args(annotation)
    assert isinstance(inner, type)
    assert issubclass(inner, Enum)
    assert set(_enum_members(inner).values()) == {"a", "b"}


def test_serializer_only_multiple_choicefield_allow_blank_enum_has_blank_member() -> None:
    """``MultipleChoiceField(allow_blank=True)`` admits ``""`` per element, so its enum carries ``BLANK``."""

    class MultiSer(serializers.Serializer[object]):
        tags = serializers.MultipleChoiceField(choices=[("a", "A")], allow_blank=True)

    field = bound_fields(MultiSer())["tags"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    (inner,) = type_args(annotation)
    assert _enum_members(inner) == {"BLANK": "", "a": "a"}


def test_listfield_choice_child_allow_null_makes_the_enum_element_nullable() -> None:
    """A choice child with ``allow_null=True`` admits ``None`` per element: ``list[<enum> | None]``."""

    class ListSer(serializers.Serializer[object]):
        tags = serializers.ListField(
            child=serializers.ChoiceField(choices=[("a", "A")], allow_null=True),
        )

    field = bound_fields(ListSer())["tags"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    (element,) = type_args(annotation)
    inner, none_type = type_args(element)
    assert none_type is type(None)
    assert isinstance(inner, type)
    assert issubclass(inner, Enum)
    assert set(_enum_members(inner).values()) == {"a"}


def test_listfield_multiple_choice_child_stays_list_of_list_str() -> None:
    """A ``MultipleChoiceField`` child admits a list per element, so no enum is generated for it."""

    class ListSer(serializers.Serializer[object]):
        groups = serializers.ListField(
            child=serializers.MultipleChoiceField(choices=[("a", "A"), ("b", "B")]),
        )

    field = bound_fields(ListSer())["groups"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    assert annotation == list[list[str]]


def test_listfield_filepath_child_stays_list_str(tmp_path: Path) -> None:
    """A ``FilePathField`` child's choices are filesystem-dynamic, so the list stays ``list[str]``."""

    class ListSer(serializers.Serializer[object]):
        paths = serializers.ListField(child=serializers.FilePathField(path=str(tmp_path)))

    field = bound_fields(ListSer())["paths"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    assert annotation == list[str]


def test_declared_choicefield_allow_blank_over_model_column_enum_has_blank_member() -> None:
    """A declared ``ChoiceField(allow_blank=True)`` over a plain column emits its enum with ``BLANK``."""

    class DeclaredSer(ModelSerializerBase[library_models.Shelf]):
        topic = serializers.ChoiceField(choices=[("x", "X")], allow_blank=True)

        class Meta:
            model = library_models.Shelf
            fields = ("topic",)

    field = bound_fields(DeclaredSer())["topic"]
    _attr, annotation, _spec = resolve_serializer_field(field, library_models.Shelf, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert _enum_members(annotation) == {"BLANK": "", "x": "x"}


def _value_refusal(
    serializer_name: str,
    field_name: str,
    missing: str,
    column: str,
    remedy: str,
) -> str:
    them = "them" if ", " in missing else "it"
    return (
        f"Serializer {serializer_name} field {field_name!r} admits {missing} over the choice "
        f"column {column}, which does not list {them}. {remedy}"
    )


_BLANK_COLUMN_REMEDY = (
    "Set blank=True on the column, or drop allow_blank from the serializer field."
)


def test_declared_choice_allow_blank_over_strict_choice_column_refused() -> None:
    """``allow_blank=True`` over a ``blank=False`` choice column would write an unreadable ``""``."""

    class BlankStatusSer(ModelSerializerBase[library_models.Book]):
        circulation_status = serializers.ChoiceField(
            choices=[("available", "Available")],
            allow_blank=True,
        )

        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)

    field = bound_fields(BlankStatusSer())["circulation_status"]
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, library_models.Book, "X")
    assert str(exc_info.value) == _value_refusal(
        "BlankStatusSer",
        "circulation_status",
        "''",
        "Book.circulation_status",
        _BLANK_COLUMN_REMEDY,
    )


def test_source_mapped_choice_allow_blank_over_strict_choice_column_refused() -> None:
    """The column is resolved through ``source``; the message names the declared field."""

    class RenamedStatusSer(ModelSerializerBase[library_models.Book]):
        status = serializers.ChoiceField(
            choices=[("available", "Available")],
            allow_blank=True,
            source="circulation_status",
        )

        class Meta:
            model = library_models.Book
            fields = ("status",)

    field = bound_fields(RenamedStatusSer())["status"]
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, library_models.Book, "X")
    assert str(exc_info.value) == _value_refusal(
        "RenamedStatusSer",
        "status",
        "''",
        "Book.circulation_status",
        _BLANK_COLUMN_REMEDY,
    )


def test_extra_kwargs_allow_blank_over_strict_choice_column_refused() -> None:
    """An auto-generated choice field given ``allow_blank`` by ``extra_kwargs`` is refused too."""

    class ExtraBlankSer(ModelSerializerBase[library_models.Book]):
        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)
            extra_kwargs = {"circulation_status": {"allow_blank": True}}

    field = bound_fields(ExtraBlankSer())["circulation_status"]
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, library_models.Book, "X")
    assert str(exc_info.value) == _value_refusal(
        "ExtraBlankSer",
        "circulation_status",
        "''",
        "Book.circulation_status",
        _BLANK_COLUMN_REMEDY,
    )


@pytest.mark.parametrize(
    (
        "declared",
        "allow_blank",
        "missing",
        "remedy",
    ),
    [
        (
            [("", "-"), ("available", "Available")],
            False,
            "''",
            "Set blank=True on the column, or remove '' from the serializer field's choices.",
        ),
        (
            [("", "-"), ("available", "Available")],
            True,
            "''",
            (
                "Set blank=True on the column, or remove '' from the serializer field's choices and "
                "drop allow_blank from the serializer field."
            ),
        ),
        (
            [("available", "Available"), ("zz", "Z")],
            False,
            "'zz'",
            "Remove 'zz' from the serializer field's choices.",
        ),
        (
            [("zz", "Z"), ("available", "Available")],
            True,
            "'zz', ''",
            (
                "Remove 'zz' from the serializer field's choices and drop allow_blank from the "
                "serializer field."
            ),
        ),
    ],
    ids=[
        "declared-empty",
        "declared-empty-and-allow-blank",
        "unknown-value",
        "unknown-and-blank",
    ],
)
def test_declared_choice_value_missing_from_column_enum_refused(
    declared: list[tuple[str, str]],
    *,
    allow_blank: bool,
    missing: str,
    remedy: str,
) -> None:
    """Every value the serializer admits must be a member of the column's read enum."""

    class ValueSer(ModelSerializerBase[library_models.Book]):
        circulation_status = serializers.ChoiceField(choices=declared, allow_blank=allow_blank)

        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)

    field = bound_fields(ValueSer())["circulation_status"]
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, library_models.Book, "X")
    assert str(exc_info.value) == _value_refusal(
        "ValueSer",
        "circulation_status",
        missing,
        "Book.circulation_status",
        remedy,
    )


def _integer_choice_column(*, blank: bool = False, null: bool = False) -> _Int:
    """An integer choice column bound to a real model (only ``__name__`` is read)."""
    column: _Int = with_null(
        models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=blank),
        null,
    )
    column.set_attributes_from_name("rank")
    column.model = product_models.Category
    return column


def test_allow_blank_over_blank_integer_choice_column_refused_without_blank_remedy() -> None:
    """An integer column never stores ``""``, so ``blank=True`` is no remedy: only the field is."""

    class RankSer(serializers.Serializer[object]):
        rank = serializers.ChoiceField(choices=[(1, "One")], allow_blank=True)

    column = _integer_choice_column(blank=True, null=True)
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._reject_choice_values_the_column_does_not_list(
            bound_fields(RankSer())["rank"],
            column,
        )
    assert str(exc_info.value) == _value_refusal(
        "RankSer",
        "rank",
        "''",
        "Category.rank",
        "Drop allow_blank from the serializer field.",
    )


def test_choice_values_compared_as_the_column_reads_them_back() -> None:
    """A declared ``"1"`` over an integer column is stored and read back as ``1``: accepted."""

    class RankSer(serializers.Serializer[object]):
        rank = serializers.ChoiceField(choices=[("1", "One"), (2, "Two")])

    serializer_converter._reject_choice_values_the_column_does_not_list(
        bound_fields(RankSer())["rank"],
        _integer_choice_column(),
    )


def test_integer_choices_column_accepts_its_own_choices() -> None:
    """An ``IntegerChoices`` column with a field declaring the same choices is accepted."""

    class Rank(models.IntegerChoices):
        LOW = 1, "Low"
        HIGH = 2, "High"

    class RankSer(serializers.Serializer[object]):
        rank = serializers.ChoiceField(choices=Rank.choices)

    column: _Int = models.IntegerField(choices=Rank.choices)
    column.set_attributes_from_name("rank")
    column.model = product_models.Category
    serializer_converter._reject_choice_values_the_column_does_not_list(
        bound_fields(RankSer())["rank"],
        column,
    )


def test_declared_choice_allow_blank_over_blank_choice_column_accepted() -> None:
    """Over a ``blank=True`` choice column both the input enum and the read enum carry ``BLANK``."""

    class ConditionSer(ModelSerializerBase[library_models.Shelf]):
        condition = serializers.ChoiceField(
            choices=library_models.Shelf.Condition.choices,
            allow_blank=True,
        )

        class Meta:
            model = library_models.Shelf
            fields = ("condition",)

    field = bound_fields(ConditionSer())["condition"]
    _attr, annotation, _spec = resolve_serializer_field(field, library_models.Shelf, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    read_enum = convert_choices_to_enum(
        concrete_field(library_models.Shelf, "condition"),
        "ShelfReadType",
    )
    assert _enum_members(annotation)["BLANK"] == ""
    assert _enum_members(read_enum)["BLANK"] == ""


def test_declared_choice_allow_blank_over_strict_non_choice_column_accepted() -> None:
    """A column without ``choices`` reads as ``String``, which carries ``""``: not refused.

    ``Book.title`` is ``blank=False``, so only the column's lack of ``choices`` keeps the
    declared field out of the refusal.
    """

    class TitleChoiceSer(ModelSerializerBase[library_models.Book]):
        title = serializers.ChoiceField(choices=[("dune", "Dune")], allow_blank=True)

        class Meta:
            model = library_models.Book
            fields = ("title",)

    field = bound_fields(TitleChoiceSer())["title"]
    _attr, annotation, _spec = resolve_serializer_field(field, library_models.Book, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert _enum_members(annotation) == {"BLANK": "", "dune": "dune"}


def test_serializer_only_choice_allow_blank_on_model_serializer_accepted() -> None:
    """A choice field with no backing column keeps the ``BLANK`` member ``allow_blank`` adds."""

    class ExtraChoiceSer(ModelSerializerBase[library_models.Book]):
        mood = serializers.ChoiceField(choices=[("calm", "Calm")], allow_blank=True)

        class Meta:
            model = library_models.Book
            fields = ("mood",)

    field = bound_fields(ExtraChoiceSer())["mood"]
    _attr, annotation, _spec = resolve_serializer_field(field, library_models.Book, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert _enum_members(annotation) == {"BLANK": "", "calm": "calm"}


class _Condition(models.TextChoices):
    __empty__ = "Unassessed"
    GOOD = "good", "Good"
    WORN = "worn", "Worn"


def test_auto_model_serializer_over_empty_label_column_builds_the_read_enum() -> None:
    """An auto ``ModelSerializer`` field over an ``__empty__`` column builds; ``None`` is no member.

    DRF copies the column's ``(None, "Unassessed")`` pair into the field's choices; the subset
    check leaves ``None`` to ``allow_null`` (the column's read enum has no member for it), so the
    field resolves to the column's read enum instead of being refused.
    """

    class AutoConditionSer(ModelSerializerBase[library_models.Shelf]):
        class Meta:
            model = library_models.Shelf
            fields = ("condition",)

    field = bound_fields(AutoConditionSer())["condition"]
    assert isinstance(field, serializers.ChoiceField)
    assert None in dict_of(read_attr(field, "choices"))
    _attr, annotation, _spec = resolve_serializer_field(field, library_models.Shelf, "X")
    read_enum = convert_choices_to_enum(
        concrete_field(library_models.Shelf, "condition"),
        "ShelfReadType",
    )
    assert annotation is read_enum
    assert [member.name for member in read_enum] == [
        "BLANK",
        "good",
        "worn",
        "damaged",
    ]


def _mood_field(*, allow_null: bool) -> DRFField:
    """A serializer-only ``ChoiceField`` over the ``__empty__`` choices of ``_Condition``."""

    class MoodSer(serializers.Serializer[object]):
        mood = serializers.ChoiceField(choices=_Condition.choices, allow_null=allow_null)

    return bound_fields(MoodSer())["mood"]


def test_serializer_only_choice_over_empty_label_choices_gets_no_none_member() -> None:
    """A serializer-only ``ChoiceField`` over ``__empty__`` choices publishes no ``_None`` member.

    ``None`` is the empty option's label, not a choice: the field refuses it with DRF's own
    ``null`` error before the choices are read.
    """
    field = _mood_field(allow_null=False)
    _attr, annotation, _spec = resolve_serializer_field(field, None, "EmptyLabelX")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert _enum_members(annotation) == {"good": "good", "worn": "worn"}

    with pytest.raises(serializers.ValidationError) as excinfo:
        field.run_validation(None)

    assert excinfo.type is serializers.ValidationError
    assert excinfo.value.get_codes() == ["null"]
    assert excinfo.value.detail == [field.error_messages["null"]]


def test_a_nullable_serializer_only_choice_over_empty_label_choices_gets_no_none_member() -> None:
    """``allow_null`` makes the field take ``None`` and still publishes no ``_None`` member.

    ``allow_null`` decides whether the field takes the empty option's ``None`` label before the
    choices are read, so the enum is the same as on the strict field.
    """
    field = _mood_field(allow_null=True)
    _attr, annotation, _spec = resolve_serializer_field(field, None, "EmptyLabelX")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert _enum_members(annotation) == {"good": "good", "worn": "worn"}
    assert field.run_validation(None) is None


def test_serializer_only_multiple_choice_over_empty_label_choices_keeps_a_non_null_element() -> (
    None
):
    """A serializer-only ``MultipleChoiceField`` element enum carries no ``_None`` member.

    The element stays non-null: ``allow_null`` on the field nulls the whole list, never an
    element.
    """

    class TagsSer(serializers.Serializer[object]):
        tags = serializers.MultipleChoiceField(choices=_Condition.choices)

    field = bound_fields(TagsSer())["tags"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "EmptyLabelTagsX")
    assert get_origin(annotation) is list
    (inner,) = type_args(annotation)
    assert _enum_members(inner) == {"good": "good", "worn": "worn"}


def _multiple_choice_refusal(
    serializer_name: str,
    field_name: str,
    field_kind: str = "MultipleChoiceField",
) -> str:
    return (
        f"Serializer {serializer_name} field {field_name!r} is a {field_kind} over the "
        "single-value choice column Book.circulation_status: it writes a list, which is not one "
        "of the column's choices. Declare a ChoiceField to write one value, or store many values "
        "in an ArrayField column whose base_field declares the choices."
    )


def _declared_multiple_choice_ser() -> tuple[type[ModelSerializerBase[library_models.Book]], str]:
    class MultiStatusSer(ModelSerializerBase[library_models.Book]):
        circulation_status = serializers.MultipleChoiceField(
            choices=library_models.Book.CirculationStatus.choices,
        )

        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)

    return MultiStatusSer, "circulation_status"


def _source_mapped_multiple_choice_ser() -> tuple[
    type[ModelSerializerBase[library_models.Book]],
    str,
]:
    class MultiStatusSer(ModelSerializerBase[library_models.Book]):
        statuses = serializers.MultipleChoiceField(
            choices=library_models.Book.CirculationStatus.choices,
            source="circulation_status",
        )

        class Meta:
            model = library_models.Book
            fields = ("statuses",)

    return MultiStatusSer, "statuses"


def _generated_multiple_choice_ser() -> tuple[type[ModelSerializerBase[library_models.Book]], str]:
    class MultiStatusSer(ModelSerializerBase[library_models.Book]):
        serializer_choice_field = serializers.MultipleChoiceField

        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)

    return MultiStatusSer, "circulation_status"


def _listfield_choice_child_ser() -> tuple[type[ModelSerializerBase[library_models.Book]], str]:
    class MultiStatusSer(ModelSerializerBase[library_models.Book]):
        circulation_status = serializers.ListField(
            child=serializers.ChoiceField(choices=library_models.Book.CirculationStatus.choices),
        )

        class Meta:
            model = library_models.Book
            fields = ("circulation_status",)

    return MultiStatusSer, "circulation_status"


@pytest.mark.parametrize(
    "make_serializer",
    [
        _declared_multiple_choice_ser,
        _source_mapped_multiple_choice_ser,
        _generated_multiple_choice_ser,
        _listfield_choice_child_ser,
    ],
    ids=[
        "declared",
        "source-mapped",
        "serializer-choice-field",
        "listfield-choice-child",
    ],
)
def test_multiple_choice_over_single_value_choice_column_refused(
    make_serializer: Callable[
        [],
        tuple[type[serializers.ModelSerializer[library_models.Book]], str],
    ],
) -> None:
    """A list-of-choices field stores its list as one value no member of the column's enum reads.

    Every choice it declares is a column choice, so only the list shape is refused; a
    ``ListField`` with a choice child is refused the same way as a ``MultipleChoiceField``.
    """
    serializer_cls, field_name = make_serializer()
    field = bound_fields(serializer_cls())[field_name]
    assert isinstance(field, (serializers.MultipleChoiceField, serializers.ListField))
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, library_models.Book, "X")
    assert str(exc_info.value) == _multiple_choice_refusal(
        "MultiStatusSer",
        field_name,
        type(field).__name__,
    )


def _multiple_choice_field(choices: list[tuple[str, str]]) -> serializers.MultipleChoiceField:
    return serializers.MultipleChoiceField(choices=choices)


def _list_of_choices_field(choices: list[tuple[str, str]]) -> serializers.ListField:
    return serializers.ListField(child=serializers.ChoiceField(choices=choices))


@pytest.mark.parametrize(
    "make_field",
    [_multiple_choice_field, _list_of_choices_field],
    ids=["multiple-choice", "listfield-choice-child"],
)
@pytest.mark.parametrize(
    ("model", "column_name"),
    [(library_models.Book, "title"), (scalar_models.ScalarSpecimen, "payload")],
    ids=["text-column", "json-column"],
)
def test_multiple_choice_over_column_without_choices_accepted(
    model: type[models.Model],
    column_name: str,
    make_field: Callable[[list[tuple[str, str]]], DRFField],
) -> None:
    """A column without ``choices`` has no read enum to hold the list to: the field is accepted.

    A declared list-of-choices field keeps its generated enum over it, whether it is a
    ``MultipleChoiceField`` or a ``ListField`` whose child is a ``ChoiceField``.
    """
    meta = type("Meta", (), {"model": model, "fields": (column_name,)})
    multi_field = make_field([("a", "A"), ("b", "B")])
    serializer_cls = type(
        "ListColumnSer",
        (serializers.ModelSerializer,),
        {column_name: multi_field, "Meta": meta},
    )
    field = bound_fields(serializer_cls())[column_name]
    _attr, annotation, _spec = resolve_serializer_field(field, model, "X")
    assert get_origin(annotation) is list
    (inner,) = type_args(annotation)
    assert set(_enum_members(inner).values()) == {"a", "b"}


def _array_choice_column(
    monkeypatch: pytest.MonkeyPatch,
    *,
    blank: bool = False,
) -> FakeArrayField:
    """A ``tags`` array column whose ``base_field`` declares ``a`` / ``b``."""
    patch_array_field(monkeypatch)
    element: _Char = models.CharField(max_length=5, choices=[("a", "A"), ("b", "B")], blank=blank)
    column = FakeArrayField(element)
    for field in (column, element):
        field.set_attributes_from_name("tags")
        field.model = product_models.Category
    return column


def _multi_tags_field(**kwargs: object) -> DRFField:
    class TagsSer(serializers.Serializer[object]):
        tags = call_forwarded(serializers.MultipleChoiceField, (), kwargs)

    return bound_fields(TagsSer())["tags"]


def _list_choice_tags_field(**kwargs: object) -> DRFField:
    class TagsSer(serializers.Serializer[object]):
        tags = serializers.ListField(child=call_forwarded(serializers.ChoiceField, (), kwargs))

    return bound_fields(TagsSer())["tags"]


@pytest.mark.parametrize(
    "make_field",
    [_multi_tags_field, _list_choice_tags_field],
    ids=["multiple-choice", "listfield-choice-child"],
)
def test_multiple_choice_over_array_choice_column_accepted(
    monkeypatch: pytest.MonkeyPatch,
    make_field: Callable[..., DRFField],
) -> None:
    """Each element is stored through ``base_field``, whose enum carries every declared choice."""
    column = _array_choice_column(monkeypatch)
    field = make_field(choices=[("a", "A"), ("b", "B")])
    annotation = serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert get_origin(annotation) is list
    (inner,) = type_args(annotation)
    assert set(_enum_members(inner).values()) == {"a", "b"}


def test_listfield_choice_child_element_missing_from_array_base_enum_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A choice child's values are checked against the ``base_field`` like a ``MultipleChoiceField``'s."""
    column = _array_choice_column(monkeypatch)
    field = _list_choice_tags_field(choices=[("a", "A")], allow_blank=True)
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert str(exc_info.value) == _value_refusal(
        "TagsSer",
        "tags",
        "''",
        "Category.tags",
        _BLANK_COLUMN_REMEDY,
    )


@pytest.mark.parametrize(
    ("kwargs", "missing", "remedy"),
    [
        (
            {"choices": [("a", "A"), ("zz", "Z")]},
            "'zz'",
            "Remove 'zz' from the serializer field's choices.",
        ),
        ({"choices": [("a", "A")], "allow_blank": True}, "''", _BLANK_COLUMN_REMEDY),
    ],
    ids=["unknown-element", "blank-element"],
)
def test_multiple_choice_element_missing_from_array_base_enum_refused(
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, object],
    missing: str,
    remedy: str,
) -> None:
    """An element value the ``base_field``'s read enum lacks is refused, named on the column."""
    column = _array_choice_column(monkeypatch)
    field = _multi_tags_field(**kwargs)
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert str(exc_info.value) == _value_refusal(
        "TagsSer",
        "tags",
        missing,
        "Category.tags",
        remedy,
    )


def test_multiple_choice_blank_element_over_blank_array_base_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``blank=True`` ``base_field`` reads ``""`` as ``BLANK``, so ``allow_blank`` is accepted."""
    column = _array_choice_column(monkeypatch, blank=True)
    field = _multi_tags_field(choices=[("a", "A")], allow_blank=True)
    annotation = serializer_converter._model_backed_scalar_annotation(field, column, "X")
    (inner,) = type_args(annotation)
    assert _enum_members(inner) == {"BLANK": "", "a": "a"}


def test_multiple_choice_over_empty_label_array_base_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ``__empty__`` ``base_field``'s ``(None, label)`` pair is no element value: accepted.

    The field's choices carry ``None`` from ``Choices.__empty__``; the element check leaves it to
    ``allow_null``, and the element enum has no ``_None`` member.
    """
    patch_array_field(monkeypatch)
    element: _Char = models.CharField(max_length=5, choices=_Condition.choices)
    column = FakeArrayField(element)
    for model_field in (column, element):
        model_field.set_attributes_from_name("tags")
        model_field.model = product_models.Category
    field = _multi_tags_field(choices=_Condition.choices)
    annotation = serializer_converter._model_backed_scalar_annotation(field, column, "X")
    (inner,) = type_args(annotation)
    assert _enum_members(inner) == {"good": "good", "worn": "worn"}


_GROUPED_CHOICES = [("Fiction", [("a", "A"), ("b", "B")]), ("Other", [("c", "C")])]


def _grouped_choice_model() -> type[models.Model]:
    """A fresh model whose ``status`` column declares Django's grouped-choices form."""

    class GroupedShelf(models.Model):
        status: _Char = models.CharField(max_length=8, choices=_GROUPED_CHOICES)

        class Meta:
            app_label = "test_rest_framework_grouped_choices"

    return GroupedShelf


def _grouped_status_field(
    model: type[models.Model],
    choices: list[tuple[str, str]],
    *,
    allow_blank: bool = False,
) -> DRFField:
    """Bind a declared ``status`` serializer field over ``model``'s grouped column."""
    meta = type("Meta", (), {"model": model, "fields": ("status",)})
    status = serializers.ChoiceField(choices=choices, allow_blank=allow_blank)
    serializer_cls = type(
        "GroupedSer",
        (serializers.ModelSerializer,),
        {"status": status, "Meta": meta},
    )
    return bound_fields(serializer_cls())["status"]


@pytest.mark.parametrize(
    "declared",
    [[("a", "A"), ("b", "B")], [("c", "C"), ("a", "A")]],
    ids=["one-group", "across-groups"],
)
def test_declared_flat_choice_over_grouped_column_accepted(
    declared: list[tuple[str, str]],
) -> None:
    """A declared flat ``ChoiceField`` is checked against the column's flattened values.

    The column lists ``a`` / ``b`` / ``c`` (Django's ``flatchoices``), so a field declaring a
    subset is accepted and keeps the serializer-only enum from its declared choices; the
    grouped form's lack of a read enum does not reach it.
    """
    model = _grouped_choice_model()
    field = _grouped_status_field(model, declared)
    _attr, annotation, _spec = resolve_serializer_field(field, model, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert list(_enum_members(annotation).values()) == [value for value, _label in declared]
    assert registry.get_enum(model, "status") is None


@pytest.mark.parametrize(
    (
        "choices",
        "allow_blank",
        "missing",
        "remedy",
    ),
    [
        (
            [("a", "A"), ("zzz", "Z")],
            False,
            "'zzz'",
            "Remove 'zzz' from the serializer field's choices.",
        ),
        (
            [("a", "A")],
            True,
            "''",
            _BLANK_COLUMN_REMEDY,
        ),
    ],
    ids=["unlisted-value", "blank-over-strict"],
)
def test_declared_choice_over_grouped_column_value_the_column_does_not_list_refused(
    choices: list[tuple[str, str]],
    *,
    allow_blank: bool,
    missing: str,
    remedy: str,
) -> None:
    """A value outside the grouped column's flattened values is refused with the column fact."""
    model = _grouped_choice_model()
    field = _grouped_status_field(model, choices, allow_blank=allow_blank)
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, model, "X")
    assert str(exc_info.value) == _value_refusal(
        "GroupedSer",
        "status",
        missing,
        "GroupedShelf.status",
        remedy,
    )


def _grouped_read_enum_refusal(
    serializer_name: str,
    field_name: str,
    column: str,
    *,
    declared: str = "ChoiceField",
) -> str:
    return (
        f"Serializer {serializer_name} field {field_name!r} takes the read enum of the choice "
        "column "
        f"{column}, which uses Django's grouped-choices form (nested tuples for option groups). "
        "Only the flat (value, label) form has a read enum; flatten the choices source, split "
        f"into separate fields, or declare a flat {declared} on the serializer."
    )


def _generated_grouped_ser(model: type[models.Model]) -> DRFField:
    meta = type("Meta", (), {"model": model, "fields": ("status",)})
    serializer_cls = type("GeneratedSer", (serializers.ModelSerializer,), {"Meta": meta})
    return bound_fields(serializer_cls())["status"]


def _declared_char_grouped_ser(model: type[models.Model]) -> DRFField:
    meta = type("Meta", (), {"model": model, "fields": ("status",)})
    serializer_cls = type(
        "DeclaredCharSer",
        (serializers.ModelSerializer,),
        {"status": serializers.CharField(), "Meta": meta},
    )
    return bound_fields(serializer_cls())["status"]


@pytest.mark.parametrize(
    ("make_field", "serializer_name"),
    [(_generated_grouped_ser, "GeneratedSer"), (_declared_char_grouped_ser, "DeclaredCharSer")],
    ids=["generated-choice", "declared-char"],
)
def test_field_taking_the_read_enum_of_a_grouped_column_refused(
    make_field: Callable[[type[models.Model]], DRFField],
    serializer_name: str,
) -> None:
    """A field whose input type is the column's read enum is refused: a grouped column has none.

    The auto-generated ``ChoiceField`` carries DRF's flattened choices, which the column lists,
    so the value check passes and the read-enum refusal names the serializer-side remedy.
    """
    model = _grouped_choice_model()
    field = make_field(model)
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_serializer_field(field, model, "X")
    assert str(exc_info.value) == _grouped_read_enum_refusal(
        serializer_name,
        "status",
        "GroupedShelf.status",
    )


def _grouped_array_choice_column(monkeypatch: pytest.MonkeyPatch) -> FakeArrayField:
    """A ``tags`` array column whose ``base_field`` declares the grouped choices."""
    patch_array_field(monkeypatch)
    element: _Char = models.CharField(max_length=8, choices=_GROUPED_CHOICES)
    column = FakeArrayField(element)
    for model_field in (column, element):
        model_field.set_attributes_from_name("tags")
        model_field.model = product_models.Category
    return column


@pytest.mark.parametrize(
    "make_field",
    [_multi_tags_field, _list_choice_tags_field],
    ids=["multiple-choice", "listfield-choice-child"],
)
def test_multiple_choice_over_grouped_array_base_accepted(
    monkeypatch: pytest.MonkeyPatch,
    make_field: Callable[..., DRFField],
) -> None:
    """Each element is checked against the grouped ``base_field``'s flattened values."""
    column = _grouped_array_choice_column(monkeypatch)
    field = make_field(choices=[("a", "A")])
    annotation = serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert get_origin(annotation) is list
    (inner,) = type_args(annotation)
    assert list(_enum_members(inner).values()) == ["a"]


@pytest.mark.parametrize(
    "make_field",
    [_multi_tags_field, _list_choice_tags_field],
    ids=["multiple-choice", "listfield-choice-child"],
)
def test_multiple_choice_element_the_grouped_array_base_does_not_list_refused(
    monkeypatch: pytest.MonkeyPatch,
    make_field: Callable[..., DRFField],
) -> None:
    """An element value outside the grouped ``base_field``'s flattened values is refused."""
    column = _grouped_array_choice_column(monkeypatch)
    field = make_field(choices=[("zzz", "Z")])
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert str(exc_info.value) == _value_refusal(
        "TagsSer",
        "tags",
        "'zzz'",
        "Category.tags",
        "Remove 'zzz' from the serializer field's choices.",
    )


@pytest.mark.parametrize(
    "declared_field",
    [serializers.ListField(child=serializers.CharField()), serializers.CharField()],
    ids=["listfield-char-child", "char"],
)
def test_field_over_grouped_array_base_refused(
    monkeypatch: pytest.MonkeyPatch,
    declared_field: DRFField,
) -> None:
    """A field over the array that is no list of choices would take the grouped read enum.

    The remedy names the list-of-choices fields, which write the list the array stores: a
    ``ChoiceField`` writes one value.
    """
    column = _grouped_array_choice_column(monkeypatch)
    serializer_cls = type("ListTagsSer", (serializers.Serializer,), {"tags": declared_field})
    field = bound_fields(serializer_cls())["tags"]
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert str(exc_info.value) == _grouped_read_enum_refusal(
        "ListTagsSer",
        "tags",
        "Category.tags",
        declared="MultipleChoiceField or ListField(child=ChoiceField)",
    )


def test_generated_list_of_choices_over_grouped_array_base_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``ListField(child=ChoiceField)`` DRF generates over the array is refused.

    Its child carries the ``base_field``'s flattened choices, so the per-element value check
    passes; as a generated field it takes the grouped read enum, and the remedy names the
    declared list-of-choices fields.
    """
    column = _grouped_array_choice_column(monkeypatch)

    class GeneratedTagsSer(serializers.Serializer[object]):
        @override
        def get_fields(self) -> dict[str, DRFField]:
            child = serializers.ChoiceField(choices=_GROUPED_CHOICES)
            return {"tags": serializers.ListField(child=child)}

    field = bound_fields(GeneratedTagsSer())["tags"]
    with pytest.raises(ConfigurationError) as exc_info:
        serializer_converter._model_backed_scalar_annotation(field, column, "X")
    assert str(exc_info.value) == _grouped_read_enum_refusal(
        "GeneratedTagsSer",
        "tags",
        "Category.tags",
        declared="MultipleChoiceField or ListField(child=ChoiceField)",
    )


def test_serializer_only_filepathfield_stays_str_not_enum() -> None:
    """A ``FilePathField`` (a ``ChoiceField`` subclass with DYNAMIC choices) stays ``str``, never an enum."""

    class PathSer(serializers.Serializer[object]):
        p = serializers.FilePathField(path=tempfile.gettempdir())

    field = bound_fields(PathSer())["p"]
    _attr, annotation, _spec = resolve_serializer_field(field, None, "X")
    assert annotation is str


def test_serializer_only_choice_enum_dedupes_by_name() -> None:
    """Two resolves of the same serializer-only choice field share ONE enum object (dedupe)."""

    def _resolve() -> object:
        class ChoiceSer(serializers.Serializer[object]):
            color = serializers.ChoiceField(choices=[("r", "Red"), ("g", "Green")])

        return resolve_serializer_field(bound_fields(ChoiceSer())["color"], None, "X")[1]

    assert _resolve() is _resolve()


def test_serializer_only_choice_enum_name_collision_with_diverging_members_raises() -> None:
    """Reusing an enum NAME with a DIFFERENT member set fails loud (no silent reuse)."""

    class SerA(serializers.Serializer[object]):
        color = serializers.ChoiceField(choices=[("r", "Red")])

    class SerB(serializers.Serializer[object]):
        color = serializers.ChoiceField(choices=[("b", "Blue")])

    resolve_serializer_field(bound_fields(SerA())["color"], None, "X")
    with pytest.raises(ConfigurationError, match="two different member sets"):
        resolve_serializer_field(bound_fields(SerB())["color"], None, "X")


# ---------------------------------------------------------------------------
# Model-backed type-override conflict policy
# ---------------------------------------------------------------------------


def test_consumer_declared_scalar_disagreeing_with_column_raises() -> None:
    """A consumer-declared field whose scalar disagrees with the model column fails loud."""
    register_products_types()

    class MismatchSer(ModelSerializerBase[product_models.Item]):
        name = serializers.IntegerField()  # column is TextField -> str; declared int -> disagree.

        class Meta:
            model = product_models.Item
            fields = ("name",)

    field = bound_fields(MismatchSer())["name"]
    with pytest.raises(ConfigurationError, match="disagrees with the backing model column"):
        resolve_serializer_field(field, product_models.Item, "X")


def test_consumer_declared_list_field_over_json_column_names_both_scalars() -> None:
    """The conflict diagnostic names a ``list[...]`` scalar by its origin class, byte for byte."""

    class ListOverJsonSer(serializers.ModelSerializer[ScalarSpecimen]):
        payload = serializers.ListField(child=serializers.CharField())

        # basedpyright: DRF stubs declare ModelSerializer.Meta; the runtime class has none to subclass
        class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
            model = ScalarSpecimen
            fields = ("payload",)

    field = bound_fields(ListOverJsonSer())["payload"]
    with pytest.raises(ConfigurationError) as excinfo:
        resolve_serializer_field(field, ScalarSpecimen, "X")
    assert str(excinfo.value) == (
        "Serializer field 'payload' (source 'payload') declares a GraphQL scalar list that "
        "disagrees with the backing model column ScalarSpecimen.payload's scalar JSON. A "
        "consumer-declared serializer field is an explicit contract; the framework will not "
        "silently pick the model column. Align the serializer field's type with the column, "
        "declare it as a serializer-only field (no backing column), or, if it is optional, drop it "
        "via Meta.fields / Meta.exclude."
    )


def test_consumer_declared_scalar_agreeing_with_column_ok() -> None:
    """A benign rename (``CharField`` over a text column) AGREES and resolves to the model scalar."""
    register_products_types()

    class AgreeSer(ModelSerializerBase[product_models.Item]):
        display_name = serializers.CharField(source="name")

        class Meta:
            model = product_models.Item
            fields = ("display_name",)

    field = bound_fields(AgreeSer())["display_name"]
    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert spec.kind == SCALAR
    assert annotation is str


def test_unbound_model_backed_field_is_treated_as_auto_generated() -> None:
    """An unbound field has no serializer parent, so it is not treated as consumer-declared."""
    register_products_types()
    field = serializers.CharField(source="name")
    field.field_name = "name"
    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert spec.kind == SCALAR
    assert annotation is str


def test_lazy_proxy_parent_keeps_consumer_declared_classification() -> None:
    """A lazy-proxy ``parent`` still classifies the field through the wrapped serializer.

    A consumer ``bind()`` override may wrap its parent in a ``SimpleLazyObject``;
    DRF validates such a serializer fine, so the schema build must classify the
    field by the wrapped serializer's declared fields (an agreeing declared
    scalar resolves, a disagreeing one gets the agreement refusal) instead of
    reading ``_declared_fields`` off the proxy class.
    """
    register_products_types()

    class AgreeSer(ModelSerializerBase[product_models.Item]):
        name = serializers.CharField()

        class Meta:
            model = product_models.Item
            fields = ("name",)

    class DisagreeSer(ModelSerializerBase[product_models.Item]):
        name = serializers.IntegerField()

        class Meta:
            model = product_models.Item
            fields = ("name",)

    agreeing = bind_parentless(serializers.CharField(), "name")
    # The parent slot directly: a typed assignment cannot name the proxy parent a
    # consumer bind() override installs.
    object.__setattr__(agreeing, "parent", SimpleLazyObject(AgreeSer))
    assert serializer_converter._is_consumer_declared(agreeing) is True
    _attr, annotation, spec = resolve_serializer_field(agreeing, product_models.Item, "X")
    assert spec.kind == SCALAR
    assert annotation is str

    disagreeing = bind_parentless(serializers.IntegerField(), "name")
    object.__setattr__(disagreeing, "parent", SimpleLazyObject(DisagreeSer))
    assert serializer_converter._is_consumer_declared(disagreeing) is True
    with pytest.raises(ConfigurationError, match="disagrees with the backing model column"):
        resolve_serializer_field(disagreeing, product_models.Item, "X")


@pytest.mark.usefixtures("_restore_converter_registry")
def test_serializer_only_scalar_without_an_annotation_is_configuration_error() -> None:
    """A column-less scalar conversion with no annotation is refused, never published as ``Void``.

    ``annotation=None`` defers to the backing column on the model-backed
    branch; a serializer-only field has no column to defer to, so the
    converter must supply the annotation.
    """

    class CodeSer(serializers.Serializer[object]):
        code = _CustomHexField()

    register_serializer_field_converter(
        _CustomHexField,
        lambda field: SerializerFieldConversion(annotation=None, required=field.required),
    )
    field = bound_fields(CodeSer())["code"]

    with pytest.raises(ConfigurationError, match="with no annotation"):
        resolve_serializer_field(field, product_models.Item, "X")


@pytest.mark.usefixtures("_restore_converter_registry")
def test_declared_model_backed_scalar_without_an_annotation_takes_the_column_type() -> None:
    """A registered scalar converter returning no annotation defers to the column's scalar.

    The field is a scalar, so it passes the kind check; with no declared scalar to compare,
    the column's own annotation types the input.
    """
    register_products_types()
    register_serializer_field_converter(
        _CustomHexField,
        lambda field: SerializerFieldConversion(annotation=None, required=field.required),
    )
    field = bound_fields(
        _relation_field_serializer(product_models.Item, "hex", _CustomHexField(source="name"))(),
    )["hex"]

    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "X")

    assert (spec.kind, annotation) == (SCALAR, str)


def test_auto_generated_model_field_is_not_conflict_checked() -> None:
    """An AUTO-generated ModelSerializer field routes through the model converter (no conflict check)."""
    register_products_types()

    class AutoSer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name",)

    field = bound_fields(AutoSer())["name"]
    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert spec.kind == SCALAR
    assert annotation is str


# ---------------------------------------------------------------------------
# DRF field metadata -> SDL description
# ---------------------------------------------------------------------------


def test_serializer_field_description_combines_help_text_and_constraints() -> None:
    """``help_text`` heads the description; a constraint summary is appended."""
    field = bind_parentless(
        serializers.CharField(help_text="The item name.", min_length=2, max_length=20),
        "name",
    )
    description = serializer_field_description(field)
    assert description is not None
    assert description.startswith("The item name.")
    assert "min_length=2" in description
    assert "max_length=20" in description


def test_serializer_field_description_none_without_metadata() -> None:
    """A field with neither help text nor constraints yields ``None`` (no description emitted)."""
    assert serializer_field_description(bind_parentless(serializers.CharField(), "f")) is None


def test_serializer_field_description_notes_numeric_bounds_and_allow_blank() -> None:
    """Numeric bounds + ``allow_blank`` are summarized even without help text."""
    numeric = serializer_field_description(
        bind_parentless(serializers.IntegerField(min_value=0, max_value=9), "n"),
    )
    assert numeric == "Constraints: min_value=0, max_value=9."
    blank = serializer_field_description(
        bind_parentless(serializers.CharField(allow_blank=True), "b"),
    )
    assert blank == "Constraints: allow_blank=true."


def test_serializer_field_description_notes_allow_empty_false() -> None:
    """``allow_empty=False`` is included in the SDL metadata summary."""
    field = bind_parentless(
        serializers.ListField(child=serializers.CharField(), allow_empty=False),
        "tags",
    )
    assert serializer_field_description(field) == "Constraints: allow_empty=false."


def test_declared_choicefield_over_model_column_emits_serializer_enum() -> None:
    """A declared ``ChoiceField(source=<model col>, choices=...)`` emits the serializer-only enum.

    The declared choices are a schema-affecting override: even mapped (via ``source``) to a
    plain non-choice model column, the field emits the GENERATED enum from its declared choices,
    never collapsing back to the column's ``String`` scalar.
    """
    register_products_types()

    class ChoiceOverColumnSer(ModelSerializerBase[product_models.Item]):
        status = serializers.ChoiceField(source="name", choices=[("a", "A"), ("b", "B")])

        class Meta:
            model = product_models.Item
            fields = ("status",)

    field = bound_fields(ChoiceOverColumnSer())["status"]
    _attr, annotation, spec = resolve_serializer_field(field, product_models.Item, "X")
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert set(_enum_members(annotation).values()) == {"a", "b"}
    assert spec.source == "name"  # still writes through to the model column


def test_non_relation_field_over_relation_column_fails_loud() -> None:
    """A non-relation field (e.g. CharField) mapped over a relation column raises.

    The explicit mapping raises ``ConfigurationError``.
    """
    register_products_types()

    class BadRelSer(ModelSerializerBase[product_models.Item]):
        category = serializers.CharField()

        class Meta:
            model = product_models.Item
            fields = ("category",)

    field = bound_fields(BadRelSer())["category"]
    with pytest.raises(ConfigurationError, match="only PrimaryKeyRelatedField is supported"):
        resolve_serializer_field(field, product_models.Item, "BadRelInput")


def test_consumer_declared_scalar_disagreeing_with_choices_column_fails_loud() -> None:
    """A consumer-declared field whose scalar disagrees with a choices column fails loud."""
    register_products_types()

    class BookStatusSer(ModelSerializerBase[Book]):
        circulation_status = serializers.IntegerField()

        class Meta:
            model = Book
            fields = ("circulation_status",)

    field = bound_fields(BookStatusSer())["circulation_status"]
    with pytest.raises(ConfigurationError, match="disagrees with the backing model column"):
        resolve_serializer_field(field, Book, "BookStatusSerInput")


def test_list_field_with_no_child_raises_configuration_error() -> None:
    """Require an explicit typed child when converting a bare ``ListField``."""
    field = bind_parentless(serializers.ListField(), "tags")
    with pytest.raises(ConfigurationError, match="ListField with no explicit child field"):
        convert_serializer_field(field)


def test_unsupported_serializer_field_without_field_name_raises_cleanly() -> None:
    """An unmapped serializer field without field_name raises ConfigurationError without AttributeError."""

    class CustomUnsupported(serializers.Field[object, object, object, object]):
        pass

    field = CustomUnsupported()
    with pytest.raises(ConfigurationError) as exc_info:
        convert_serializer_field(field)
    assert str(exc_info.value) == (
        "Unsupported serializer field type 'CustomUnsupported' on serializer field None. "
        "convert_serializer_field has no mapping for it and no supported ancestor; register a "
        "converter for it with register_serializer_field_converter, or, if the field is "
        "optional, drop it via Meta.fields / Meta.exclude."
    )


def test_backing_model_field_nonexistent_column_returns_none() -> None:
    """A serializer field referencing a non-existent model field returns None."""

    class MissingFieldSer(ModelSerializerBase[product_models.Item]):
        extra = serializers.CharField(source="nonexistent_column")

        class Meta:
            model = product_models.Item
            fields = ("extra",)

    field = bound_fields(MissingFieldSer())["extra"]
    assert backing_model_field(product_models.Item, field) is None


def test_resolve_serializer_field_model_backed_file_field() -> None:
    """A FileField backed by a models.FileField resolves to Upload annotation and kind FILE."""

    class MediaSpecimenSer(ModelSerializerBase[MediaSpecimen]):
        class Meta:
            model = MediaSpecimen
            fields = ("attachment",)

    field = bound_fields(MediaSpecimenSer())["attachment"]
    python_attr, annotation, spec = resolve_serializer_field(
        field,
        MediaSpecimen,
        "MediaSpecimenSerInput",
    )
    assert python_attr == "attachment"
    assert annotation is Upload
    assert spec.kind == FILE
    assert spec.graphql_name == "attachment"


def test_resolve_serializer_field_column_less_file_field() -> None:
    """A FileField on a plain Serializer resolves to Upload annotation and kind FILE."""

    class PlainFileSer(serializers.Serializer[object]):
        avatar = serializers.FileField()

    field = bound_fields(PlainFileSer())["avatar"]
    python_attr, annotation, spec = resolve_serializer_field(field, None, "PlainFileInput")
    assert python_attr == "avatar"
    assert annotation is Upload
    assert spec.kind == FILE
    assert spec.graphql_name == "avatar"


def test_list_field_nullable_child_maps_to_nullable_elements() -> None:
    """A ListField whose child allows null emits a nullable-element list annotation."""
    field = bind_parentless(
        serializers.ListField(child=serializers.CharField(allow_null=True)),
        "tags",
    )
    conversion = convert_serializer_field(field)
    assert conversion.annotation == list[str | None]
    assert conversion.kind == SCALAR


def test_serializer_only_choicefield_allow_blank_enum_has_blank_member() -> None:
    """A serializer-only ``ChoiceField(allow_blank=True)`` keeps its enum, with ``BLANK`` for ``""``.

    DRF accepts the empty string alongside the declared choices, so the generated enum
    carries the ``BLANK`` member and the blank the serializer admits stays reachable.
    """

    class BlankSer(serializers.Serializer[object]):
        color = serializers.ChoiceField(
            choices=[("r", "Red"), ("g", "Green")],
            allow_blank=True,
        )

    field = bound_fields(BlankSer())["color"]
    _attr, annotation, spec = resolve_serializer_field(field, None, "X")
    assert spec.kind == SCALAR
    assert isinstance(annotation, type)
    assert issubclass(annotation, Enum)
    assert {member.name: enum_value(member) for member in annotation} == {
        "BLANK": "",
        "r": "r",
        "g": "g",
    }


def test_scalar_name_names_classes_newtypes_and_other_annotations() -> None:
    """The conflict diagnostic names a class, a ``NewType`` scalar and a builtin generic.

    A builtin generic is named by its origin; anything else falls back to the repr.
    """

    class _Nameless:
        @override
        def __repr__(self) -> str:
            return "<nameless annotation>"

    JSONLike = NewType("JSONLike", object)
    assert serializer_converter._scalar_name(int) == "int"
    assert serializer_converter._scalar_name(JSONLike) == "JSONLike"
    assert serializer_converter._scalar_name(list[int]) == "list"
    assert serializer_converter._scalar_name(_Nameless()) == "<nameless annotation>"

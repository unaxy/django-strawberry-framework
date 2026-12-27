"""Serializer-derived input tests for the generated ``<Serializer>Input`` / ``PartialInput``.

Covers ``django_strawberry_framework/rest_framework/inputs.py`` (the generation
substrate):

- ``get_serializer_for_schema`` discovery from a no-arg ``serializer_class()`` +
  ``.fields`` (a ``get_fields()`` reading a missing ``self.context`` key is a
  ``ConfigurationError`` naming the override; a kwarg-requiring constructor and any
  other ``get_fields()`` failure propagate as themselves);
- the two generated inputs: ``<Serializer>Input`` (create; requiredness from
  ``field.required``) and ``<Serializer>PartialInput`` (every field optional);
- ``read_only`` / ``HiddenField`` dropped, ``Meta.fields`` / ``Meta.exclude``
  narrowing + fail-loud, serializer ``Meta.optional_fields`` ignored, the
  ``optional_fields = "__all__"`` bare-string rejection, the empty-effective-set
  raise, the serializer-only (non-model) field included;
- the ``SerializerInputShape`` descriptor identity (distinct names for differing
  annotations, identical descriptors dedupe, two distinct descriptors on one name
  raise);
- the create-required-narrowing guard + its waiver + the per-declaration discipline;
- nullability / defaults;
- the input-attribute and writable-source collisions;
- module-global materialization.

System-under-test runs against the products ``Item`` / ``Category`` fixtures per
``AGENTS.md``, the shared ``tests._idioms`` Relay ``DjangoType`` over library ``Genre``, and
``Book.circulation_status`` as the choices column.
Consumer round-trips live in ``examples/fakeshop/test_query/test_library_api.py``
and ``examples/fakeshop/test_query/test_products_api.py`` (serializer mutations).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import MISSING, replace
from typing import TYPE_CHECKING, NewType, NoReturn

import pytest
import strawberry
from apps.library import models as library_models
from apps.library.models import Book, Genre
from apps.products import models as product_models
from django.db import models
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy
from rest_framework import serializers
from strawberry.types.base import get_object_definition
from strawberry.types.enum import StrawberryEnumDefinition
from typing_extensions import override

import django_strawberry_framework as dsf
from django_strawberry_framework import DjangoType, SerializerMutation, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import CREATE, PARTIAL
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework import inputs as serializer_inputs
from django_strawberry_framework.rest_framework import serializer_converter
from django_strawberry_framework.rest_framework.accessors import base_fields, bound_fields
from django_strawberry_framework.rest_framework.inputs import (
    SERIALIZER_INPUTS_MODULE_PATH,
    NestedSerializerConfig,
    SerializerInputShape,
    _proven_nested_configs,
    _serializer_shape_build_cache,
    build_serializer_input_class,
    clear_serializer_shape_build_cache,
    dedupe_serializer_input_shape,
    describe_serializer_input,
    get_serializer_for_schema,
    guard_create_required_serializer_fields,
    materialize_serializer_input_class,
    raise_writable_source_ownership_errors,
    require_nested_fields_mapping,
    resolve_effective_serializer_fields,
    resolve_injected_field_specs,
    resolve_optional_fields,
    runtime_validated_data_fields,
    serializer_input_type_name,
    validate_nested_config_keys,
)
from django_strawberry_framework.rest_framework.serializer_converter import (
    _SERIALIZER_CHOICE_ENUMS,
    NESTED_MULTI,
    NESTED_SINGLE,
    SerializerFieldConversion,
    register_serializer_field_converter,
)
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import convert_choices_to_enum
from django_strawberry_framework.utils._narrowing import dict_of, read_attr
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import (
    RELATION_SINGLE,
    SCALAR,
    InputFieldSpec,
    normalize_field_name_sequence,
)
from tests._idioms import (
    ModelSerializerBase,
    bind_parentless,
    canonical_order,
    concrete_field,
    definition_raises,
    field_map,
    inner_type,
    is_optional,
    make_relay_target,
    module_binding,
    register_products_types,
    scrambled,
)
from tests._relation_fixtures import RpCompositeParent

if TYPE_CHECKING:
    from typing import TypeAlias, TypeVar

    from django_strawberry_framework.rest_framework.serializer_converter import (
        DRFField,
        DRFSerializer,
    )

    _M = TypeVar("_M", bound=models.Model)
    # DRF's stubs type a related field's constructor as returning it or a ``ManyRelatedField``.
    _PkRelation: TypeAlias = (
        serializers.RelatedField[_M, _M, object] | serializers.ManyRelatedField
    )
    _SlugRelation: TypeAlias = (
        serializers.RelatedField[_M, str, str] | serializers.ManyRelatedField
    )


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _build_serializer_inputs(
    serializer_class: type[DRFSerializer],
    *,
    fields: object = None,
    exclude: object = None,
    optional_fields: object = None,
    guard_required: bool = True,
    field_map: dict[str, DRFField] | None = None,
    nested_configs: Mapping[str, NestedSerializerConfig] | None = None,
) -> tuple[type[object], SerializerInputShape, type[object], SerializerInputShape]:
    """Build ``(create_cls, create_shape, partial_cls, partial_shape)`` in isolation.

    Composes the generation primitives without a ``SerializerMutation`` declaration:
    ``fields`` / ``exclude`` / ``optional_fields`` are normalized ONCE (so a one-shot
    iterator feeds both builds), the create-required-narrowing guard runs unless
    ``guard_required`` is False, then both operation kinds are built.
    """
    normalized_fields = normalize_field_name_sequence(
        fields,
        label="fields",
        flavor="SerializerMutation",
        ordered=True,
    )
    normalized_exclude = normalize_field_name_sequence(
        exclude,
        label="exclude",
        flavor="SerializerMutation",
        ordered=False,
    )
    normalized_optional = normalize_field_name_sequence(
        optional_fields,
        label="optional_fields",
        flavor="SerializerMutation",
        ordered=False,
    )
    effective = resolve_effective_serializer_fields(
        serializer_class,
        fields=normalized_fields,
        exclude=normalized_exclude,
        field_map=field_map,
    )
    if guard_required:
        guard_create_required_serializer_fields(
            serializer_class,
            tuple(effective),
            field_map=get_serializer_for_schema(serializer_class)
            if field_map is None
            else field_map,
        )
    built: list[tuple[type[object], SerializerInputShape]] = [
        build_serializer_input_class(
            serializer_class,
            operation_kind=operation_kind,
            fields=normalized_fields,
            exclude=normalized_exclude,
            optional_fields=normalized_optional,
            field_map=field_map,
            nested_configs=nested_configs,
        )
        for operation_kind in (CREATE, PARTIAL)
    ]
    (create_cls, create_shape), (partial_cls, partial_shape) = built
    return create_cls, create_shape, partial_cls, partial_shape


def _item_serializer() -> type[ModelSerializerBase[product_models.Item]]:
    """A ``ModelSerializer`` over products ``Item`` (name + FK category + is_private)."""

    class ItemSer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category", "is_private")

    return ItemSer


# ---------------------------------------------------------------------------
# Module-path constant
# ---------------------------------------------------------------------------


def test_inputs_module_path_constant() -> None:
    """The module constant matches the actual dotted path of ``rest_framework/inputs.py``."""
    assert SERIALIZER_INPUTS_MODULE_PATH == "django_strawberry_framework.rest_framework.inputs"


# ---------------------------------------------------------------------------
# get_serializer_for_schema - discovery + the LAZY .fields guard
# ---------------------------------------------------------------------------


def test_get_serializer_for_schema_reads_fields() -> None:
    """Discovery returns the serializer's bound field dict in declaration order."""

    class S(serializers.Serializer[object]):
        name = serializers.CharField()
        age = serializers.IntegerField()

    discovered = get_serializer_for_schema(S)
    assert list(discovered) == ["name", "age"]
    assert isinstance(discovered["name"], serializers.CharField)


def test_request_reading_get_fields_is_configuration_error_naming_the_override() -> None:
    """A ``get_fields()`` reading ``self.context["request"]`` names the schema-time override.

    Construction succeeds (no kwargs), but ``.fields`` -> ``get_fields()`` runs at
    schema build, where no request exists and the context is empty, so the read
    raises ``KeyError``. Discovery re-raises it as a ``ConfigurationError`` that
    says what to change, chained to the original ``KeyError``.
    """

    class RequestSer(serializers.Serializer[object]):
        @override
        def get_fields(self) -> dict[str, DRFField]:
            _ = dict_of(self.context)["request"]  # raises at .fields access, not construction
            return {}

    RequestSer()
    with pytest.raises(ConfigurationError) as excinfo:
        get_serializer_for_schema(RequestSer)
    assert str(excinfo.value) == (
        "Could not materialize the schema-time field set for serializer 'RequestSer': "
        "KeyError: 'request'. The default discovery constructs the serializer with no args "
        "and reads `.fields` at schema build, where no request exists and the serializer "
        "context is empty; a serializer whose get_fields() reads the request or other "
        "context must override get_serializer_for_schema() to return a stable, "
        "request-independent field map."
    )
    cause = excinfo.value.__cause__
    assert type(cause) is KeyError
    assert cause.args == ("request",)


def test_non_key_error_from_get_fields_propagates_from_default_discovery() -> None:
    """Any other ``get_fields()`` failure is the serializer's own and propagates as itself."""

    class BrokenSer(serializers.Serializer[object]):
        @override
        def get_fields(self) -> NoReturn:
            raise RuntimeError("get_fields exploded")

    with pytest.raises(RuntimeError, match="get_fields exploded"):
        get_serializer_for_schema(BrokenSer)


def test_kwarg_requiring_constructor_error_propagates_from_default_discovery() -> None:
    """A serializer whose constructor requires kwargs raises its own error at construction."""

    class KwargSer(serializers.Serializer[object]):
        def __init__(self, *, tenant: object) -> None:
            super().__init__()
            self.tenant = tenant

    with pytest.raises(TypeError, match="tenant"):
        get_serializer_for_schema(KwargSer)


def test_schema_hook_stable_field_map_generates_input() -> None:
    """A stable ``field_map`` supplied to the generator builds the input without no-arg discovery.

    The ``get_serializer_for_schema()`` classmethod hook returns a stable map
    for a context-requiring serializer; the generators build off the supplied
    ``field_map`` directly (no monkeypatching of the module-level discovery - the
    bind threads the hook's result through this parameter).
    """

    class CtxSer(serializers.Serializer[object]):
        @override
        def get_fields(self) -> dict[str, DRFField]:  # never called; field_map is supplied.
            _ = dict_of(self.context)["tenant"]
            return {}

    stable = {"name": bind_parentless(serializers.CharField(), "name")}
    cre, _shape, _par, _pshape = _build_serializer_inputs(CtxSer, field_map=dict(stable))
    assert set(field_map(cre)) == {"name"}


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(
    ("selector", "expected"),
    [("fields", {"name"}), ("exclude", {"name", "is_private"})],
)
def test_build_serializer_inputs_materializes_one_shot_narrowing(
    operation: str,
    selector: str,
    expected: set[str],
) -> None:
    """One-shot public Meta selectors survive class validation and finalization for each write."""
    register_products_types()
    serializer_cls = _item_serializer()
    selected_fields = iter(("name",)) if selector == "fields" else None
    selected_exclude = iter(("category",)) if selector == "exclude" else None
    selected_operation = operation

    class ConsumerMutation(SerializerMutation):
        class Meta:
            serializer_class = serializer_cls
            operation = selected_operation
            fields = selected_fields
            exclude = selected_exclude
            injected_fields = ("category",)

    dsf.finalize_django_types()
    input_cls = ConsumerMutation._input_class
    assert input_cls is not None
    assert set(field_map(input_cls)) == expected


# ---------------------------------------------------------------------------
# The two generated inputs - create + partial requiredness
# ---------------------------------------------------------------------------


def test_create_input_required_and_optional_shapes() -> None:
    """``<Serializer>Input``: required fields non-optional, optional fields ``| None`` + UNSET."""
    register_products_types()
    cre, cshape, _, _ = _build_serializer_inputs(_item_serializer())
    assert cre.__name__ == "ItemSerInput"
    fields = field_map(cre)

    # ``name`` (required TextField) is non-optional.
    assert not is_optional(fields["name"])
    assert inner_type(fields["name"]) is str

    # The FK ``category`` -> ``category_id``, required; the schema's converter names it
    # (no ``name=``), and the spec records the default converter's ``categoryId``.
    assert not is_optional(fields["category_id"])
    assert fields["category_id"].graphql_name is None
    assert (
        next(s for s in cshape.field_specs if s.input_attr == "category_id").graphql_name
        == "categoryId"
    )

    # ``is_private`` has a model default, so DRF reports it ``required=False`` -> optional + UNSET.
    assert is_optional(fields["is_private"])
    assert fields["is_private"].default_value is UNSET


@pytest.mark.parametrize(
    "name",
    ["name", "category_id", "is_private"],
    ids=["name", "relation", "privacy"],
)
def test_partial_input_all_fields_optional(name: str) -> None:
    """``<Serializer>PartialInput``: every field optional + UNSET."""
    register_products_types()
    _, _, par, _ = _build_serializer_inputs(_item_serializer())
    assert par.__name__ == "ItemSerPartialInput"
    fields = field_map(par)
    assert is_optional(fields[name]), name
    assert fields[name].default_value is UNSET, name


def test_serializer_only_field_included() -> None:
    """A serializer-only (non-model) field appears in the input (derives from the serializer)."""

    class ContactSer(serializers.Serializer[object]):
        name = serializers.CharField()
        captcha = serializers.CharField(required=False)

    cre, _, _, _ = _build_serializer_inputs(ContactSer)
    fields = field_map(cre)
    assert set(fields) == {"name", "captcha"}
    assert not is_optional(fields["name"])
    assert is_optional(fields["captcha"])


# ---------------------------------------------------------------------------
# Relation id mapping - Relay vs raw pk, serializer-only
# ---------------------------------------------------------------------------


def test_fk_to_non_relay_products_target_uses_raw_pk_id() -> None:
    """The products ``Item.category`` FK (non-Relay) becomes a raw pk id; reverse map preserved."""
    register_products_types()
    cre, cshape, _, _ = _build_serializer_inputs(_item_serializer())
    fields = field_map(cre)
    assert inner_type(fields["category_id"]) is int
    cat_spec = next(s for s in cshape.field_specs if s.target_name == "category")
    assert cat_spec.input_attr == "category_id"
    assert cat_spec.graphql_name == "categoryId"
    assert cat_spec.kind == RELATION_SINGLE


def test_serializer_only_relation_to_relay_target_uses_id() -> None:
    """A serializer-only relation to a Relay primary becomes ``<name>_id: ID``."""
    relay_target, _ = make_relay_target()

    class PickSer(serializers.Serializer[object]):
        target: _PkRelation[library_models.Genre] = serializers.PrimaryKeyRelatedField(
            queryset=relay_target.objects.all(),
        )

    cre, _, _, _ = _build_serializer_inputs(PickSer)
    fields = field_map(cre)
    assert inner_type(fields["target_id"]) is strawberry.ID


# ---------------------------------------------------------------------------
# FileField -> Upload
# ---------------------------------------------------------------------------


def test_file_field_maps_to_upload() -> None:
    """A serializer ``FileField`` maps to ``Upload``."""

    class AvatarSer(serializers.Serializer[object]):
        avatar = serializers.FileField()

    cre, _, _, _ = _build_serializer_inputs(AvatarSer)
    fields = field_map(cre)
    assert inner_type(fields["avatar"]) is Upload


# ---------------------------------------------------------------------------
# choices over a ModelSerializer column -> the SAME read-side enum
# ---------------------------------------------------------------------------


def test_choices_modelserializer_field_resolves_to_read_side_enum() -> None:
    """A ``ModelSerializer`` field over a model ``choices`` column reuses the read converter's enum.

    Proves the model-backed overlap routes through ``convert_scalar`` /
    ``convert_choices_to_enum`` (the symmetric wire contract), not a parallel
    serializer-field table.
    """

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "circulation_status")

    assert registry.get(Book) is BookType

    class BookStatusSer(ModelSerializerBase[Book]):
        class Meta:
            model = Book
            fields = ("circulation_status",)

    cre, _, _, _ = _build_serializer_inputs(BookStatusSer)
    fields = field_map(cre)
    read_enum = convert_choices_to_enum(
        concrete_field(Book, "circulation_status"),
        "BookStatusSerInput",
    )
    inner = inner_type(fields["circulation_status"])
    assert isinstance(inner, StrawberryEnumDefinition)
    assert inner.wrapped_cls is read_enum


def test_get_fields_hook_allow_blank_over_strict_choice_column_refused() -> None:
    """The input is built from the hook's field map, so a ``get_fields`` flip is refused too.

    ``Book.circulation_status`` is ``blank=False``, so the auto-generated ``ChoiceField``
    has ``allow_blank=False``; the hook turns it on, which would offer an input ``BLANK`` the
    column's read enum cannot serialize.
    """

    class HookBlankSer(ModelSerializerBase[Book]):
        class Meta:
            model = Book
            fields = ("circulation_status",)

        @override
        def get_fields(self) -> dict[str, DRFField]:
            fields: dict[str, DRFField] = base_fields(super())
            assert isinstance(fields["circulation_status"], serializers.ChoiceField)
            fields["circulation_status"].allow_blank = True
            return fields

    with pytest.raises(
        ConfigurationError,
        match=r"Serializer HookBlankSer field 'circulation_status' admits '' "
        r"over the choice column Book\.circulation_status",
    ):
        _build_serializer_inputs(HookBlankSer)


# ---------------------------------------------------------------------------
# read_only / HiddenField dropped + Meta.fields / Meta.exclude narrowing
# ---------------------------------------------------------------------------


def test_read_only_and_hidden_fields_dropped() -> None:
    """``read_only`` and ``HiddenField`` fields are dropped from the input."""

    class S(serializers.Serializer[object]):
        name = serializers.CharField()
        ro = serializers.CharField(read_only=True)
        hid = serializers.HiddenField(default="x")

    cre, _, _, _ = _build_serializer_inputs(S)
    assert set(field_map(cre)) == {"name"}


@pytest.mark.parametrize("selector", ["fields", "exclude"])
def test_fields_narrowing_omits_dropped_field(selector: str) -> None:
    """Either selection spelling actually drops privacy while keeping the required name and FK."""
    register_products_types()
    cre, _, _, _ = _build_serializer_inputs(
        _item_serializer(),
        fields=("name", "category") if selector == "fields" else None,
        exclude=("is_private",) if selector == "exclude" else None,
    )
    assert set(field_map(cre)) == {"name", "category_id"}


def test_meta_fields_rejects_bare_string() -> None:
    """A bare-string ``Meta.fields`` raises (it would iterate as characters)."""
    with pytest.raises(ConfigurationError, match="bare string"):
        resolve_effective_serializer_fields(_item_serializer(), fields="name")


def test_meta_exclude_rejects_a_lazy_translation_string() -> None:
    """A lazy translation ``Meta.exclude`` is refused, never read one name per character.

    Over a basis holding ``a``, ``b``, ``ab`` and ``c``, ``gettext_lazy("ab")`` walked
    as a sequence would exclude ``a`` and ``b`` and keep ``ab``: a silent wrong
    exclude that every name check passes.
    """

    class LetterSerializer(serializers.Serializer[object]):
        a = serializers.CharField()
        b = serializers.CharField()
        ab = serializers.CharField()
        c = serializers.CharField()

    with pytest.raises(
        ConfigurationError,
        match=(
            r"SerializerMutation Meta\.exclude must be a sequence of field names, "
            r"not a bare string: 'ab'\."
        ),
    ):
        resolve_effective_serializer_fields(LetterSerializer, exclude=gettext_lazy("ab"))


def test_meta_fields_rejects_unknown_name() -> None:
    """An unknown name (a typo) raises naming the unknown field."""
    with pytest.raises(ConfigurationError, match="unknown or non-writable"):
        resolve_effective_serializer_fields(_item_serializer(), fields=("nmae",))


def test_meta_exclude_rejects_unknown_name() -> None:
    """An unknown name in ``exclude`` raises naming the unknown field (the ``exclude`` arm of the guard)."""
    with pytest.raises(ConfigurationError, match="unknown or non-writable"):
        resolve_effective_serializer_fields(_item_serializer(), exclude=("nmae",))


def test_meta_fields_and_exclude_mutually_exclusive() -> None:
    """Declaring both ``fields`` and ``exclude`` raises."""
    with pytest.raises(ConfigurationError, match="both `fields` and `exclude`"):
        resolve_effective_serializer_fields(
            _item_serializer(),
            fields=("name",),
            exclude=("category",),
        )


def test_empty_effective_field_set_raises() -> None:
    """An ``exclude`` dropping every field (empty effective set) raises."""
    with pytest.raises(ConfigurationError, match="has no fields"):
        resolve_effective_serializer_fields(
            _item_serializer(),
            exclude=("name", "category", "is_private"),
        )


# ---------------------------------------------------------------------------
# optional_fields force-optional + "__all__" bare-string rejection
# ---------------------------------------------------------------------------


def test_serializer_meta_optional_fields_is_not_the_api() -> None:
    """``optional_fields`` on the SERIALIZER's own ``Meta`` is ignored - it is the mutation key."""

    class S(serializers.Serializer[object]):
        a = serializers.CharField()
        b = serializers.CharField()

        class Meta:
            optional_fields = ("a",)  # the serializer's own Meta - NOT the input API

    cre, _, _, _ = _build_serializer_inputs(S)  # no optional_fields parameter passed
    fields = field_map(cre)
    # ``a`` stays REQUIRED: the serializer-level Meta key has no effect on the input.
    assert not is_optional(fields["a"])
    assert not is_optional(fields["b"])


def test_optional_fields_all_bare_string_rejected() -> None:
    """``optional_fields = "__all__"`` (a bare string parameter) is rejected (no field-selector sentinel)."""

    class S(serializers.Serializer[object]):
        a = serializers.CharField()

    with pytest.raises(ConfigurationError, match="bare string"):
        _build_serializer_inputs(S, optional_fields="__all__")


# ---------------------------------------------------------------------------
# SerializerInputShape descriptor identity
# ---------------------------------------------------------------------------


def test_differing_annotations_yield_distinct_descriptor_names() -> None:
    """Annotation-only hook variations over the SAME serializer give distinct generated names."""

    class Ser(serializers.Serializer[object]):
        x = serializers.CharField()

    cre_str, _, _, _ = _build_serializer_inputs(
        Ser,
        optional_fields=("x",),
        field_map={"x": bind_parentless(serializers.CharField(), "x")},
    )
    cre_int, _, _, _ = _build_serializer_inputs(
        Ser,
        optional_fields=("x",),
        field_map={"x": bind_parentless(serializers.IntegerField(), "x")},
    )
    assert inner_type(field_map(cre_str)["x"]) is str
    assert inner_type(field_map(cre_int)["x"]) is int
    assert cre_str.__name__ != cre_int.__name__


def test_allow_null_difference_yields_distinct_descriptor_names() -> None:
    """Two divergent shapes over one serializer differing ONLY in a field's ``allow_null`` get distinct names.

    The descriptor identity records the EMITTED (post-nullable-widening) annotation, not the
    base one: a ``required=True, allow_null=False`` field is ``str`` while ``required=True,
    allow_null=True`` is ``str | None``. Two hook field maps over the SAME serializer that
    differ ONLY in a same-name field's ``allow_null`` are therefore DISTINCT descriptors and
    take distinct descriptor-derived names - so the per-shape build cache cannot hand the
    second declaration the first's cached class (which would give it the wrong nullability).
    The live ``/graphql/`` proof is
    ``examples/fakeshop/test_query/test_library_api.py``
    ``::test_serializer_hooks_differing_only_in_allow_null_bind_distinct_nullability_over_http``;
    this is the focused pure-function backstop on the descriptor token (the ``allow_null`` axis
    beside the annotation-type axis above).
    """

    class Ser(serializers.Serializer[object]):
        x = serializers.CharField()

    def field_map(*, allow_null: bool) -> dict[str, DRFField]:
        class _HookSer(serializers.Serializer[object]):
            x = serializers.CharField()
            note = serializers.CharField(required=True, allow_null=allow_null)

        return dict(bound_fields(_HookSer()))

    # Both hook shapes ({x, note}) diverge from Ser's default ({x}), so each takes a
    # descriptor-derived name; ``note`` is required in both (nullability driven only by
    # allow_null), so the emitted ``str`` vs ``str | None`` is the sole differing axis.
    cre_non_null, _, _, _ = _build_serializer_inputs(Ser, field_map=field_map(allow_null=False))
    cre_nullable, _, _, _ = _build_serializer_inputs(Ser, field_map=field_map(allow_null=True))
    assert cre_non_null.__name__ != cre_nullable.__name__


def test_description_difference_yields_distinct_descriptor_names() -> None:
    """Description-only hook variations get distinct descriptors and generated names."""

    class Ser(serializers.Serializer[object]):
        x = serializers.CharField()

    def _hook_fields(*, help_text: str, max_length: int) -> dict[str, DRFField]:
        class _HookSer(serializers.Serializer[object]):
            x = serializers.CharField()
            note = serializers.CharField(
                required=True,
                help_text=help_text,
                max_length=max_length,
            )

        return dict(bound_fields(_HookSer()))

    cre_a, shape_a, _, _ = _build_serializer_inputs(
        Ser,
        field_map=_hook_fields(help_text="Help A", max_length=10),
    )
    cre_b, shape_b, _, _ = _build_serializer_inputs(
        Ser,
        field_map=_hook_fields(help_text="Help B", max_length=99),
    )
    undescribed_a = [replace(spec, description=None) for spec in shape_a.field_specs]
    assert undescribed_a == [replace(spec, description=None) for spec in shape_b.field_specs]
    assert shape_a.optional_fields == shape_b.optional_fields
    assert [spec.description for spec in shape_a.field_specs] != [
        spec.description for spec in shape_b.field_specs
    ]
    assert shape_a != shape_b
    assert cre_a.__name__ != cre_b.__name__
    assert field_map(cre_a)["note"].description == "Help A Constraints: max_length=10."
    assert field_map(cre_b)["note"].description == "Help B Constraints: max_length=99."
    assert field_map(cre_a)["x"].description is None


def test_descriptor_name_distinguishes_relation_target_model() -> None:
    """Two relation shapes differing ONLY in ``related_model`` get DISTINCT names (spec-039).

    The per-shape build cache already separates them (``InputFieldSpec.related_model``
    is part of the frozen ``field_specs`` tuple), so the generated NAME must separate
    them too - otherwise two distinct descriptors (a ``target`` relation pointed at
    different models by a schema hook) collide on one materialized name. Exercises the
    ``related_model`` fold in the per-field token directly.
    """

    class HookSer(serializers.Serializer[object]):
        pass

    def _name_for(target_model: type) -> str:
        spec = InputFieldSpec(
            input_attr="target_id",
            graphql_name="targetId",
            target_name="target",
            kind=RELATION_SINGLE,
            source=None,
            related_model=target_model,
            annotation_repr="strawberry.ID",  # identical annotation for both targets
            required=True,
        )
        # A divergent (non-full) shape, so the descriptor-derived per-field token names it.
        return serializer_input_type_name(
            HookSer,
            "create",
            is_full_shape=False,
            field_specs=(spec,),
        )

    # Same field name + same annotation + same kind, only the target model differs.
    assert _name_for(product_models.Item) != _name_for(product_models.Category)


# NOTE: the unsupported-default-field recovery (``_default_full_shape_identity`` swallowing
# a WALK-time ``ConfigurationError``, not only a discovery-time one) is earned LIVE over
# ``/graphql/`` per the ``test_query`` live-first rule, by
# ``examples/fakeshop/test_query/test_library_api.py``
# ``::test_create_shelf_via_hook_narrowed_serializer_recovers_unsupported_default_field``
# (an unsupported ``SlugRelatedField(many=True)`` default field a schema hook narrows away).
# The companion discovery-error -> None branch is earned live by the same suite's
# ``test_library_api.py::test_create_shelf_via_schema_hook_serializer_executes_over_http``.
# The converter's non-PK relation rejects are covered by ``test_converter.py``; the
# pure-function name derivation is unit-tested above by
# ``test_descriptor_name_distinguishes_relation_target_model``.


def test_identical_descriptor_dedupes_via_ledger() -> None:
    """Materializing the same class twice under one name is a no-op (identical descriptors dedupe)."""
    register_products_types()
    cre, _, _, _ = _build_serializer_inputs(_item_serializer())
    materialize_serializer_input_class("ItemSerInput", cre)
    materialize_serializer_input_class("ItemSerInput", cre)  # idempotent, no raise
    assert module_binding(sys.modules[SERIALIZER_INPUTS_MODULE_PATH], "ItemSerInput") is cre


def test_distinct_descriptors_colliding_on_one_name_raise() -> None:
    """Two DISTINCT classes under one name raise ``ConfigurationError`` (the collision raise)."""
    register_products_types()
    cre_a, _ = build_serializer_input_class(_item_serializer(), operation_kind="create")

    class OtherSer(serializers.Serializer[object]):
        x = serializers.CharField()

    cre_b, _ = build_serializer_input_class(OtherSer, operation_kind="create")
    materialize_serializer_input_class("CollidingInput", cre_a)
    with pytest.raises(ConfigurationError, match="SerializerMutation"):
        materialize_serializer_input_class("CollidingInput", cre_b)


@pytest.fixture
def _restore_serializer_converters() -> Iterator[None]:
    """Restore the serializer-field converter registry a test's registrations extend."""
    snapshot = dict(serializer_converter._SERIALIZER_FIELD_CONVERTERS)
    yield
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.clear()
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.update(snapshot)


def _code_annotation() -> object:
    """A new ``NewType`` annotation per call, every one printing as ``Code``."""
    return NewType("Code", str)


@pytest.mark.usefixtures("_restore_serializer_converters")
def test_narrowed_inputs_over_annotations_printing_alike_refuse_the_bind() -> None:
    """Two narrowed inputs whose distinct annotations print alike cannot share one name.

    Each mutation's ``code`` converts to its own ``NewType("Code", str)``: the two are
    distinct, so the second input may not reuse the first, yet their printed names agree,
    so the descriptor-derived names meet and ``finalize_django_types()`` refuses the pair.
    The refusal is raised before any schema or view exists, so no request expresses it;
    the shapes that bind and publish over HTTP are
    ``examples/fakeshop/test_query/test_serializer_runtime_api.py::test_a_serializer_hook_reuses_the_first_input_only_for_the_same_annotation_over_http``.
    """
    first_code = _code_annotation()
    second_code = _code_annotation()
    assert first_code is not second_code
    assert repr(first_code) == repr(second_code)

    class FirstField(serializers.CharField):
        pass

    class SecondField(serializers.CharField):
        pass

    def first_converter(field: DRFField) -> SerializerFieldConversion:
        return SerializerFieldConversion(annotation=first_code, required=field.required)

    def second_converter(field: DRFField) -> SerializerFieldConversion:
        return SerializerFieldConversion(annotation=second_code, required=field.required)

    register_serializer_field_converter(FirstField, first_converter)
    register_serializer_field_converter(SecondField, second_converter)

    class CodeGenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    class CodeSerializer(ModelSerializerBase[Genre]):
        code = FirstField()

        class Meta:
            model = Genre
            fields = ("name", "code")

    class FirstMutation(SerializerMutation):
        class Meta:
            serializer_class = CodeSerializer
            operation = "create"
            fields = ("name", "code")
            permission_classes = []

    class SecondMutation(SerializerMutation):
        @classmethod
        @override
        def get_serializer_for_schema(cls) -> dict[str, DRFField]:
            class HookSerializer(ModelSerializerBase[Genre]):
                code = SecondField()

                class Meta:
                    model = Genre
                    fields = ("name", "code")

            return dict(bound_fields(HookSerializer()))

        class Meta:
            serializer_class = CodeSerializer
            operation = "create"
            fields = ("name", "code")
            permission_classes = []

    _ = (CodeGenreType, FirstMutation, SecondMutation)
    with pytest.raises(
        ConfigurationError,
        match="is materialized by two distinct SerializerMutation input classes",
    ):
        finalize_django_types()


def test_dedupe_serializer_input_shape_is_sole_cache_protocol() -> None:
    """Standalone builds leave the cache empty and explicit dedupe reuses the stored pair.

    The binder and explicit dedupe use the same cache. Serializer class identity
    is part of the descriptor, so independently declared serializers keep their
    own entries even when the declarations have identical text.
    """
    register_products_types()
    clear_serializer_shape_build_cache()
    serializer_cls = _item_serializer()
    cre_a, shape_a = build_serializer_input_class(serializer_cls, operation_kind="create")
    cre_b, shape_b = build_serializer_input_class(serializer_cls, operation_kind="create")
    assert shape_a == shape_b
    assert shape_a not in _serializer_shape_build_cache

    first_cls, first_shape = dedupe_serializer_input_shape(cre_a, shape_a)
    second_cls, second_shape = dedupe_serializer_input_shape(cre_b, shape_b)
    assert first_cls is second_cls is cre_a
    assert first_shape is second_shape is shape_a
    assert _serializer_shape_build_cache[shape_a] == (cre_a, shape_a)


# ---------------------------------------------------------------------------
# Create-required narrowing guard + waiver + per-declaration discipline
# ---------------------------------------------------------------------------


def _required_field_serializer() -> type[serializers.Serializer[object]]:
    """A serializer with a required scalar, a required relation, and an optional field."""

    class S(serializers.Serializer[object]):
        required_scalar = serializers.CharField()
        maybe = serializers.CharField(required=False)

    return S


def test_create_guard_rejects_dropping_required_scalar() -> None:
    """A create ``Meta.fields`` dropping a required scalar raises naming it."""
    with pytest.raises(ConfigurationError, match="required_scalar"):
        _build_serializer_inputs(_required_field_serializer(), fields=("maybe",))


def test_create_guard_rejects_dropping_required_relation() -> None:
    """A create ``Meta.exclude`` dropping a required relation raises naming it."""
    register_products_types()
    with pytest.raises(ConfigurationError, match="category"):
        _build_serializer_inputs(_item_serializer(), exclude=("category",))


def test_read_only_field_dropped_before_create_guard() -> None:
    """A ``read_only`` field is DROPPED before the create-required guard sees the writable set.

    A ``read_only`` field is never an input field, so it is dropped from the writable set
    BEFORE the create-required-narrowing guard runs - the guard sees only writable required
    fields and is not tripped by the (already-dropped) read-only one. Explicitly EXCLUDING a
    read-only field is a different path that raises (see
    ``test_excluding_read_only_field_raises_non_writable``); this test pins only the default
    drop.
    """

    class S(serializers.Serializer[object]):
        name = serializers.CharField()
        ro = serializers.CharField(read_only=True)

    # ``ro`` is dropped automatically; the guard sees only writable required fields.
    cre, _, _, _ = _build_serializer_inputs(S)  # no raise
    assert set(field_map(cre)) == {"name"}


def test_excluding_read_only_field_raises_non_writable() -> None:
    """Explicitly excluding a ``read_only`` field raises unknown-or-non-writable (NOT a silent no-op).

    ``Meta.exclude`` is validated against the WRITABLE field set (after the read-only drop),
    so naming a ``read_only`` field in ``exclude`` is an unknown-or-non-writable error: the
    field is simply not in the set the narrowing is checked against. (A read-only field is
    never an input field, so neither selecting nor excluding it is meaningful - both arms fail
    loud, matching the ``fields`` arm.)
    """

    class S(serializers.Serializer[object]):
        name = serializers.CharField()
        ro = serializers.CharField(read_only=True)

    with pytest.raises(ConfigurationError, match="unknown or non-writable"):
        resolve_effective_serializer_fields(S, exclude=("ro",))


def test_create_guard_waiver_does_not_raise() -> None:
    """``guard_required=False`` (the get_serializer_kwargs-override waiver) builds without raising."""
    cre, _, _, _ = _build_serializer_inputs(
        _required_field_serializer(),
        fields=("maybe",),
        guard_required=False,
    )
    assert "required_scalar" not in field_map(cre)


# ---------------------------------------------------------------------------
# Nullability / defaults
# ---------------------------------------------------------------------------


def test_required_non_null_field_is_required_with_no_default() -> None:
    """``required=True, allow_null=False`` gives a bare non-null annotation and NO default."""

    class S(serializers.Serializer[object]):
        nick = serializers.CharField()  # required=True, allow_null=False

    cre, _, _, _ = _build_serializer_inputs(S)
    field = field_map(cre)["nick"]
    assert not is_optional(field)  # bare T (non-null)
    # No UNSET default: GraphQL itself enforces presence + non-null for this field.
    assert field.default_value is MISSING


def test_field_with_default_is_optional_no_fabricated_default() -> None:
    """``required=False`` (a DRF default) -> omittable + UNSET, no fabricated GraphQL default."""

    class S(serializers.Serializer[object]):
        note = serializers.CharField(required=False, default="x")

    cre, _, _, _ = _build_serializer_inputs(S)
    field = field_map(cre)["note"]
    assert is_optional(field)
    # The GraphQL default is UNSET (omittable), NOT the DRF ``"x"`` default.
    assert field.default_value is UNSET


# ---------------------------------------------------------------------------
# Collisions - input attr / GraphQL name / writable source
# ---------------------------------------------------------------------------


def test_relation_id_attr_collision_is_fail_loud() -> None:
    """A relation ``category`` (-> ``category_id``) colliding with a literal ``category_id`` raises."""
    register_products_types()

    class CollidingSer(serializers.Serializer[object]):
        category: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            queryset=product_models.Category.objects.all(),
        )
        category_id = serializers.IntegerField()

    with pytest.raises(ConfigurationError) as exc:
        _build_serializer_inputs(CollidingSer)
    message = str(exc.value)
    assert "category_id" in message
    assert "collide" in message


def test_writable_source_ownership_refuses_star_before_flagging_duplicates() -> None:
    """Whole-object ``"*"`` is its own refusal; single-key duplicates name only their owners."""
    with pytest.raises(
        ConfigurationError,
        match=re.escape("field(s) ['a', 'b'] declare source='*'"),
    ):
        serializer_inputs.raise_writable_source_ownership_errors(
            "StarDupMut",
            {
                "a": "*",
                "b": "*",
                "c": "name",
                "d": "name",
                "e": None,
            },
            model=None,
        )
    with pytest.raises(
        ConfigurationError,
        match=re.escape("bind one serializer source: source 'name' <- fields ['c', 'd']. DRF"),
    ):
        serializer_inputs.raise_writable_source_ownership_errors(
            "DupMut",
            {"c": "name", "d": "name", "e": None},
            model=None,
        )


@pytest.mark.parametrize(
    ("model", "source", "expected"),
    [
        pytest.param(product_models.Item, "category", "category", id="relation-name"),
        pytest.param(product_models.Item, "category_id", "category", id="relation-attname"),
        pytest.param(product_models.Item, "pk", "id", id="pk-alias"),
        pytest.param(product_models.Item, "name", "name", id="scalar"),
        pytest.param(product_models.Item, "category.name", "category.name", id="dotted"),
        pytest.param(product_models.Item, "*", "*", id="star"),
        pytest.param(product_models.Item, "full_clean", "full_clean", id="method"),
        pytest.param(product_models.Item, "computed", "computed", id="serializer-only"),
        pytest.param(product_models.Category, "items", "items", id="reverse-relation"),
        pytest.param(library_models.Edition, "pk", "isbn_13", id="pk-alias-text-key"),
        pytest.param(library_models.PatronProfile, "pk", "patron", id="pk-alias-o2o-key"),
        pytest.param(library_models.PatronProfile, "patron_id", "patron", id="o2o-key-attname"),
        pytest.param(
            library_models.PatronProfile,
            "favorite_genre_id",
            "favorite_genre",
            id="to-field-relation-attname",
        ),
        pytest.param(library_models.LendingDesk, "pk", "venue_ptr", id="mti-pk-alias"),
        pytest.param(
            library_models.LendingDesk,
            "venue_ptr_id",
            "venue_ptr",
            id="mti-link-attname",
        ),
        pytest.param(library_models.LendingDesk, "id", "id", id="mti-parent-id"),
        pytest.param(library_models.ShelfLabel, "shelf", "shelf", id="foreign-object"),
        pytest.param(library_models.ShelfLabel, "shelf_code", "shelf_code", id="fo-carrier"),
        pytest.param(library_models.TaggedItem, "content_object", "content_object", id="gfk"),
        pytest.param(
            library_models.TaggedItem,
            "content_type_id",
            "content_type",
            id="gfk-type-attname",
        ),
        pytest.param(None, "category_id", "category_id", id="no-model"),
    ],
)
def test_write_source_key_resolves_every_spelling_of_one_model_attribute(
    model: type[models.Model] | None,
    source: str,
    expected: str,
) -> None:
    """A source keys by the concrete model field it writes; anything else keys by itself."""
    assert serializer_inputs.write_source_key(model, source) == expected


def _keyed_serializer(
    model: type[models.Model],
    basis: str,
    **declared: DRFField,
) -> type[serializers.ModelSerializer[models.Model]]:
    """A ``ModelSerializer`` over ``model`` listing ``basis`` plus the ``declared`` fields."""
    meta = type("Meta", (), {"model": model, "fields": (basis, *declared)})
    return type(
        f"{model.__name__}KeyedSer",
        (serializers.ModelSerializer,),
        {**declared, "Meta": meta},
    )


def _profile_serializer(**declared: DRFField) -> type[serializers.ModelSerializer[models.Model]]:
    """A ``PatronProfile`` serializer (keyed by its one-to-one ``patron``) over ``address_2``."""
    return _keyed_serializer(library_models.PatronProfile, "address_2", **declared)


def _edition_serializer(**declared: DRFField) -> type[serializers.ModelSerializer[models.Model]]:
    """An ``Edition`` serializer (keyed by its ISBN text) over ``imprint``."""
    return _keyed_serializer(library_models.Edition, "imprint", **declared)


def _patron_key(source: str | None = None) -> DRFField:
    """A writable ``Patron`` key relation, bound to ``source`` when one is given."""
    queryset = library_models.Patron.objects.all()
    relation: _PkRelation[library_models.Patron] = (
        serializers.PrimaryKeyRelatedField(queryset=queryset)
        if source is None
        else serializers.PrimaryKeyRelatedField(queryset=queryset, source=source)
    )
    return relation


@pytest.mark.parametrize(
    ("serializer_class", "key"),
    [
        pytest.param(
            _profile_serializer(patron=_patron_key()),
            "patron",
            id="own-name-relation",
        ),
        pytest.param(
            _profile_serializer(owner=_patron_key("patron")),
            "owner",
            id="renamed-relation",
        ),
        pytest.param(
            _profile_serializer(owner=_patron_key("patron_id")),
            "owner",
            id="attname-relation",
        ),
        pytest.param(
            _edition_serializer(isbn_13=serializers.CharField()),
            "isbn_13",
            id="own-name-text-key",
        ),
        pytest.param(
            _edition_serializer(isbn=serializers.CharField(source="isbn_13")),
            "isbn",
            id="renamed-text-key",
        ),
        pytest.param(
            _edition_serializer(key=serializers.CharField(source="pk")),
            "key",
            id="pk-alias",
        ),
        pytest.param(
            _keyed_serializer(
                RpCompositeParent,
                "label",
                tenant_id=serializers.IntegerField(),
            ),
            "tenant_id",
            id="composite-member",
        ),
        pytest.param(
            _keyed_serializer(
                RpCompositeParent,
                "label",
                key=serializers.JSONField(source="pk"),
            ),
            "key",
            id="composite-pk-alias",
        ),
    ],
)
def test_update_basis_leaves_out_every_spelling_of_the_primary_key(
    serializer_class: type[serializers.ModelSerializer[models.Model]],
    key: str,
) -> None:
    """A writable field whose source resolves to the model's primary key is no update input.

    Whatever spells the key (its own name, a renamed field over it, the relation's
    ``attname``, the ``pk`` alias), the update basis leaves the field out and naming it in
    ``fields`` is refused, while the create keeps it: a client-assigned key is how a create
    names its row.
    """
    create = resolve_effective_serializer_fields(serializer_class, operation_kind=CREATE)
    update = resolve_effective_serializer_fields(serializer_class, operation_kind=PARTIAL)

    assert key in create
    assert list(update) == [name for name in create if name != key]
    assert list(
        resolve_effective_serializer_fields(
            serializer_class,
            exclude=(key,),
            operation_kind=PARTIAL,
        ),
    ) == list(update)
    with pytest.raises(ConfigurationError, match=re.escape(f"declares `fields` naming {[key]!r}")):
        resolve_effective_serializer_fields(
            serializer_class,
            fields=(key,),
            operation_kind=PARTIAL,
        )


@pytest.mark.parametrize(
    ("model", "field", "name"),
    [
        pytest.param(None, serializers.CharField(), "patron", id="no-model"),
        pytest.param(
            library_models.PatronProfile,
            serializers.CharField(),
            "confirm",
            id="serializer-only-key",
        ),
        pytest.param(
            library_models.PatronProfile,
            serializers.CharField(source="patron.name"),
            "patron_name",
            id="dotted-source",
        ),
        pytest.param(
            library_models.Patron,
            serializers.CharField(),
            "profile",
            id="reverse-relation",
        ),
        pytest.param(
            library_models.PatronProfile,
            _keyed_serializer(library_models.Patron, "name")(),
            "patron",
            id="nested-serializer-on-the-key",
        ),
    ],
)
def test_a_field_writing_no_primary_key_column_stays_an_update_input(
    model: type[models.Model] | None,
    field: DRFField,
    name: str,
) -> None:
    """A source naming no concrete column of ``model`` never counts as writing its key.

    A model-less serializer, a serializer-only key a custom ``update()`` reads, a dotted
    source, a reverse accessor and a nested serializer (whose data the consumer's own
    ``update()`` writes) write no primary-key column, so the update keeps them.
    """
    assert serializer_inputs._writes_primary_key(model, field, name) is False


@pytest.mark.parametrize(
    ("source", "message"),
    [
        pytest.param("patron_id", "binds source 'patron_id', the column (attname)", id="attname"),
        pytest.param(
            "pk",
            "binds source 'pk', the primary-key alias of the column",
            id="pk-alias",
        ),
    ],
)
def test_column_bound_key_relation_builds_on_update_and_is_refused_on_create(
    source: str,
    message: str,
) -> None:
    """A key relation bound to its column builds the update input and is refused on create.

    Its ``attname`` and the ``pk`` alias both spell the key's column. The update leaves the
    key out before any field converts, so the update input builds without it; the create
    converts it and fails loud on the column binding.
    """
    serializer_class = _profile_serializer(owner=_patron_key(source))

    partial_cls, _shape = build_serializer_input_class(serializer_class, operation_kind=PARTIAL)

    assert set(field_map(partial_cls)) == {"address_2"}
    with pytest.raises(ConfigurationError, match=re.escape(message)):
        build_serializer_input_class(serializer_class, operation_kind=CREATE)


@pytest.mark.parametrize(
    ("declared", "field_class"),
    [
        pytest.param({"source": "id"}, "PrimaryKeyRelatedField", id="pk-column"),
        pytest.param({"source": "pk"}, "PrimaryKeyRelatedField", id="pk-alias"),
        pytest.param({"source": "pk", "many": True}, "ManyRelatedField", id="pk-alias-many"),
    ],
)
def test_relation_over_a_scalar_key_builds_on_update_and_is_refused_on_create(
    declared: dict[str, object],
    field_class: str,
) -> None:
    """A relation written to a scalar primary key builds the update input and refuses the create.

    The update leaves every field writing the key out before any field converts, so the update
    input builds without it; the create converts it and refuses the kind mismatch, prefixed
    with the field's name by the walk.
    """
    register_products_types()
    ref: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
        queryset=product_models.Category.objects.all(),
        **declared,
    )
    serializer_class = _keyed_serializer(product_models.Item, "name", ref=ref)
    message = (
        f"ref: Serializer field 'ref' ({field_class}, source {declared['source']!r}) is a "
        "relation field, but the model column it writes, Item.id, is a scalar column, which "
        "cannot hold the related instance DRF validates the field to. Declare a scalar field "
        "for that column, or point source at a relation column."
    )

    partial_cls, _shape = build_serializer_input_class(serializer_class, operation_kind=PARTIAL)

    assert set(field_map(partial_cls)) == {"name"}
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        build_serializer_input_class(serializer_class, operation_kind=CREATE)


def test_writable_source_ownership_keys_by_resolved_model_attribute() -> None:
    """With a model, the attname and ``pk`` spellings collide with the field they alias."""
    detail = (
        "source 'category' <- fields ['category', 'cat' (source 'category_id')]; "
        "source 'id' <- fields ['id', 'ident' (source 'pk')]. DRF"
    )
    with pytest.raises(
        ConfigurationError,
        match=re.escape(f"bind one serializer source: {detail}"),
    ):
        serializer_inputs.raise_writable_source_ownership_errors(
            "AliasMut",
            {
                "category": None,
                "cat": "category_id",
                "id": None,
                "ident": "pk",
                "name": None,
            },
            model=product_models.Item,
        )


def test_writable_source_ownership_names_every_star_field_sorted() -> None:
    """The star refusal names ONLY the whole-object fields, sorted, ignoring concrete sources."""
    with pytest.raises(
        ConfigurationError,
        match=re.escape("writable field(s) ['alpha', 'zeta'] declare source='*'"),
    ):
        serializer_inputs.raise_writable_source_ownership_errors(
            "StarMut",
            {
                "zeta": "*",
                "alpha": "*",
                "keep": "name",
                "bare": None,
            },
            model=None,
        )


def test_raise_writable_source_ownership_errors_star_and_collision() -> None:
    """The one raise path covers star + collision for schema and located surfaces."""
    with pytest.raises(ConfigurationError, match="source='\\*'"):
        serializer_inputs.raise_writable_source_ownership_errors(
            "StarMut",
            {"alpha": "*", "name": "name"},
            model=None,
        )
    with pytest.raises(ConfigurationError, match="bind one serializer source"):
        serializer_inputs.raise_writable_source_ownership_errors(
            "DupMut",
            {"a": "name", "b": "name"},
            model=None,
        )
    with pytest.raises(ConfigurationError, match="runtime serializer path '<root>'"):
        serializer_inputs.raise_writable_source_ownership_errors(
            "RuntimeMut",
            {"a": "name", "b": "name"},
            location="runtime serializer path '<root>'",
            model=None,
        )


def _name_alias_serializer() -> type[serializers.ModelSerializer[product_models.Item]]:
    """``name`` beside ``alias`` (``source="name"``): one spelling, two writers."""

    class DoubleWriteSer(ModelSerializerBase[product_models.Item]):
        name = serializers.CharField()
        alias = serializers.CharField(source="name")

        class Meta:
            model = product_models.Item
            fields = ("name", "alias")

    return DoubleWriteSer


def _category_attname_alias_serializer() -> type[serializers.ModelSerializer[product_models.Item]]:
    """``category`` beside ``cat`` (``source="category_id"``): two spellings of one FK."""

    class AttnameWriteSer(ModelSerializerBase[product_models.Item]):
        cat: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            source="category_id",
            queryset=product_models.Category.objects.all(),
        )

        class Meta:
            model = product_models.Item
            fields = ("name", "category", "cat")

    return AttnameWriteSer


def _item_pk_alias_serializer() -> type[serializers.ModelSerializer[product_models.Item]]:
    """A writable ``id`` beside ``ident`` (``source="pk"``): two spellings of one primary key."""

    class PkAliasWriteSer(ModelSerializerBase[product_models.Item]):
        id = serializers.IntegerField()
        ident = serializers.IntegerField(source="pk")

        class Meta:
            model = product_models.Item
            fields = ("id", "ident")

    return PkAliasWriteSer


@pytest.mark.parametrize(
    ("serializer_factory", "message"),
    [
        pytest.param(_name_alias_serializer, "sharing one source 'name'", id="same-spelling"),
        pytest.param(_item_pk_alias_serializer, "sharing one source 'id'", id="pk-alias"),
        pytest.param(
            _category_attname_alias_serializer,
            "binds source 'category_id', the column (attname) of relation Item.category",
            id="relation-attname",
        ),
    ],
)
def test_two_writable_fields_sharing_one_source_raise(
    serializer_factory: Callable[[], type[serializers.ModelSerializer[product_models.Item]]],
    message: str,
) -> None:
    """Two WRITABLE fields whose sources resolve to one model field raise (no double-write).

    The walker keys each source through ``write_source_key``, so a ``pk`` alias collides
    with the primary key field it spells, not only an identical spelling. An FK's
    ``attname`` alias never reaches the walk's collision arm: the converter refuses a
    relation bound to its ``attname`` first (class creation reports the collision instead,
    ``test_sets.py``).
    """
    register_products_types()

    with pytest.raises(ConfigurationError, match=re.escape(message)):
        _build_serializer_inputs(serializer_factory(), guard_required=False)


def test_read_only_field_sharing_source_with_writable_is_accepted() -> None:
    """A ``read_only`` field sharing a ``source`` with a writable one is accepted (read-only dropped)."""
    register_products_types()

    class MixedSer(ModelSerializerBase[product_models.Item]):
        name = serializers.CharField()
        name_echo = serializers.CharField(source="name", read_only=True)

        class Meta:
            model = product_models.Item
            fields = ("name", "name_echo")

    # ``name_echo`` is read-only -> dropped, so no source collision.
    cre, _, _, _ = _build_serializer_inputs(MixedSer, guard_required=False)
    assert set(field_map(cre)) == {"name"}


def test_read_only_relation_bound_to_its_attname_is_accepted() -> None:
    """A ``read_only`` relation over an FK ``attname`` builds: it is dropped before the converter."""
    register_products_types()

    class AttnameEchoSer(ModelSerializerBase[product_models.Item]):
        cat: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            source="category_id",
            read_only=True,
        )
        category_id: _PkRelation[product_models.Category] = serializers.PrimaryKeyRelatedField(
            read_only=True,
        )

        class Meta:
            model = product_models.Item
            fields = (
                "name",
                "category",
                "cat",
                "category_id",
            )

    cre, _, _, _ = _build_serializer_inputs(AttnameEchoSer, guard_required=False)
    assert set(field_map(cre)) == {"name", "category_id"}


# ---------------------------------------------------------------------------
# Reverse map - scalar identity
# ---------------------------------------------------------------------------


def test_scalar_reverse_map_is_identity() -> None:
    """A plain scalar field's reverse map is identity (``name`` -> ``name``, kind scalar)."""
    register_products_types()
    _, cshape, _, _ = _build_serializer_inputs(_item_serializer())
    name_spec = next(s for s in cshape.field_specs if s.target_name == "name")
    assert name_spec.input_attr == "name"
    assert name_spec.graphql_name == "name"
    assert name_spec.kind == SCALAR
    assert name_spec.source is None


# ---------------------------------------------------------------------------
# Aggregate schema-time diagnostics
# ---------------------------------------------------------------------------


def test_multiple_schema_time_problems_aggregate_into_one_error() -> None:
    """Several bad fields surface in ONE ConfigurationError (not one-fix-rerun-per-field)."""
    register_products_types()

    class CustomField(serializers.Field[object, object, object, object]):
        @override
        def to_internal_value(self, data: object) -> object:  # never reached in conversion.
            return data

        @override
        def to_representation(self, value: object) -> object:  # never reached in conversion.
            return value

    class MultiBadSer(ModelSerializerBase[product_models.Item]):
        # A non-PK relation (unsupported) ...
        slug_rel: _SlugRelation[product_models.Category] = serializers.SlugRelatedField(
            slug_field="name",
            queryset=product_models.Category.objects.all(),
        )
        # ... and an unmapped custom field (unsupported) - two distinct problems.
        weird = CustomField()

        class Meta:
            model = product_models.Item
            fields = ("slug_rel", "weird")

    with pytest.raises(ConfigurationError) as exc:
        _build_serializer_inputs(MultiBadSer, guard_required=False)
    message = str(exc.value)
    # One aggregated error naming BOTH offending fields at once.
    assert "2 schema-time problem(s)" in message
    assert "slug_rel" in message
    assert "weird" in message


def test_single_schema_time_problem_raises_verbatim() -> None:
    """A SINGLE problem is raised verbatim (no aggregate header), preserving the precise message."""
    register_products_types()

    class OneBadSer(ModelSerializerBase[product_models.Item]):
        slug_rel: _SlugRelation[product_models.Category] = serializers.SlugRelatedField(
            slug_field="name",
            queryset=product_models.Category.objects.all(),
        )

        class Meta:
            model = product_models.Item
            fields = ("slug_rel",)

    with pytest.raises(ConfigurationError, match="PrimaryKeyRelatedField") as exc:
        _build_serializer_inputs(OneBadSer, guard_required=False)
    # No aggregate header for a single problem.
    assert "schema-time problem(s)" not in str(exc.value)


def test_generated_input_field_carries_drf_metadata_description() -> None:
    """A built input field carries the DRF ``help_text`` + constraint description."""

    class DescribedSer(serializers.Serializer[object]):
        # basedpyright: drf-stubs read this as an assignment to ``Field.label``; DRF's
        # ``SerializerMetaclass`` pops every declared field out of the class body, so it never is
        label = serializers.CharField(help_text="A label.", max_length=8)  # pyright: ignore[reportAssignmentType]

    cre, _, _, _ = _build_serializer_inputs(DescribedSer)
    (field,) = [
        f for f in get_object_definition(cre, strict=True).fields if f.python_name == "label"
    ]
    assert field.description is not None
    assert "A label." in field.description
    assert "max_length=8" in field.description


def test_injected_fields_subtract_from_create_required_guard() -> None:
    """A required field a narrowing drops but that is DECLARED injected does not raise."""
    ser = _required_field_serializer()
    # Dropping `required_scalar` (narrow to `maybe`) is fine when it is declared injected.
    guard_create_required_serializer_fields(
        ser,
        ("maybe",),
        injected_fields=("required_scalar",),
        field_map=get_serializer_for_schema(ser),
    )  # no raise


def test_dropped_required_not_injected_still_raises() -> None:
    """A dropped required field NOT declared injected STILL raises (the guard is not blanket)."""
    ser = _required_field_serializer()
    with pytest.raises(ConfigurationError, match="required_scalar"):
        guard_create_required_serializer_fields(
            ser,
            ("maybe",),
            injected_fields=("something_else",),
            field_map=get_serializer_for_schema(ser),
        )


# ---------------------------------------------------------------------------
# Shape debug/introspection registry
# ---------------------------------------------------------------------------


def test_describe_serializer_input_reports_shape() -> None:
    """``describe_serializer_input`` describes a built shape and returns ``None`` for an unknown name."""

    class SourceSer(serializers.Serializer[object]):
        display_name = serializers.CharField(source="name", help_text="Public display name.")

    _cre, cre_shape, _par, _par_shape = _build_serializer_inputs(SourceSer)
    description = describe_serializer_input(cre_shape.type_name)
    assert description is not None
    assert "serializer:" in description
    assert "operation: create" in description
    assert "name:" in description
    assert "display_name" in description  # a field appears in the description
    assert "source='name'" in description
    assert "description='Public display name.'" in description
    assert describe_serializer_input("NoSuchGeneratedInput") is None


@pytest.mark.parametrize(
    ("operation_kind", "suffix"),
    [(CREATE, "Input"), (PARTIAL, "PartialInput")],
)
def test_serializer_choice_enum_and_name_note_follow_the_operation(
    operation_kind: str,
    suffix: str,
) -> None:
    """A serializer-only choice enum takes its operation's canonical input name.

    ``describe_serializer_input`` reads the same operation-aware canonical name.
    """

    class ToneSer(serializers.Serializer[object]):
        tone = serializers.ChoiceField(choices=[("warm", "Warm"), ("cool", "Cool")])

    shapes = _build_serializer_inputs(ToneSer)
    input_cls, shape = shapes[2:] if operation_kind == PARTIAL else shapes[:2]
    inner = inner_type(field_map(input_cls)["tone"])
    assert isinstance(inner, StrawberryEnumDefinition)
    assert inner.name == f"ToneSer{suffix}ToneEnum"
    description = describe_serializer_input(shape.type_name)
    assert description is not None
    assert "canonical (the DEFAULT full shape)" in description


def test_materialize_collision_message_enriched_with_shape_description() -> None:
    """A distinct-class materialize collision enriches the error with the registered shape."""
    register_products_types()
    cre, shape = build_serializer_input_class(_item_serializer(), operation_kind="create")
    materialize_serializer_input_class(shape.type_name, cre)  # first: ok

    class OtherSer(serializers.Serializer[object]):
        different = serializers.CharField()

    other_cls, _other_shape = build_serializer_input_class(OtherSer, operation_kind="create")
    with pytest.raises(ConfigurationError) as exc:
        materialize_serializer_input_class(shape.type_name, other_cls)
    message = str(exc.value)
    assert "Shape registered under" in message
    assert "serializer:" in message


# ===========================================================================
# Opt-in nested serializer inputs
# ===========================================================================


def _nested_child_serializer() -> type[serializers.Serializer[object]]:
    """A plain nested serializer (two scalars) for the nested-input build tests."""

    class Child(serializers.Serializer[object]):
        code = serializers.CharField()
        note = serializers.CharField(required=False)

    return Child


def test_nested_serializer_config_defaults_and_root_import() -> None:
    """``NestedSerializerConfig`` is importable from the package root and defaults to all-None."""
    assert dsf.NestedSerializerConfig is NestedSerializerConfig
    config = NestedSerializerConfig()
    assert config.fields is None
    assert config.exclude is None
    assert config.optional_fields is None
    assert config.nested_fields is None


@pytest.mark.parametrize("kind", [set, frozenset])
def test_nested_serializer_config_sorts_unordered_name_keys_and_refuses_unordered_fields(
    kind: type[set[str] | frozenset[str]],
) -> None:
    """A nested config's ``exclude`` / ``optional_fields`` accept a set; its ``fields`` refuses one.

    ``exclude`` and ``optional_fields`` only name fields, so a set is stored sorted by
    ``canonical_sort_key`` (``scrambled`` iterates out of that order in this process, so
    storing the hash order fails the row). ``fields`` order is the nested input's field
    order, so a set there raises.
    """
    declared = scrambled(
        kind,
        (
            "name",
            "description",
            "category",
            "attachment",
            "is_private",
        ),
    )

    config = NestedSerializerConfig(exclude=declared, optional_fields=declared)

    assert config.exclude == tuple(canonical_order(declared))
    assert config.optional_fields == tuple(canonical_order(declared))
    with pytest.raises(ConfigurationError, match="ordered sequence of field name strings"):
        NestedSerializerConfig(fields=declared)


def test_nested_single_field_builds_recursive_input() -> None:
    """A single opted-in nested serializer field builds a nested input class + records nested_specs."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        title = serializers.CharField()
        detail = child()

    cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig()},
    )
    fields = field_map(cls)
    assert set(fields) == {"title", "detail"}
    detail_spec = next(s for s in shape.field_specs if s.target_name == "detail")
    assert detail_spec.kind == NESTED_SINGLE
    assert detail_spec.nested_specs is not None
    assert [s.target_name for s in detail_spec.nested_specs] == ["code", "note"]


def test_nested_multi_field_builds_list_of_nested_input() -> None:
    """A ``many=True`` opted-in nested serializer builds a ``list[<nested>]`` field (kind nested_multi)."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        title = serializers.CharField()
        items = child(many=True)

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"items": NestedSerializerConfig()},
    )
    items_spec = next(s for s in shape.field_specs if s.target_name == "items")
    assert items_spec.kind == NESTED_MULTI
    assert items_spec.nested_specs is not None
    assert [s.target_name for s in items_spec.nested_specs] == ["code", "note"]


def test_nested_update_input_keeps_a_client_assigned_primary_key() -> None:
    """A nested level of an update input keeps its rows' primary key.

    Only the root update input leaves the key out (its ``id`` argument names the row); a
    nested level's rows are written by the consumer's own ``update()``, which may name
    each nested row by its key, so the nested ``Edition`` input keeps ``isbn_13``.
    """

    class EditionChild(ModelSerializerBase[library_models.Edition]):
        class Meta:
            model = library_models.Edition
            fields = ("isbn_13", "imprint")

    class Parent(serializers.Serializer[object]):
        title = serializers.CharField()
        editions = EditionChild(many=True)

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind=PARTIAL,
        nested_configs={"editions": NestedSerializerConfig()},
    )

    editions_spec = next(s for s in shape.field_specs if s.target_name == "editions")
    assert editions_spec.nested_specs is not None
    assert [s.target_name for s in editions_spec.nested_specs] == ["isbn_13", "imprint"]


def test_nested_config_narrows_nested_fields() -> None:
    """``NestedSerializerConfig(fields=...)`` narrows the NESTED input's field set."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig(fields=("code",))},
    )
    detail_spec = next(s for s in shape.field_specs if s.target_name == "detail")
    assert detail_spec.nested_specs is not None
    assert [s.target_name for s in detail_spec.nested_specs] == ["code"]


@pytest.mark.parametrize("operation", ["create", "update"])
def test_build_serializer_inputs_materializes_one_shot_nested_selectors(operation: str) -> None:
    """A nested public Meta selector survives class validation and the final input build."""
    register_products_types()
    child = _nested_child_serializer()

    class Parent(ModelSerializerBase[product_models.Category]):
        detail = child()

        class Meta:
            model = product_models.Category
            fields = ("name", "detail")

        @override
        def create(self, validated_data: dict[str, object]) -> NoReturn:
            raise AssertionError("schema discovery must not execute the consumer write")

        @override
        def update(
            self,
            instance: product_models.Category,
            validated_data: dict[str, object],
        ) -> NoReturn:
            raise AssertionError("schema discovery must not execute the consumer write")

    selected_operation = operation

    class ConsumerMutation(SerializerMutation):
        class Meta:
            serializer_class = Parent
            operation = selected_operation
            nested_fields = {"detail": NestedSerializerConfig(fields=iter(("code",)))}

    dsf.finalize_django_types()
    input_cls = ConsumerMutation._input_class
    assert input_cls is not None
    assert set(field_map(input_cls)) == {"name", "detail"}
    nested_cls = inner_type(field_map(input_cls)["detail"])
    assert isinstance(nested_cls, type)
    assert set(field_map(nested_cls)) == {"code"}


def test_nested_config_deeper_nesting_opts_in_grandchild() -> None:
    """A ``NestedSerializerConfig.nested_fields`` opts a DEEPER nested serializer in."""

    class Grand(serializers.Serializer[object]):
        leaf = serializers.CharField()

    class Child(serializers.Serializer[object]):
        code = serializers.CharField()
        grand = Grand()

    class Parent(serializers.Serializer[object]):
        child = Child()

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={
            "child": NestedSerializerConfig(nested_fields={"grand": NestedSerializerConfig()}),
        },
    )
    child_spec = next(s for s in shape.field_specs if s.target_name == "child")
    assert child_spec.nested_specs is not None
    grand_spec = next(s for s in child_spec.nested_specs if s.target_name == "grand")
    assert grand_spec.kind == NESTED_SINGLE
    assert grand_spec.nested_specs is not None
    assert [s.target_name for s in grand_spec.nested_specs] == ["leaf"]


def test_nested_field_without_opt_in_still_rejects() -> None:
    """A nested serializer field NOT named in ``nested_configs`` fails loud (nesting is opt-in only)."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    with pytest.raises(ConfigurationError, match="opt-in only"):
        build_serializer_input_class(Parent, operation_kind="create")


def test_nested_cycle_guard_fails_loud() -> None:
    """A self-nesting serializer (a class re-entering the recursion path) fails loud."""

    class SelfNest(serializers.Serializer[object]):
        x = serializers.CharField()

        @override
        def get_fields(self) -> dict[str, DRFField]:
            fields: dict[str, DRFField] = base_fields(super())
            fields["me"] = SelfNest()
            return fields

    with pytest.raises(ConfigurationError, match="cycle"):
        build_serializer_input_class(
            SelfNest,
            operation_kind="create",
            nested_configs={"me": NestedSerializerConfig()},
        )


def test_nested_depth_guard_fails_loud(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nesting deeper than ``_NESTED_MAX_DEPTH`` (distinct serializers, no cycle) fails loud."""
    monkeypatch.setattr(serializer_inputs, "_NESTED_MAX_DEPTH", 1)

    class Inner(serializers.Serializer[object]):
        y = serializers.CharField()

    class Outer(serializers.Serializer[object]):
        inner = Inner()

    with pytest.raises(ConfigurationError, match="maximum nesting depth"):
        build_serializer_input_class(
            Outer,
            operation_kind="create",
            nested_configs={"inner": NestedSerializerConfig()},
        )


def test_nested_config_key_not_in_effective_set_raises() -> None:
    """A ``nested_fields`` key naming a field NOT in the effective set fails loud."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    with pytest.raises(ConfigurationError) as exc:
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            nested_configs={"ghost": NestedSerializerConfig()},
        )
    assert str(exc.value) == (
        "SerializerMutation for Parent declares nested_fields for 'ghost', which is not in "
        "the effective input set (unknown, read-only, or narrowed away by Meta.fields / "
        "Meta.exclude)."
    )


def test_nested_config_key_naming_scalar_raises() -> None:
    """A ``nested_fields`` key naming a SCALAR (not a nested serializer) fails loud."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        title = serializers.CharField()
        detail = child()

    with pytest.raises(ConfigurationError, match="not a nested serializer"):
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            nested_configs={"title": NestedSerializerConfig(), "detail": NestedSerializerConfig()},
        )


def test_identical_nested_shape_dedupes_to_one_class() -> None:
    """Two builds of the same nested shape resolve the nested input to ONE cached class object."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    first, _ = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig()},
    )
    second, _ = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig()},
    )
    # The nested field annotation resolves to the SAME cached nested class (the dedupe cache hit).
    first_nested = field_map(first)["detail"].type
    second_nested = field_map(second)["detail"].type

    def _unwrap(t: object) -> object:
        return getattr(t, "of_type", t)

    assert _unwrap(first_nested) is _unwrap(second_nested)


def test_distinct_nested_shapes_yield_distinct_top_names() -> None:
    """Nested-config-only differences over ONE parent and child give distinct top names."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    first, shape_a = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig(fields=("code",))},
    )
    second, shape_b = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig(fields=("code", "note"))},
    )
    assert shape_a.type_name != shape_b.type_name
    first_nested = inner_type(field_map(first)["detail"])
    second_nested = inner_type(field_map(second)["detail"])
    assert isinstance(first_nested, type)
    assert isinstance(second_nested, type)
    assert set(field_map(first_nested)) == {"code"}
    assert set(field_map(second_nested)) == {"code", "note"}


def test_build_serializer_inputs_threads_nested_into_both_shapes() -> None:
    """``_build_serializer_inputs`` threads ``nested_configs`` into BOTH the create + partial shapes."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    create_cls, create_shape, partial_cls, partial_shape = _build_serializer_inputs(
        Parent,
        guard_required=False,
        nested_configs={"detail": NestedSerializerConfig()},
    )
    assert "detail" in field_map(create_cls)
    assert "detail" in field_map(partial_cls)
    assert (
        next(s for s in create_shape.field_specs if s.target_name == "detail").kind
        == NESTED_SINGLE
    )
    assert (
        next(s for s in partial_shape.field_specs if s.target_name == "detail").kind
        == NESTED_SINGLE
    )


def test_describe_serializer_input_reports_nested_fields() -> None:
    """``describe_serializer_input`` lists a nested field's own child field names."""
    child = _nested_child_serializer()

    class Parent(serializers.Serializer[object]):
        detail = child()

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"detail": NestedSerializerConfig()},
    )
    description = describe_serializer_input(shape.type_name)
    assert description is not None
    assert "kind=nested_single" in description
    assert "nested_fields=[code, note]" in description


def test_input_build_skips_read_only_nested_serializer() -> None:
    """The input build does NOT descend into a read-only nested serializer.

    A read-only nested output serializer whose ``get_fields()`` raises if read must not break
    the build - it never produces an input field, so its ``.fields`` is never materialized.
    """

    class RaisingChild(serializers.Serializer[object]):
        @override
        def get_fields(self) -> NoReturn:
            raise RuntimeError("child fields should not be read")

    class Parent(serializers.Serializer[object]):
        name = serializers.CharField()
        child = RaisingChild(read_only=True)

    # No RuntimeError: the read-only nested field is dropped before the walk reads it.
    _cls, shape = build_serializer_input_class(Parent, operation_kind="create")
    assert [spec.target_name for spec in shape.field_specs] == ["name"]


def test_unopted_nested_raising_child_reports_the_opt_in_error() -> None:
    """An UNOPTED nested field is NOT descended into - a raising ``get_fields()`` is never read.

    Reading an unopted, context-sensitive child would raise a misleading "opted in via
    Meta.nested_fields..." materialization error, shadowing the canonical opt-in error the
    field walk (``build_serializer_input_class``) raises.
    """

    class RaisingChild(serializers.Serializer[object]):
        @override
        def get_fields(self) -> NoReturn:
            raise RuntimeError("unopted nested child fields must not be read")

    class Parent(serializers.Serializer[object]):
        name = serializers.CharField()
        child = RaisingChild()  # writable but NOT opted in

    # The canonical opt-in error surfaces from the field walk, not the materialization wrap.
    with pytest.raises(ConfigurationError, match="opt-in only"):
        build_serializer_input_class(Parent, operation_kind="create")


def test_nested_source_axis_recorded_single_and_many() -> None:
    """A nested field with ``source=`` records the normalized source axis."""

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    class ParentSingle(serializers.Serializer[object]):
        renamed = Inner(source="actual")

    _cls, shape = build_serializer_input_class(
        ParentSingle,
        operation_kind="create",
        nested_configs={"renamed": NestedSerializerConfig()},
    )
    assert next(s for s in shape.field_specs if s.target_name == "renamed").source == "actual"

    class ParentMany(serializers.Serializer[object]):
        renamed = Inner(source="actual", many=True)

    _cls2, shape2 = build_serializer_input_class(
        ParentMany,
        operation_kind="create",
        nested_configs={"renamed": NestedSerializerConfig()},
    )
    assert next(s for s in shape2.field_specs if s.target_name == "renamed").source == "actual"


def test_nested_dotted_source_rejected() -> None:
    """A nested field with a dotted source / ``source='*'`` fails loud."""

    class Inner(serializers.Serializer[object]):
        x = serializers.CharField()

    class Parent(serializers.Serializer[object]):
        renamed = Inner(source="a.b")

    with pytest.raises(ConfigurationError, match="dotted source"):
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            nested_configs={"renamed": NestedSerializerConfig()},
        )


_NESTED_REQUEST_READ_MESSAGE = (
    "Could not read .fields from nested serializer 'RequestChild' under no-arg construction: "
    "KeyError: 'request'. Nested serializer fields are read at schema build, where no request "
    "exists and the serializer context is empty. A nested serializer opted in via "
    "Meta.nested_fields must expose a stable, request-independent no-arg .fields (override "
    "get_serializer_for_schema() on the mutation to return a stable field map)."
)


def _request_reading_nested_parent() -> type[serializers.Serializer[object]]:
    """A parent serializer whose nested child's ``get_fields()`` reads ``self.context["request"]``."""

    class RequestChild(serializers.Serializer[object]):
        @override
        def get_fields(self) -> dict[str, DRFField]:
            user = read_attr(dict_of(self.context)["request"], "user")
            return {"a": serializers.CharField(default=str(user))}

    class Parent(serializers.Serializer[object]):
        child = RequestChild()

    return Parent


def test_nested_request_reading_get_fields_is_configuration_error_from_input_build() -> None:
    """The input build names the override for a nested ``get_fields()`` reading the request.

    The field walk reports the failure under the nested field's name.
    """
    with pytest.raises(ConfigurationError) as exc:
        build_serializer_input_class(
            _request_reading_nested_parent(),
            operation_kind="create",
            nested_configs={"child": NestedSerializerConfig()},
        )
    assert str(exc.value) == f"child: {_NESTED_REQUEST_READ_MESSAGE}"


def test_read_nested_serializer_fields_chains_the_key_error() -> None:
    """The typed error carries the original ``KeyError`` as its cause."""
    child = bound_fields(_request_reading_nested_parent()())["child"]
    assert isinstance(child, serializers.Serializer)
    with pytest.raises(ConfigurationError) as exc:
        serializer_inputs.read_nested_serializer_fields(child)
    assert str(exc.value) == _NESTED_REQUEST_READ_MESSAGE
    cause = exc.value.__cause__
    assert type(cause) is KeyError
    assert cause.args == ("request",)


def test_nested_serializer_non_key_error_propagates_from_build() -> None:
    """A nested ``get_fields()`` failure other than ``KeyError`` propagates as itself."""

    class BrokenChild(serializers.Serializer[object]):
        @override
        def get_fields(self) -> NoReturn:
            raise RuntimeError("nested get_fields exploded")

    class Parent(serializers.Serializer[object]):
        child = BrokenChild()

    with pytest.raises(RuntimeError, match="nested get_fields exploded"):
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            nested_configs={"child": NestedSerializerConfig()},
        )


def test_nested_config_checks_accept_faithful_lazy_proxies() -> None:
    """A lazy proxy of an honest mapping / config still passes (the test is ``isinstance``)."""

    def load_mapping() -> dict[str, NestedSerializerConfig]:
        return {}

    def load_config() -> NestedSerializerConfig:
        return NestedSerializerConfig()

    class Child(serializers.Serializer[object]):
        name = serializers.CharField()

    class Parent(serializers.Serializer[object]):
        child = Child()

    require_nested_fields_mapping("M", SimpleLazyObject(load_mapping))
    config = SimpleLazyObject(load_config)
    effective = dict(bound_fields(Parent()))
    proven = _proven_nested_configs(Parent, effective, {"child": config})
    assert list(proven) == ["child"]
    assert proven["child"][0] is config
    assert proven["child"][1] is effective["child"]


def test_build_serializer_input_class_rejects_non_nested_config_items() -> None:
    """build_serializer_input_class raises ConfigurationError when a nested_config item is invalid."""

    class Child(serializers.Serializer[object]):
        x = serializers.CharField()

    class Parent(serializers.Serializer[object]):
        child = Child()

    with pytest.raises(ConfigurationError, match="must be a NestedSerializerConfig"):
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            # basedpyright: the non-config item is the hostile input under test;
            # build_serializer_input_class types the parameter as Mapping[str, NestedSerializerConfig]
            nested_configs={"child": "not_a_config"},  # pyright: ignore[reportArgumentType]
        )


def test_resolve_injected_field_specs_unknown_field_raises_configuration_error() -> None:
    """resolve_injected_field_specs raises ConfigurationError when an injected field is missing."""

    class S(serializers.Serializer[object]):
        a = serializers.CharField()

    field_map = dict(bound_fields(S()))
    with pytest.raises(ConfigurationError, match="not in the serializer's schema-time field map"):
        resolve_injected_field_specs(S, field_map, ("non_existent",), operation_kind=CREATE)


def _name_optional_name_input(
    serializer: type[DRFSerializer],
    specs: tuple[InputFieldSpec, ...],
) -> str:
    """The create input name ``serializer`` takes over ``specs`` with ``name`` declared optional."""
    return serializer_input_type_name(
        serializer,
        CREATE,
        is_full_shape=False,
        field_specs=specs,
        optional_fields=frozenset({"name"}),
    )


def _plain_partial_input_name(
    _serializer: type[DRFSerializer],
    _specs: tuple[InputFieldSpec, ...],
) -> str:
    """The stable partial input name every already-optional update shape takes."""
    return "ItemSerPartialInput"


@pytest.mark.parametrize(
    ("operation", "expected_name", "category_default"),
    [
        pytest.param("create", _name_optional_name_input, MISSING, id="create"),
        pytest.param("update", _plain_partial_input_name, UNSET, id="update"),
    ],
)
def test_build_serializer_inputs_preserves_optional_fields_one_shot_iterator(
    operation: str,
    expected_name: Callable[[type[DRFSerializer], tuple[InputFieldSpec, ...]], str],
    category_default: object,
) -> None:
    """A one-shot public optional_fields declaration survives validation and finalization.

    The create input takes the name the package's own ``serializer_input_type_name``
    gives its fields with ``name`` declared optional, so the declaration reached the
    name; the update input, every field already optional, is the plain partial input.
    """
    register_products_types()
    serializer_cls = _item_serializer()
    selected_operation = operation

    class ConsumerMutation(SerializerMutation):
        class Meta:
            serializer_class = serializer_cls
            operation = selected_operation
            optional_fields = iter(("name",))

    dsf.finalize_django_types()
    input_cls = ConsumerMutation._input_class
    assert input_cls is not None
    fields = field_map(input_cls)
    assert is_optional(fields["name"])
    assert fields["name"].default_value is UNSET
    assert is_optional(fields["category_id"]) is (category_default is UNSET)
    assert fields["category_id"].default_value is category_default
    specs = tuple(ConsumerMutation._input_field_specs)
    assert input_cls.__name__ == expected_name(serializer_cls, specs)


def test_injected_choice_field_resolves_under_its_operation_name() -> None:
    """An injected choice field's enum takes the mutation's operation name, not the create one.

    The create input already holds ``AInputToneEnum`` (``warm`` / ``cool``); an update's
    injected ``tone`` over other choices resolves under ``APartialInputToneEnum``, so the
    create enum is neither reused nor refused as a conflicting twin.
    """

    class A(serializers.Serializer[object]):
        tone = serializers.ChoiceField(choices=[("warm", "Warm"), ("cool", "Cool")])

    class Hot(serializers.Serializer[object]):
        tone = serializers.ChoiceField(choices=[("hot", "Hot")])

    build_serializer_input_class(A, operation_kind=CREATE)
    specs = resolve_injected_field_specs(
        A,
        dict(bound_fields(Hot())),
        ("tone",),
        operation_kind=PARTIAL,
    )
    assert [spec.target_name for spec in specs] == ["tone"]
    assert "APartialInputToneEnum" in _SERIALIZER_CHOICE_ENUMS


def test_validate_nested_config_keys_not_a_mapping() -> None:
    """A non-mapping ``Meta.nested_fields`` is a ConfigurationError, not a silent skip."""

    class S(serializers.Serializer[object]):
        pass

    with pytest.raises(ConfigurationError, match="must be a mapping"):
        # basedpyright: the non-mapping config is the hostile input under test;
        # validate_nested_config_keys types the parameter as Mapping[str, NestedSerializerConfig]
        validate_nested_config_keys(S, {}, ["not_a_mapping"])  # pyright: ignore[reportArgumentType]


def test_build_nested_serializer_spec_child_fields_configuration_error() -> None:
    class BrokenChild(serializers.Serializer[object]):
        @property
        @override
        # basedpyright: the hostile shape under test, a ``fields`` property whose read raises; the
        # checker rejects any property overriding a base class attribute
        def fields(self) -> NoReturn:  # pyright: ignore[reportIncompatibleVariableOverride]
            raise ConfigurationError("Explicit config error in child fields")

    class Parent(serializers.Serializer[object]):
        child = BrokenChild()

    with pytest.raises(ConfigurationError) as exc:
        build_serializer_input_class(
            Parent,
            operation_kind="create",
            nested_configs={"child": NestedSerializerConfig()},
        )
    # The WHOLE message, never a substring of it: a nested ConfigurationError propagates
    # UNWRAPPED under the field-name aggregation prefix, and the only way to see the
    # difference is equality - a wrap in the generic read failure still contains the text.
    assert str(exc.value) == "child: Explicit config error in child fields"


def test_runtime_validated_data_fields_defaults_and_supplied() -> None:
    """runtime_validated_data_fields excludes read_only and includes supplied/defaulted fields."""

    class SampleSer(serializers.Serializer[object]):
        req = serializers.CharField()
        opt_def = serializers.CharField(default="default_val")
        ro = serializers.CharField(read_only=True)

    fields = dict(bound_fields(SampleSer()))
    res1 = runtime_validated_data_fields(fields, supplied_fields={"req"}, apply_defaults=False)
    assert set(res1) == {"req"}

    res2 = runtime_validated_data_fields(fields, supplied_fields={"req"}, apply_defaults=True)
    assert set(res2) == {"req", "opt_def"}


def test_raise_writable_source_ownership_errors_clean() -> None:
    """raise_writable_source_ownership_errors is a no-op when sources are unique and non-star."""
    raise_writable_source_ownership_errors(
        "TestMutation",
        {"a": "source_a", "b": "source_b"},
        model=None,
    )


def test_resolve_optional_fields_unknown_field_raises() -> None:
    """resolve_optional_fields raises ConfigurationError when optional_fields names an absent field."""

    class S(serializers.Serializer[object]):
        name = serializers.CharField()

    with pytest.raises(ConfigurationError, match="not in the effective input set"):
        resolve_optional_fields(S, ("unknown_field",), ("name",))


def test_resolve_injected_field_specs_valid() -> None:
    """resolve_injected_field_specs returns InputFieldSpecs for declared injected fields."""

    class InjectedSer(serializers.Serializer[object]):
        injected_str = serializers.CharField()
        injected_int = serializers.IntegerField()

    field_map = dict(bound_fields(InjectedSer()))
    assert resolve_injected_field_specs(InjectedSer, field_map, None, operation_kind=CREATE) == []
    assert resolve_injected_field_specs(InjectedSer, field_map, (), operation_kind=CREATE) == []

    specs = resolve_injected_field_specs(
        InjectedSer,
        field_map,
        ("injected_str", "injected_int"),
        operation_kind=CREATE,
    )
    assert len(specs) == 2
    assert specs[0].target_name == "injected_str"
    assert specs[1].target_name == "injected_int"


def test_serializer_input_type_name_refuses_non_ascii_serializer_name() -> None:
    """A serializer name outside GraphQL's Name grammar cannot mint its input name.

    The generated name rides the raw serializer ``__name__`` base (the
    descriptor tokens and digests are ASCII-safe by construction); without
    the refusal it escapes schema construction as a raw ``GraphQLError``.
    """
    cafe_serializer = type(
        "Caf\u00e9ProbeSerializer",
        (serializers.Serializer,),
        {"name": serializers.CharField(required=False)},
    )
    with pytest.raises(ConfigurationError) as raised:
        _ = serializer_input_type_name(cafe_serializer, CREATE, is_full_shape=True)
    assert str(raised.value) == (
        "Generated input type name for Caf\u00e9ProbeSerializer must be a valid GraphQL name; "
        "got 'Caf\u00e9ProbeSerializerInput'."
    )


# ---------------------------------------------------------------------------
# Unordered Meta.fields containers (process-deterministic generated names)
# ---------------------------------------------------------------------------


def test_set_valued_meta_fields_fail_loud_at_class_creation() -> None:
    """A set-valued ``SerializerMutation.Meta.fields`` fails loud at class creation.

    Regression: ``normalize_field_name_sequence`` accepted a set, and the
    serializer flavor's ``serializer_input_type_name`` concatenates per-field
    tokens in WALK order (the model / form flavors sort their name sets). The
    same declaration therefore generated DIFFERENT input type names - and SDL
    field orders - under different ``PYTHONHASHSEED`` values: the committed SDL
    was not reproducible and the materialize ledger could not be relied on
    across processes.
    """
    register_products_types()
    serializer_cls = _item_serializer()

    with pytest.raises(ConfigurationError, match="ordered sequence of field name strings"):

        @definition_raises
        class CreateItem(SerializerMutation):
            class Meta:
                serializer_class = serializer_cls
                operation = "create"
                fields = {"name", "category"}


def test_set_valued_builder_fields_fail_loud() -> None:
    """The isolated builder entry rejects a set-valued ``fields=`` for the same reason."""
    register_products_types()
    serializer_class = _item_serializer()

    with pytest.raises(ConfigurationError, match="ordered sequence of field name strings"):
        _build_serializer_inputs(serializer_class, fields={"name", "category"})


def _favorite_genre(source: str | None = None) -> DRFField:
    """An optional ``Genre`` relation over the ``to_field`` key, bound to ``source`` if given."""
    queryset = Genre.objects.all()
    relation: _PkRelation[Genre] = (
        serializers.PrimaryKeyRelatedField(queryset=queryset, allow_null=True, required=False)
        if source is None
        else serializers.PrimaryKeyRelatedField(
            queryset=queryset,
            allow_null=True,
            required=False,
            source=source,
        )
    )
    return relation


def _top_level_relation_specs(profile: type[DRFSerializer]) -> tuple[InputFieldSpec, ...]:
    """The field specs of a create input built over ``profile`` itself."""
    _cls, shape = build_serializer_input_class(profile, operation_kind="create")
    return shape.field_specs


def _nested_relation_specs(profile: type[DRFSerializer]) -> tuple[InputFieldSpec, ...]:
    """The nested field specs of ``profile`` built one level under a parent create input."""

    class Parent(serializers.Serializer[object]):
        title = serializers.CharField()
        profile_detail = profile()

    _cls, shape = build_serializer_input_class(
        Parent,
        operation_kind="create",
        nested_configs={"profile_detail": NestedSerializerConfig()},
    )
    nested_spec = next(s for s in shape.field_specs if s.target_name == "profile_detail")
    assert nested_spec.nested_specs is not None
    return nested_spec.nested_specs


@pytest.mark.parametrize(("name", "source"), [("favorite_genre", None), ("fav", "favorite_genre")])
@pytest.mark.parametrize(
    "relation_specs",
    [
        pytest.param(_top_level_relation_specs, id="top-level"),
        pytest.param(_nested_relation_specs, id="nested"),
    ],
)
def test_relation_spec_records_the_column_a_to_field_relation_stores(
    name: str,
    source: str | None,
    relation_specs: Callable[[type[DRFSerializer]], tuple[InputFieldSpec, ...]],
) -> None:
    """A relation into a ``to_field`` key records the stored column; a pk-keyed one records none.

    ``PatronProfile.favorite_genre`` stores ``Genre.name``, so its spec carries
    ``key_attname="name"`` under its own name or a renamed ``source``, at every nesting
    depth (the nested level resolves the column against its own ``Meta.model``); ``patron``
    stores the patron pk and records ``None``.
    """

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    class PatronType(DjangoType):
        class Meta:
            model = library_models.Patron
            fields = ("id", "name")

    del GenreType, PatronType
    profile = _profile_serializer(**{name: _favorite_genre(source), "patron": _patron_key()})
    specs = relation_specs(profile)

    assert {spec.target_name: spec.key_attname for spec in specs if spec.related_model} == {
        name: "name",
        "patron": None,
    }


@pytest.mark.parametrize(
    ("annotation", "text"),
    [
        (int, "<class 'int'>"),
        (strawberry.ID, "strawberry.scalars.ID"),
        (int | None, "int | None"),
        (models.Model | None, "django.db.models.base.Model | None"),
        (strawberry.ID | None, "typing.Optional[strawberry.scalars.ID]"),
        (list[strawberry.ID] | None, "list[strawberry.scalars.ID] | None"),
        (list[strawberry.ID | None], "list[typing.Optional[strawberry.scalars.ID]]"),
        (int | strawberry.ID | None, "typing.Union[int, strawberry.scalars.ID, NoneType]"),
        (int | str | None, "int | str | None"),
        (dict[str, list[int]] | None, "dict[str, list[int]] | None"),
        (tuple[int, ...], "tuple[int, ...]"),
    ],
)
def test_annotation_repr_is_the_same_text_on_every_python(annotation: object, text: str) -> None:
    """The text hashed into a narrowed input type's name does not move with the interpreter.

    Python 3.14 prints ``strawberry.ID | None`` where 3.10 to 3.13 print
    ``typing.Optional[strawberry.scalars.ID]``; a name digest over ``repr`` renamed
    the generated input type on upgrade.
    """
    assert serializer_inputs._annotation_repr(annotation) == text

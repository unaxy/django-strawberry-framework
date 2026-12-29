"""DRF serializer-field -> Strawberry input conversion + the per-input-field reverse map.

Maps each supported DRF ``serializers.Field`` to its Strawberry annotation, decode kind and
requiredness, and names the input attribute (spec-039 Decision 7).

It is NOT a parallel copy of the read-side scalar table. A field with a backing model column, found
through its ``source``, takes its annotation from the read-side ``models.Field`` converters in
``resolve_serializer_field``; a consumer-declared choice field keeps its own generated enum. The
two key spaces - DRF ``serializers.Field`` here, ``models.Field`` on the read side - stay strictly
separate.

Dispatch is ordered prechecks, then the registry's MRO walk, then a RAISING fallthrough. It is
deliberately NOT ``functools.singledispatch`` with a ``serializers.Field`` base case, which would
turn every unknown field into a silent ``String``. ``register_serializer_field_converter`` is the
consumer's way to add a scalar.

The input attribute comes from the DECLARED serializer field name, never from ``source``; the
``utils/inputs.py::InputFieldSpec`` this module returns carries the source as its own axis.
"""

from __future__ import annotations

import datetime
import decimal
import types
import typing
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from types import GenericAlias
from typing import TYPE_CHECKING, Any, NoReturn, TypeGuard, cast

import strawberry
from django.core.exceptions import ValidationError
from rest_framework import serializers

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import (
    annotate_queryset_relation,
    model_column_write_annotation,
    model_column_write_kind,
)
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import (
    build_enum_from_choices,
    choice_column_is_grouped,
    choice_column_values,
    choice_enum_name,
    convert_scalar,
    scalar_for_field,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._array_field import array_element_field
from django_strawberry_framework.utils._narrowing import (
    enum_value,
    is_class,
    is_concrete_field,
    optional_annotation,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.converters import (
    convert_with_mro,
    make_kind_converter,
)

# The four base kinds are the shared ones; ``NESTED_SINGLE`` / ``NESTED_MULTI`` below are
# serializer-only, and ``rest_framework/inputs.py`` owns their recursion.
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
    FieldConversionBase,
    InputFieldSpec,
    predicted_input_field_name,
)
from django_strawberry_framework.utils.relations import (
    field_by_attribute,
    non_pk_relation_key_attname,
    written_model_field,
)
from django_strawberry_framework.utils.typing import object_result

from .accessors import (
    child_relation_of,
    choices_of,
    declared_fields_of,
    is_serializer,
    list_child_of,
)

if TYPE_CHECKING:
    from enum import Enum
    from typing import TypeAlias

    from django.db import models

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

    # DRF's stub generics are invariant in every parameter, so the all-``Any``
    # parametrization is the stub's universal form for a field and a serializer
    # alike: a concrete instance argument (``object``, ``Model``) rejects a
    # consumer's ``ModelSerializer[Item]``.
    # basedpyright: drf-stubs' Field TypeVars are invariant; no other argument takes every field
    DRFField: TypeAlias = serializers.Field[Any, Any, Any, Any]  # pyright: ignore[reportExplicitAny]
    # basedpyright: drf-stubs' RelatedField TypeVars are invariant; no other argument takes
    # every relation field
    DRFRelatedField: TypeAlias = serializers.RelatedField[Any, Any, Any]  # pyright: ignore[reportExplicitAny]
    # basedpyright: invariant instance TypeVar; a consumer's ModelSerializer[Item] must be accepted
    DRFBaseSerializer: TypeAlias = serializers.BaseSerializer[Any]  # pyright: ignore[reportExplicitAny]
    # basedpyright: invariant instance TypeVar; a consumer's ModelSerializer[Item] must be accepted
    DRFSerializer: TypeAlias = serializers.Serializer[Any]  # pyright: ignore[reportExplicitAny]

NESTED_SINGLE: str = "nested_single"
NESTED_MULTI: str = "nested_multi"


@dataclass(kw_only=True, slots=True, eq=False)
class SerializerFieldConversion(FieldConversionBase):
    """The annotation + decode kind + required-ness ``convert_serializer_field`` returns.

    ``annotation`` is the Strawberry annotation of a SCALAR field, a ``list[...]`` included. A
    relation or file field carries ``annotation=None``: ``resolve_serializer_field`` finalizes it,
    where the backing column and the related primary ``DjangoType`` are known. ``required`` is the
    serializer field's own ``field.required``. The shared shape, with the ``kind=SCALAR`` default a
    consumer-registered converter relies on, is ``utils/inputs.py::FieldConversionBase``.
    """


SerializerFieldConverter = Callable[["DRFField"], SerializerFieldConversion]


def _scalar_converter(annotation: object) -> SerializerFieldConverter:
    """Return a converter emitting a ``SCALAR``-kind conversion for a fixed annotation.

    The built-in entries are CONVERTERS, not bare annotations, so the one registry holds a uniform
    ``field -> SerializerFieldConversion`` shape for built-in and consumer-registered fields.
    """
    return make_kind_converter(SerializerFieldConversion, SCALAR, annotation=annotation)


def _model_field_converter(field: DRFField) -> SerializerFieldConversion:
    """Map ``serializers.ModelField`` through its wrapped Django ``model_field``.

    The scalar is the wrapped field's own, resolved by the read-side ``scalar_for_field``, so a
    ``ModelField`` over an unsupported column fails loud THERE (never a silent ``String``).
    """
    return SerializerFieldConversion(
        annotation=scalar_for_field(require(read_attr(field, "model_field"), is_concrete_field)),
        kind=SCALAR,
        required=field.required,
    )


# Every entry is EXPLICIT (the no-catch-all contract, ``GOAL.md``). ``DurationField`` is ``str``
# because DRF renders a duration as Django's duration text and parses it back. ``DictField`` also
# covers its subclass ``HStoreField`` through the MRO walk.
_BUILTIN_SCALAR_CONVERTERS: dict[type[DRFField], SerializerFieldConverter] = {
    serializers.CharField: _scalar_converter(str),
    serializers.ChoiceField: _scalar_converter(str),
    serializers.IntegerField: _scalar_converter(int),
    serializers.FloatField: _scalar_converter(float),
    serializers.DecimalField: _scalar_converter(decimal.Decimal),
    serializers.BooleanField: _scalar_converter(bool),
    serializers.UUIDField: _scalar_converter(uuid.UUID),
    serializers.DateTimeField: _scalar_converter(datetime.datetime),
    serializers.DateField: _scalar_converter(datetime.date),
    serializers.TimeField: _scalar_converter(datetime.time),
    serializers.JSONField: _scalar_converter(strawberry.scalars.JSON),
    serializers.DictField: _scalar_converter(strawberry.scalars.JSON),
    serializers.IPAddressField: _scalar_converter(str),
    serializers.FilePathField: _scalar_converter(str),
    serializers.DurationField: _scalar_converter(str),
    serializers.ModelField: _model_field_converter,
}

# The LIVE registry: built-ins plus consumer registrations, which persist for the process and are
# NOT reset by ``registry.clear()``.
_SERIALIZER_FIELD_CONVERTERS: dict[type[DRFField], SerializerFieldConverter] = dict(
    _BUILTIN_SCALAR_CONVERTERS,
)


_CONVERT_FILE: SerializerFieldConverter = make_kind_converter(SerializerFieldConversion, FILE)


def _is_field_class(value: object) -> TypeGuard[type[DRFField]]:
    """Whether ``value`` is a ``serializers.Field`` subclass."""
    return is_class(value) and issubclass(value, serializers.Field)


def _registered_field_class(field_class: object, converter: object) -> type[DRFField]:
    """Return ``field_class`` as a ``serializers.Field`` subclass; raise on it or a bad ``converter``.

    A ``converter`` is bad when it is not callable.

    The annotations are the contract; these checks are the boundary for a caller with no
    type checker, per GOAL.md "Trust boundary": configuration is validated at registration.
    """
    if not _is_field_class(field_class):
        raise ConfigurationError(
            "register_serializer_field_converter: field_class must be a serializers.Field "
            f"subclass; got {field_class!r}.",
        )
    if not callable(converter):
        raise ConfigurationError(
            f"register_serializer_field_converter: converter for {field_class.__name__!r} "
            f"must be a callable(field) -> SerializerFieldConversion; got "
            f"{converter!r}.",
        )
    return field_class


def register_serializer_field_converter(
    field_class: type[object],
    converter: SerializerFieldConverter,
    *,
    override: bool = False,
) -> None:
    """Register a scalar converter for the field class.

    Built-in field prechecks run first. For fields that reach the registry, the nearest registered
    class in the field's MRO supplies the converter. ``converter`` is a
    ``callable(field) -> SerializerFieldConversion`` returning
    ``SerializerFieldConversion(annotation=<scalar>, required=field.required)`` (``kind`` defaults
    to ``SCALAR``).

    ``field_class`` must be a ``serializers.Field`` subclass; re-registering an already-registered
    class raises unless ``override=True``, so a typo or a double registration never silently
    shadows. The registration persists for the process.
    """
    field_class = _registered_field_class(field_class, converter)
    if field_class in _SERIALIZER_FIELD_CONVERTERS and not override:
        raise ConfigurationError(
            f"A serializer-field converter is already registered for {field_class.__name__!r}; "
            "pass override=True to replace it, or register a distinct subclass.",
        )
    _SERIALIZER_FIELD_CONVERTERS[field_class] = converter


# Keyed by the generated GraphQL name, declared model-backed choices included; the read registry
# keys column enums by ``(model, field_name)``. ``registry.clear()`` empties it.
_SERIALIZER_CHOICE_ENUMS: dict[str, type[Enum]] = {}


register_subsystem_clear(_SERIALIZER_CHOICE_ENUMS.clear, owner="rest_framework.choice_enums")


def is_nested_serializer_field(field: DRFField) -> TypeGuard[DRFBaseSerializer]:
    """Return whether ``field`` is a nested ``Serializer`` / ``ListSerializer``.

    Both are ``serializers.BaseSerializer`` subclasses. ``rest_framework/inputs.py`` asks this
    BEFORE calling ``resolve_serializer_field``, which refuses a nested field, to route an opted-in
    one to the recursive build.
    """
    return isinstance(field, serializers.BaseSerializer)


def nested_serializer_child(
    field: DRFField,
) -> tuple[DRFSerializer, bool]:
    """Return ``(child_serializer_instance, many)`` for a nested serializer field.

    A ``ListSerializer`` (``many=True``) carries the item serializer on ``.child``; a plain nested
    ``Serializer`` IS the item serializer. The returned instance's ``.fields`` are the nested
    input's schema-time field map.
    """
    # The supported nested shapes are a ``Serializer`` item (``many=True`` builds a
    # ``ListSerializer`` around one); any other child fails loud at its guarded ``.fields`` read.
    if isinstance(field, serializers.ListSerializer):
        return cast("DRFSerializer", list_child_of(field)), True
    return cast("DRFSerializer", field), False


def _bound_field_name(field: DRFField) -> str:
    """Return the exact string spelling of a bound serializer field's name.

    DRF types ``Field.field_name`` optional because ``bind`` sets it. A field read off a
    serializer's ``.fields`` is always bound; an unbound one raises ``TypeError``.
    """
    return introspection.text(require_instance(field.field_name, str))


def _reject_nested_serializer(field: DRFField) -> NoReturn:
    """Raise for a nested ``Serializer`` / ``ListSerializer`` field NOT explicitly opted in.

    Nested serializer writes are OPT-IN ONLY: a nested serializer has no flat scalar / id input
    shape. ``rest_framework/inputs.py`` builds a field named in ``Meta.nested_fields`` before this
    converter is reached. The opt-in the message names is spelled for the level holding the field
    (``_nested_fields_opt_in``).
    """
    raise ConfigurationError(
        f"Serializer field {field.field_name!r} is a nested "
        f"{type(field).__name__}; nested serializer writes are opt-in only. Declare it in "
        f"the mutation's {_nested_fields_opt_in(field)} - or model the relation with a "
        "PrimaryKeyRelatedField.",
    )


def _nested_fields_opt_in(holder: object) -> str:
    """Describe the nested write method and how to opt in at the field's own level.

    A field of an opted-in nested serializer is opted in through the enclosing field's
    ``NestedSerializerConfig(nested_fields=...)``, so every enclosing nested field wraps the
    entry. DRF binds a ``many=True`` item inside its ``ListSerializer`` under the empty name,
    and the root serializer has no parent, so neither adds a level.
    """
    spelling = f"{{{getattr(holder, 'field_name', None)!r}: NestedSerializerConfig(...)}}"
    enclosing: object = getattr(holder, "parent", None)
    outer: object = getattr(enclosing, "parent", None)
    while outer is not None:
        name: object = getattr(enclosing, "field_name", None)
        if name:
            spelling = f"{{{name!r}: NestedSerializerConfig(nested_fields={spelling})}}"
        enclosing = outer
        outer = getattr(enclosing, "parent", None)
    return (
        f"Meta.nested_fields ({spelling}) - the serializer must implement "
        "create()/update() for the nested write"
    )


def _reject_unsupported_relation_field(field: DRFField) -> None:
    """Raise unless ``field`` is a PK relation (spec-039 Decision 7).

    Every relation input decodes to a PRIMARY KEY, so only ``PrimaryKeyRelatedField``, single or
    ``many=True``, can take it. A ``SlugRelatedField`` / ``HyperlinkedRelatedField`` / custom
    ``RelatedField`` expects a slug, a URL or its own representation, and accepting one would emit
    a GraphQL contract that silently misdecodes.
    """
    field_name = getattr(field, "field_name", None)
    if isinstance(field, serializers.ManyRelatedField):
        child = child_relation_of(field)
        if not isinstance(child, serializers.PrimaryKeyRelatedField):
            raise ConfigurationError(
                f"Serializer field {field_name!r} is a ManyRelatedField wrapping a "
                f"{type(child).__name__}; only PrimaryKeyRelatedField(many=True) is supported "
                "(the relation input decodes to a primary key). A slug / URL / custom related "
                "field has no pk-based input shape - model the relation with "
                "PrimaryKeyRelatedField(many=True), or, if the field is optional, drop it via "
                "Meta.fields / Meta.exclude.",
            )
        return
    if not isinstance(field, serializers.PrimaryKeyRelatedField):
        raise ConfigurationError(
            f"Serializer relation field {field_name!r} is a {type(field).__name__}; only "
            "PrimaryKeyRelatedField is supported (the relation input decodes to a primary key). "
            "A slug / URL / custom related field has no pk-based input shape - use a "
            "PrimaryKeyRelatedField, or, if the field is optional, drop it via Meta.fields / "
            "Meta.exclude.",
        )


def _list_child_conversion(field: serializers.ListField) -> SerializerFieldConversion:
    """Map a ``ListField`` to ``list[<scalar child>]``, or raise for a non-scalar child.

    The child is converted by ``convert_serializer_field``, so ``ListField(child=IntegerField())``
    is ``list[int]``. Only a scalar child is supported: a list of relation ids is
    ``PrimaryKeyRelatedField(many=True)``, a list of nested objects a ``many=True`` nested
    serializer opted in through ``Meta.nested_fields``, and a list of lists of either has no input
    shape, so its refusal names no remedy. Every refusal names the serializer field holding the
    list (``_list_holder``).
    """
    holder = _list_holder(field)
    field_name: object = getattr(holder, "field_name", None)
    outermost = holder is field
    shape = "is a ListField" if outermost else "nests a ListField"
    # drf-stubs: ``ListField.child: Field``.
    child: DRFField | None = getattr(field, "child", None)
    if child is None or type(child).__name__ == "_UnvalidatedField":
        raise ConfigurationError(
            f"Serializer field {field_name!r} {shape} with no explicit child field; "
            "a GraphQL list input requires a typed scalar child "
            "(e.g. ListField(child=serializers.CharField())).",
        )
    if isinstance(child, (serializers.RelatedField, serializers.ManyRelatedField)):
        remedy = (
            "Express a list of relation ids with PrimaryKeyRelatedField(many=True)."
            if outermost and not isinstance(child, serializers.ManyRelatedField)
            else "A list of lists of relation ids has no input shape."
        )
        raise ConfigurationError(
            f"Serializer field {field_name!r} {shape} whose child is a "
            f"{type(child).__name__} (a relation); only a scalar child is supported. {remedy}",
        )
    if is_nested_serializer_field(child):
        item, many = nested_serializer_child(child)
        item_name = type(item).__name__
        remedy = (
            f"Declare the field as {item_name}(many=True) and opt it in through the mutation's "
            f"{_nested_fields_opt_in(holder)}."
            if outermost and not many
            else "A list of lists of nested objects has no input shape."
        )
        raise ConfigurationError(
            f"Serializer field {field_name!r} {shape} whose child is a nested "
            f"{item_name}{'(many=True)' if many else ''}; only a scalar child is supported. "
            f"{remedy}",
        )
    child_conversion = convert_serializer_field(child)
    if child_conversion.kind != SCALAR or child_conversion.annotation is None:
        raise ConfigurationError(
            f"Serializer field {field_name!r} {shape} whose child "
            f"{type(child).__name__} does not resolve to a scalar annotation; only a "
            "scalar child is supported.",
        )
    return SerializerFieldConversion(
        annotation=_list_annotation(field, child_conversion.annotation),
        kind=SCALAR,
        required=field.required,
    )


def _list_holder(field: serializers.ListField) -> object:
    """Return the serializer field holding a ``ListField``: the list itself or an outer list.

    DRF binds a ``ListField``'s child under the empty name with the list as its ``parent``, so a
    list nested in another list is held by the outermost list, the field the serializer holds.
    """
    named: object = field
    while isinstance(parent := getattr(named, "parent", None), serializers.ListField):
        named = parent
    return named


def _list_annotation(field: serializers.ListField, element: object) -> object:
    """Return ``list[element]``, the element nullable when the ``ListField``'s child admits ``None``.

    ``ListField.to_internal_value`` runs each element through the child, which admits ``None`` on
    ``allow_null=True``, so the element type must carry it. The scalar-child conversion and the
    choice-child enum upgrade both take the element rule from here.
    """
    if list_child_of(field).allow_null:
        element = optional_annotation(element)
    return GenericAlias(list, (element,))


def _validate_scalar_conversion(conversion: object, field: DRFField) -> SerializerFieldConversion:
    """Check a registry converter's return before the input builder uses it.

    Relation and file kinds require framework-owned prechecks and metadata from
    the build site.
    """
    if not isinstance(conversion, SerializerFieldConversion):
        raise ConfigurationError(
            f"Registered serializer-field converter for {type(field).__name__!r} on field "
            f"{getattr(field, 'field_name', None)!r} must return "
            f"SerializerFieldConversion; got {introspection.kind(conversion)}.",
        )
    if conversion.kind != SCALAR:
        raise ConfigurationError(
            f"Registered serializer-field converter for {type(field).__name__!r} on field "
            f"{getattr(field, 'field_name', None)!r} must return a scalar "
            f"conversion; got kind {conversion.kind!r}.",
        )
    return conversion


def convert_serializer_field(field: DRFField) -> SerializerFieldConversion:
    """Map a DRF ``serializers.Field`` to its Strawberry annotation + decode kind.

    The dispatch is ``utils/converters.py::convert_with_mro``: the prechecks below in order, then
    the scalar registry's MRO walk; a field neither matches raises. The prechecks come first: a
    nested serializer is refused as one whatever is registered, and ``MultipleChoiceField`` never
    reaches the entry of the ``ChoiceField`` it subclasses. A relation or file kind carries
    ``annotation=None``, finalized at the build site.

    **Nullability:** the annotation is the BASE (non-nullable) one; the build site widens it. Only
    a ``ListField``'s element nullability, which follows its child's ``allow_null``, is encoded
    here. A choice field's ``str``, or the ``list[str]`` of a list of choices, is likewise only the
    base the build site upgrades to an enum; a ``FilePathField`` stays ``str``
    (``_enumerable_choice_source``).
    """
    return convert_with_mro(
        field,
        isinstance_prechecks=_SERIALIZER_PRECHECKS,
        scalar_registry=_SERIALIZER_FIELD_CONVERTERS,
        fallthrough_error_factory=_unsupported_serializer_field,
        validate_registry_result=_validate_scalar_conversion,
    )


def _convert_relation(field: DRFField) -> SerializerFieldConversion:
    """Convert a PK relation; a slug / URL / custom related field (or child) raises."""
    _reject_unsupported_relation_field(field)
    kind = RELATION_MULTI if isinstance(field, serializers.ManyRelatedField) else RELATION_SINGLE
    return SerializerFieldConversion(annotation=None, kind=kind, required=field.required)


_SERIALIZER_PRECHECKS = (
    (serializers.BaseSerializer, _reject_nested_serializer),
    ((serializers.ManyRelatedField, serializers.RelatedField), _convert_relation),
    (serializers.FileField, _CONVERT_FILE),
    (serializers.ListField, _list_child_conversion),
    (serializers.MultipleChoiceField, _scalar_converter(list[str])),
)


def _unsupported_serializer_field(field: DRFField) -> ConfigurationError:
    """Build the fail-loud ``ConfigurationError`` for an unmapped ``serializers.Field``.

    ``convert_with_mro`` raises it for an unregistered ``serializers.Field`` subclass with no
    supported ancestor, never a silent ``String``.
    """
    return ConfigurationError(
        f"Unsupported serializer field type {type(field).__name__!r} on serializer "
        f"field {getattr(field, 'field_name', None)!r}. convert_serializer_field has "
        "no mapping for it "
        "and no supported ancestor; register a converter for it with "
        "register_serializer_field_converter, or, if the field is optional, drop it via "
        "Meta.fields / Meta.exclude.",
    )


def _reject_relation_cardinality_mismatch(field: DRFField, column: ModelField) -> None:
    """Reject a serializer relation whose collection shape disagrees with its model relation.

    The input takes its cardinality from the Django column, DRF validates the serializer field's
    own. A consumer can legally declare ``PrimaryKeyRelatedField(many=True, source="category")``
    over a foreign key; unrefused, the schema would emit one id while DRF requires a list (and the
    reverse for the inverse mismatch).
    """
    serializer_many = isinstance(field, serializers.ManyRelatedField)
    model_many = model_column_write_kind(column) == RELATION_MULTI
    if serializer_many == model_many:
        return
    expected = "many=True" if model_many else "a single related object"
    actual = "many=True" if serializer_many else "a single related object"
    raise ConfigurationError(
        f"Serializer relation field {field.field_name!r} has a cardinality mismatch: it declares "
        f"{actual}, but its backing model relation {column.model.__name__}.{column.name} "
        f"requires {expected}. Align the "
        "serializer relation's many= shape with the model relation, or map the field to a "
        "serializer-only target with an explicit queryset.",
    )


def _reject_relation_column_source(field: DRFField, column: ModelField) -> None:
    """Reject a serializer relation bound to its forward relation's column, not the relation.

    Two spellings other than the relation's name reach a forward relation: its ``attname``
    (``source="category_id"``, or a declared ``category_id`` whose ``source`` defaults to its name)
    and, for a relation primary key, Django's ``pk`` alias. ``PrimaryKeyRelatedField`` validates to
    the related INSTANCE and DRF writes it under the source as spelled, so every create fails in
    Django's INSERT and an update leaves the instance in the column attribute. Binding ``source``
    to the relation keeps the declared name, and with it the GraphQL input name.
    """
    attname: str | None = getattr(column, "attname", None)
    source = field.source or _bound_field_name(field)
    if attname is None or column.name in (attname, source):
        return
    spelling = (
        "the column (attname)"
        if source == attname
        else f"the primary-key alias of the column (attname {attname!r})"
    )
    raise ConfigurationError(
        f"Serializer relation field {field.field_name!r} binds source {source!r}, {spelling} "
        f"of relation {column.model.__name__}.{column.name}. A "
        "PrimaryKeyRelatedField validates to the related instance, which DRF writes under the "
        f"source as spelled: Django cannot insert an instance into {source!r} (every create "
        "fails) and an update leaves the instance in that attribute. Bind the relation "
        f"instead: source={column.name!r} (the declared name, and so the GraphQL input name, "
        "stays).",
    )


def _reject_relation_query_name(field: DRFField, model: type[models.Model]) -> None:
    """Reject a relation whose ``source`` is a reverse relation's query name, not its accessor.

    DRF hands the validated instances on under the source, and ``Model(**kwargs)`` accepts a
    reverse relation's query name without setting anything, so the write would answer success
    with the relation dropped.
    """
    source = field.source or _bound_field_name(field)
    for relation in model._meta.related_objects:
        accessor = relation.get_accessor_name()
        if relation.name == source and accessor is not None:
            raise ConfigurationError(
                f"Serializer relation field {field.field_name!r} binds source {source!r}, the "
                f"query name of a reverse relation of {model.__name__}, which a write drops "
                f"without an error. Bind the relation by its accessor: source={accessor!r}.",
            )


def _reject_relation_queryset_model(field: DRFField, related_model: type[models.Model]) -> None:
    """Reject a relation whose queryset is over another model than the relation's target.

    The input decodes the ids against ``related_model``, and the write refuses a field over any
    other model, a proxy or a subclass included (``resolvers.py::_scope_specs_over_serializer``).
    A field with no queryset yet is left to that check.
    """
    relation = (
        child_relation_of(field) if isinstance(field, serializers.ManyRelatedField) else field
    )
    model: object = getattr(getattr(relation, "queryset", None), "model", None)
    if model is None or model is related_model:
        return
    target = introspection.name(related_model)
    raise ConfigurationError(
        f"Serializer relation field {field.field_name!r} looks its rows up among "
        f"{introspection.name(model)}, but the input decodes its ids against {target}, the model "
        "its relation targets, so every write would be refused. Declare the field's queryset "
        f"over {target}, filtered as you need; a proxy or a subclass of it is not accepted.",
    )


def _reject_kind_mismatch(field: DRFField, column: ModelField, kind: str) -> None:
    """Reject a serializer field whose kind disagrees with the ``kind`` of the column it writes.

    Neither shape has a correct write. Over a scalar column, DRF writes the related instance or the
    uploaded file it validated, which the column cannot hold: the database rejects it, or a text
    column silently stores its ``str()``. Over a file column the input is an ``Upload``, which
    anything but a ``FileField`` cannot validate.
    """
    # The relation arms of ``resolve_serializer_field`` keep their own checks.
    if kind in (RELATION_SINGLE, RELATION_MULTI):
        return
    if isinstance(field, serializers.FileField):
        field_kind, validated = "file", "uploaded file"
    elif isinstance(field, (serializers.RelatedField, serializers.ManyRelatedField)):
        field_kind, validated = "relation", "related instance"
    else:
        field_kind, validated = "scalar", ""
    column_kind = "file" if kind == FILE else "scalar"
    if field_kind == column_kind:
        return
    field_class = type(field).__name__
    consequence = (
        f"whose input is an Upload the {field_class} cannot validate"
        if kind == FILE
        else f"which cannot hold the {validated} DRF validates the field to"
    )
    raise ConfigurationError(
        f"Serializer field {field.field_name!r} ({field_class}, source "
        f"{field.source or _bound_field_name(field)!r}) is a {field_kind} field, but the model "
        f"column it writes, {column.model.__name__}.{column.name}, is a {column_kind} column, "
        f"{consequence}. Declare a {column_kind} field for that column, or point source at a "
        f"{field_kind} column.",
    )


def serializer_field_input_attr(field_name: str, kind: str) -> str:
    """Return a serializer field's input attr by the id-like-suffix rule.

    The attr comes from the DECLARED serializer field name, NOT from ``source``. A single relation
    takes the ``<name>_id`` scheme (``category`` -> ``category_id``) unless its name already ends
    in ``_id`` or ``_pk``, so no ``..._id_id`` / ``..._pk_id`` is produced. Every other field, a
    multi relation included, keeps its declared name.
    """
    if kind == RELATION_SINGLE and not field_name.endswith(("_id", "_pk")):
        return f"{field_name}_id"
    return field_name


def serializer_field_description(field: DRFField) -> str | None:
    """Return a GraphQL input-field description from a DRF field's metadata, or ``None``.

    DOCUMENTATION only, never a second validator: DRF still validates at runtime.
    ``field.help_text`` comes first, then a summary of the length and value limits, ``allow_blank``
    when permitted and ``allow_empty`` when forbidden.
    """
    parts: list[str] = []
    help_text: object = getattr(field, "help_text", None)
    if help_text:
        parts.append(str(help_text))
    facts: list[str] = []
    for attr in (
        "min_length",
        "max_length",
        "min_value",
        "max_value",
    ):
        value: object = getattr(field, attr, None)
        if value is not None:
            facts.append(f"{attr}={value}")
    # A ``ListField``'s choice child carries the per-element ``allow_blank`` the
    # generated enum's ``BLANK`` member reflects, so it is described like a
    # ``MultipleChoiceField``'s own.
    blank_source: DRFField = serializer_choice_source(field) or field
    if getattr(blank_source, "allow_blank", False):
        facts.append("allow_blank=true")
    if getattr(field, "allow_empty", None) is False:
        facts.append("allow_empty=false")
    if facts:
        parts.append("Constraints: " + ", ".join(facts) + ".")
    return " ".join(parts) if parts else None


def require_one_segment_source(field: DRFField, *, field_label: str, must_map_to: str) -> None:
    """Raise if a bound field's ``source`` is dotted or ``source='*'``.

    Bound DRF fields carry ``source_attrs`` as ``[]`` for ``source="*"`` and a multi-element list
    for a dotted ``source``; neither has a single write-back attribute. This is the one detection
    of the one-segment source policy (spec-039 Decision 7), shared by the model-column resolve and
    the opted-in nested writes, which pass their own diagnostic nouns as ``field_label`` /
    ``must_map_to``.
    """
    # drf-stubs: ``Field.source_attrs: list[str]``, set by ``bind``.
    source_attrs: list[str] | None = getattr(field, "source_attrs", None)
    if source_attrs is not None and len(source_attrs) != 1:
        raise ConfigurationError(
            f"{field_label} declares a dotted source / source='*' "
            f"({field.source!r}); {must_map_to} (omit source, or "
            "use a one-segment source).",
        )


def normalize_serializer_source(field: DRFField, field_name: str) -> str | None:
    """Return a serializer field's normalized ``source``-axis value, or ``None``.

    A falsy ``source``, or one equal to the DECLARED field name (the DRF bind default), records
    ``None``.

    This is only the RECORDING rule. A reader that needs the effective source
    (``backing_model_field``, the ``spec.source or spec.target_name`` consumers) falls back to the
    declared name itself, and the dotted / star refusal is ``require_one_segment_source``'s.
    """
    return field.source if (field.source and field.source != field_name) else None


def backing_model_field(model: type[models.Model] | None, field: DRFField) -> ModelField | None:
    """Return the backing ``models.Field`` for a serializer field via its ``source``, or ``None``.

    The source is the instance attribute DRF writes (``utils/relations.py::field_by_attribute``),
    so ``full_name = CharField(source="name")`` resolves the ``name`` column, and a reverse
    relation answers to its accessor (``repairticket_set``), never to a differing query name
    (``repairticket``). On a serializer with a model, a dotted or ``"*"`` source raises
    (``require_one_segment_source``).

    ``None`` sends the field through the model-less path: a serializer with no model, a source
    naming nothing on the model, and the ``pk`` alias, which is no ``Options.get_field`` name
    although it writes a column. ``resolve_serializer_field`` therefore checks a file or relation
    field there again, through ``written_model_field``.
    """
    if model is None:
        return None
    require_one_segment_source(
        field,
        field_label=f"Serializer field {field.field_name!r}",
        must_map_to="a model-column-backed field must map to a single concrete column",
    )
    return field_by_attribute(model, field.source or _bound_field_name(field))


def _require_relation_primary(
    field_name: str,
    related_model: type[models.Model],
) -> type[DjangoType]:
    """Return the related model's primary ``DjangoType``, raising if none is registered.

    The serializer flavor is STRICTER than the form / model fallback (spec-039 Decision 7), which
    takes the raw pk scalar when the target has no primary ``DjangoType``. A registered non-Relay
    primary still takes the raw pk: only a MISSING primary is refused.
    """
    primary = registry.get(related_model)
    if primary is None:
        raise ConfigurationError(
            f"Serializer relation field {field_name!r} targets model "
            f"{related_model.__name__!r}, which has no registered primary DjangoType. "
            "A serializer relation needs a typed target to decode its id; register a "
            "primary DjangoType for the target model, or, if the field is optional, drop it via "
            "Meta.fields / Meta.exclude.",
        )
    return primary


def serializer_only_relation_annotation(
    field: DRFField,
    kind: str,
) -> tuple[str, object, type[models.Model]]:
    """Map a column-LESS serializer relation field to ``(python_attr, annotation, related_model)``.

    Serves a relation on a plain ``Serializer``, one whose ``source`` names no concrete column, and
    one over a ``GenericForeignKey``, which names no target model. The target is the
    ``queryset.model`` of the field, or of a ``ManyRelatedField``'s child. A relation with no
    queryset at schema build (one assigned only at request time is not visible here) cannot be
    typed and raises.
    """
    # ``convert_serializer_field`` classifies only a ``ManyRelatedField`` as ``RELATION_MULTI``,
    # and a bound field (read off a serializer's ``.fields``) always carries its name.
    related_field = (
        child_relation_of(require_instance(field, serializers.ManyRelatedField))
        if kind == RELATION_MULTI
        else field
    )
    many = kind == RELATION_MULTI
    field_name = _bound_field_name(field)
    input_attr = serializer_field_input_attr(field_name, kind)
    return annotate_queryset_relation(
        getattr(related_field, "queryset", None),
        many=many,
        python_attr=input_attr,
        primary_of=lambda model: _require_relation_primary(field_name, model),
        missing=lambda: ConfigurationError(
            f"Serializer relation field {field.field_name!r} has no backing model column "
            "and no concrete queryset.model at schema build, so its related model - and "
            "thus its id type - cannot be resolved. Declare it on a ModelSerializer over a "
            "relation column, or give it a concrete queryset "
            "(e.g. PrimaryKeyRelatedField(queryset=Model.objects.all())).",
        ),
    )


def _is_consumer_declared(field: DRFField) -> bool:
    """Return whether ``field`` was EXPLICITLY declared on its serializer (not auto-generated).

    DRF records explicitly declared fields in the serializer class's ``_declared_fields``;
    ``ModelSerializer`` generates the rest. An unbound field (no ``parent``) counts as not
    declared. The type-override conflict policy (``_model_backed_scalar_annotation``) treats only a
    declared field as the consumer's EXPLICIT contract.
    """
    parent: object = getattr(field, "parent", None)
    if not is_serializer(parent):
        return False
    return field.field_name in declared_fields_of(type(parent))


def _scalar_name(scalar: object) -> str:
    """Return a readable name for a scalar annotation (for the conflict diagnostic).

    A parameterized builtin generic (the ``list[<child>]`` a ``ListField`` converts
    to) is named by its origin class, so ``list[str]`` reads ``list``.
    """
    if is_class(scalar):
        return introspection.name(scalar)
    if type(scalar) is types.GenericAlias:
        return introspection.name(typing.get_origin(scalar))
    declared = introspection.mro_attr(scalar, "__name__")
    if isinstance(declared, str) and introspection.text(declared):
        return introspection.text(declared)
    return repr(scalar)


def _stored_choice_value(column: ConcreteField, value: object) -> object:
    """Return the value ``column`` reads back after storing ``value`` (``to_python``), else ``value``.

    A serializer choice value is saved through the column and read back as the column's Python
    type (``"1"`` over an ``IntegerField`` reads as ``1``); a value the column cannot coerce
    (``""`` over an ``IntegerField``: ``to_python`` raises Django's ``ValidationError``) is
    returned unchanged, so it matches no member. Anything else ``to_python`` raises propagates.
    """
    try:
        return object_result(column.to_python, value)
    except ValidationError:
        return value


def serializer_choice_source(field: DRFField) -> serializers.ChoiceField | None:
    """Return the ``ChoiceField`` whose choices a serializer field admits per value, else ``None``.

    A ``ChoiceField`` (``MultipleChoiceField`` and ``FilePathField`` included) is its own source; a
    ``ListField``'s single-value ``ChoiceField`` child is the source, admitted per element. A
    ``MultipleChoiceField`` child is not peeled: each element is itself a list, so the field keeps
    its ``list[list[str]]`` conversion. Every reader of a field's choice values or ``allow_blank``
    goes through here, so the two list-of-choices shapes cannot drift apart. DRF binds a
    ``ListField`` child under the empty name, so callers keep naming the top-level field.
    """
    if isinstance(field, serializers.ChoiceField):
        return field
    if isinstance(field, serializers.ListField):
        child: object = getattr(field, "child", None)
        if isinstance(child, serializers.ChoiceField) and not isinstance(
            child,
            serializers.MultipleChoiceField,
        ):
            return child
    return None


def _reject_choice_values_the_column_does_not_list(field: DRFField, column: ConcreteField) -> None:
    """Refuse a serializer choice field admitting a value its choice column does not list.

    ``save()`` stores whichever admitted value the client sent, so each one must be a value the
    column lists (``types/converters.py::choice_column_values``), compared as the column reads it
    back (``_stored_choice_value``). Admitted are the declared choice values, plus ``""`` when
    ``allow_blank=True``, never ``None``: ``allow_null`` decides that one, and a ``(None, label)``
    pair is only the empty option's label.

    The check covers declared and generated fields alike, and a grouped column too, which has no
    read enum but still lists values. A column without ``choices`` is not checked.
    """
    choice = serializer_choice_source(field)
    if choice is None or not column.choices:
        return
    listed_values = choice_column_values(column)
    declared = choices_of(choice)
    admitted = [value for value in declared if value is not None]
    blank_from_allow_blank = choice.allow_blank and "" not in admitted
    if blank_from_allow_blank:
        admitted.append("")
    missing = [
        value for value in admitted if _stored_choice_value(column, value) not in listed_values
    ]
    if not missing:
        return
    field_fixes: list[str] = []
    missing_declared = [value for value in missing if value in declared]
    if missing_declared:
        rendered = ", ".join(repr(value) for value in missing_declared)
        field_fixes.append(f"remove {rendered} from the serializer field's choices")
    if choice.allow_blank and "" in missing:
        field_fixes.append("drop allow_blank from the serializer field")
    field_remedy = " and ".join(field_fixes)
    if missing == [""] and column.empty_strings_allowed:
        # Only ``""`` is missing and the column type stores it: ``blank=True`` adds it.
        remedy = f"Set blank=True on the column, or {field_remedy}."
    else:
        remedy = f"{field_remedy[0].upper()}{field_remedy[1:]}."
    serializer_name = introspection.kind(getattr(field, "parent", None))
    rendered_missing = ", ".join(repr(value) for value in missing)
    them = "it" if len(missing) == 1 else "them"
    raise ConfigurationError(
        f"Serializer {serializer_name} field {field.field_name!r} admits {rendered_missing} "
        f"over the choice column {column.model.__name__}.{column.name}, which does not list "
        f"{them}. {remedy}",
    )


def _multiple_choice_element_column(field: DRFField, column: ConcreteField) -> ConcreteField:
    """Return the column a list-of-choices field's chosen values are each stored through.

    The field writes a list, so the column must store a collection. An ``ArrayField`` stores each
    element through its ``base_field``, which carries any element choices. Any other column with
    ``choices`` stores one value per row, never a list, so the field is refused. A column without
    ``choices`` (``JSONField``, plain text) is returned unchanged: what it stores is whatever the
    serializer's ``save()`` writes.
    """
    element = array_element_field(column)
    if element is not None:
        return element
    if not column.choices:
        return column
    serializer_name = introspection.kind(getattr(field, "parent", None))
    raise ConfigurationError(
        f"Serializer {serializer_name} field {field.field_name!r} is a {type(field).__name__} "
        f"over the single-value choice column {column.model.__name__}.{column.name}: it writes "
        "a list, which is not one of the column's choices. Declare a ChoiceField to write one "
        "value, or store many values in an ArrayField column whose base_field declares the "
        "choices.",
    )


def _reject_read_enum_over_grouped_column(field: DRFField, column: ConcreteField) -> None:
    """Refuse a field whose input type would be a grouped choice column's read enum.

    A field that is not a consumer-declared choice field takes the column's read type, and a
    grouped column has no read enum: only the flat ``(value, label)`` form does. The remedy the
    message names is a consumer-declared flat choice field, which brings its own generated enum.
    Over an ``ArrayField`` that is a ``MultipleChoiceField`` or ``ListField(child=ChoiceField)``,
    since a ``ChoiceField`` writes one value, never the list the array stores.
    """
    element = array_element_field(column)
    if not choice_column_is_grouped(element or column):
        return
    declared = (
        "ChoiceField" if element is None else "MultipleChoiceField or ListField(child=ChoiceField)"
    )
    serializer_name = introspection.kind(getattr(field, "parent", None))
    raise ConfigurationError(
        f"Serializer {serializer_name} field {field.field_name!r} takes the read enum of the "
        f"choice column {column.model.__name__}.{column.name}, which uses Django's grouped-choices "
        "form (nested tuples for option groups). Only the flat (value, label) form has a read "
        "enum; flatten the choices source, split into separate fields, or declare a flat "
        f"{declared} on the serializer.",
    )


def _model_backed_scalar_annotation(
    field: DRFField,
    column: ConcreteField,
    type_name: str,
) -> object:
    """Resolve a model-backed serializer SCALAR under the type-override conflict policy.

    An AUTO-generated field takes the column's read-side annotation, the read enum of a choice
    column included.

    A CONSUMER-DECLARED field is an EXPLICIT serializer contract, so its scalar must AGREE with the
    column's: ``count = IntegerField(source="a_char_col")`` fails loud rather than silently picking
    the column. A registered converter returning no annotation defers to the column.

    A CONSUMER-DECLARED choice field keeps its declared choices as a generated enum, even over a
    plain column; they are part of the public mutation contract (a ``FilePathField``'s are not:
    ``_enumerable_choice_source``). Over a choice column, any choice field's values are first
    checked against the ones the column lists.
    """
    choice_column = column
    if isinstance(field, serializers.MultipleChoiceField) or (
        isinstance(field, serializers.ListField) and serializer_choice_source(field) is not None
    ):
        choice_column = _multiple_choice_element_column(field, column)
    _reject_choice_values_the_column_does_not_list(field, choice_column)
    choice = _enumerable_choice_source(field)
    if choice is not None and _is_consumer_declared(field):
        return _serializer_choice_annotation(field, choice, type_name)
    _reject_read_enum_over_grouped_column(field, column)
    model_annotation = convert_scalar(column, type_name, force_nullable=False)
    if not _is_consumer_declared(field):
        # A field ``get_fields()`` adds, or one a ``serializer_field_mapping`` override builds,
        # is not declared yet can be of another kind than its column.
        _reject_kind_mismatch(field, column, SCALAR)
        return model_annotation
    serializer_conversion = convert_serializer_field(field)
    # After the conversion, so a declared non-PK relation keeps its own refusal; every field
    # that passes converts to a scalar (a registered converter may return no annotation).
    _reject_kind_mismatch(field, column, SCALAR)
    if serializer_conversion.annotation is None:
        return model_annotation
    model_scalar = scalar_for_field(column)
    serializer_scalar = serializer_conversion.annotation
    if serializer_scalar != model_scalar:
        raise ConfigurationError(
            f"Serializer field {field.field_name!r} (source {column.name!r}) declares a GraphQL "
            f"scalar {_scalar_name(serializer_scalar)} that disagrees with the backing model "
            f"column {column.model.__name__}.{column.name}'s scalar {_scalar_name(model_scalar)}. "
            "A consumer-declared serializer field is an explicit contract; the framework will not "
            "silently pick the model column. Align the serializer field's type with the column, "
            "declare it as a serializer-only field (no backing column), or, if it is optional, drop it via "
            "Meta.fields / Meta.exclude.",
        )
    return model_annotation


def _enumerable_choice_source(field: DRFField) -> serializers.ChoiceField | None:
    """Return the ``ChoiceField`` whose declared choices generate a GraphQL enum, else ``None``.

    A ``FilePathField`` source is EXCLUDED: it is a ``ChoiceField`` subclass whose choices are
    dynamic filesystem paths, not a stable GraphQL enum, so it stays the ``str`` its registry entry
    maps it to.
    """
    choice = serializer_choice_source(field)
    return None if isinstance(choice, serializers.FilePathField) else choice


def _enum_member_map(enum_cls: type[Enum]) -> dict[str, object]:
    """Return an enum's ``{member_name: value}`` map (for the choice-enum collision check)."""
    return {member.name: enum_value(member) for member in enum_cls}


def _serializer_choice_enum(
    field: DRFField,
    choice: serializers.ChoiceField,
    type_name: str,
) -> type[Enum]:
    """Build (or dedupe) the generated enum for a serializer field's declared choices.

    Named after the TOP-LEVEL field (``<TypeName><FieldName>Enum``), since a ``ListField`` child is
    bound under the empty name. The members come from the read side's own
    ``types/converters.py::build_enum_from_choices``, so the two enums cannot drift. A
    ``None``-valued pair gets no member: the empty option travels as ``null`` where the field
    admits it. ``allow_blank=True`` adds the ``BLANK`` member, so the blank the serializer admits
    is reachable over the wire.

    The enum is cached by name, because Strawberry rejects two distinct types under one GraphQL
    name; a name reused with a DIFFERENT member set raises.
    """
    field_name = _bound_field_name(field)
    enum_name = choice_enum_name(type_name, field_name)
    choices = choices_of(choice)
    enum_cls = build_enum_from_choices(
        list(choices.items()),
        enum_name,
        source_label=f"serializer field {field_name!r}",
        include_blank=choice.allow_blank,
    )
    cached = _SERIALIZER_CHOICE_ENUMS.get(enum_name)
    if cached is not None:
        if _enum_member_map(cached) != _enum_member_map(enum_cls):
            raise ConfigurationError(
                f"Serializer-only choice enum {enum_name!r} is generated with two different member "
                "sets across shapes; rename one serializer field so its generated enum name is "
                "unique, or align the choices.",
            )
        return cached
    _SERIALIZER_CHOICE_ENUMS[enum_name] = enum_cls
    return enum_cls


def _serializer_choice_annotation(
    field: DRFField,
    choice: serializers.ChoiceField,
    type_name: str,
) -> object:
    """Return the generated enum annotation for an enumerable choice-sourced field.

    A ``ChoiceField`` gives the enum itself; a ``MultipleChoiceField`` a list of it with a non-null
    element; a ``ListField(child=ChoiceField)`` a list whose element follows the child's
    ``allow_null``. The column-less and the model-backed path share this, so a declared choice
    field emits the SAME enum whether or not it maps to a model column.
    """
    enum_cls = _serializer_choice_enum(field, choice, type_name)
    if isinstance(field, serializers.ListField):
        return _list_annotation(field, enum_cls)
    if isinstance(field, serializers.MultipleChoiceField):
        return GenericAlias(list, (enum_cls,))
    return enum_cls


def resolve_serializer_field(
    field: DRFField,
    model: type[models.Model] | None,
    type_name: str,
) -> tuple[str, object, InputFieldSpec]:
    """Resolve one serializer field to its ``(python_attr, base_annotation, InputFieldSpec)``.

    A field with a backing column takes its kind and annotation from the column, after the refusals
    that keep the input describing what DRF validates and writes. Two take the annotation
    elsewhere: a consumer-declared choice field from its own choices, and a relation over a
    ``GenericForeignKey`` from its queryset's model. A column-less field takes both from
    ``convert_serializer_field``, its relation, file and choice annotations finalized here. The
    input attribute always comes from the DECLARED name.

    The annotation returned is the BASE (non-nullable) one: the caller applies the create / partial
    requiredness and the ``allow_null`` widening. The ``InputFieldSpec`` is the reverse map the
    resolver consults: ``target_name`` is the DECLARED serializer field name, ``source`` the
    recorded one-segment source, and ``related_model`` the relation's target, so the decode never
    re-discovers the serializer's field set per request.
    """
    # FIRST, before the backing-column lookup: a nested serializer over a reverse relation
    # (``BranchSerializer.shelves``) would otherwise be typed as a relation-id input.
    if is_nested_serializer_field(field):
        _reject_nested_serializer(field)
    field_name = _bound_field_name(field)
    column = backing_model_field(model, field)
    source = normalize_serializer_source(field, field_name)
    related_model: type[models.Model] | None = None

    if column is not None:
        kind = model_column_write_kind(column)
        if kind in (RELATION_SINGLE, RELATION_MULTI):
            _reject_unsupported_relation_field(field)
            related_model = column.related_model
            _reject_relation_cardinality_mismatch(field, column)
            _reject_relation_column_source(field, column)
            if related_model is None:
                # A ``GenericForeignKey`` names no target model: the field's queryset pins
                # the one model it writes, as for a serializer-only relation.
                _attr, annotation, related_model = serializer_only_relation_annotation(field, kind)
            else:
                _reject_relation_queryset_model(field, related_model)
                annotation = model_column_write_annotation(
                    column,
                    type_name,
                    primary_of=lambda model: _require_relation_primary(field_name, model),
                )
        elif kind == FILE:
            _reject_kind_mismatch(field, column, FILE)
            annotation = model_column_write_annotation(
                column,
                type_name,
                primary_of=lambda _model: None,
            )
        else:
            # ``model_column_write_kind`` classifies every reverse ``ForeignObjectRel``
            # as a relation, so a SCALAR column is a concrete ``Field``.
            annotation = _model_backed_scalar_annotation(
                field,
                require(column, is_concrete_field),
                type_name,
            )
        python_attr = serializer_field_input_attr(field_name, kind)
    else:
        conversion = convert_serializer_field(field)
        kind = conversion.kind
        if kind == FILE:
            # ``pk`` is the one source ``Options.get_field`` misses that still writes a model
            # field: a file field over it would write an uploaded file into the key column. A
            # serializer-only file field writes none (``written`` is ``None``).
            written = written_model_field(model, field.source or field_name) if model else None
            if written is not None and model_column_write_kind(written) != FILE:
                _reject_kind_mismatch(field, written, SCALAR)
            annotation = Upload
            python_attr = serializer_field_input_attr(field_name, kind)
        elif kind in (RELATION_SINGLE, RELATION_MULTI):
            # ``pk`` is the one source ``Options.get_field`` misses that still writes a model
            # field: over a scalar primary key it writes no relation at all, and over a
            # relation primary key it spells the key's column.
            written = written_model_field(model, field.source or field_name) if model else None
            if written is not None:
                _reject_kind_mismatch(field, written, model_column_write_kind(written))
                _reject_relation_column_source(field, written)
            if model is not None:
                _reject_relation_query_name(field, model)
            python_attr, annotation, related_model = serializer_only_relation_annotation(
                field,
                kind,
            )
        else:
            choice = _enumerable_choice_source(field)
            annotation = (
                conversion.annotation
                if choice is None
                else _serializer_choice_annotation(field, choice, type_name)
            )
            if choice is None and annotation is None:
                # ``annotation=None`` defers to a backing column, and there is none here:
                # publishing it would emit the field in the ``Void`` placeholder type.
                raise ConfigurationError(
                    f"Serializer field {field_name!r} converts to a scalar conversion "
                    "with no annotation, but it has no backing model column to defer "
                    "to. Register a converter returning an annotation for "
                    f"{type(field).__name__!r}, or, if the field is optional, drop it via "
                    "Meta.fields / Meta.exclude.",
                )
            python_attr = serializer_field_input_attr(field_name, kind)

    spec = InputFieldSpec(
        input_attr=python_attr,
        graphql_name=predicted_input_field_name(python_attr),
        target_name=field_name,
        kind=kind,
        source=source,
        related_model=related_model,
        key_attname=None if related_model is None else non_pk_relation_key_attname(column),
    )
    return python_attr, annotation, spec

"""DRF-serializer-derived ``@strawberry.input`` generation substrate.

Builds the ``<Serializer>Input`` (create) and ``<Serializer>PartialInput`` (update) classes from a
serializer's schema-time field set, narrowed by the mutation's selectors. ``SerializerMutation``
and its bind live in ``sets.py``, the resolver pipeline in ``resolvers.py``.

Generated input classes MUST become real globals of this module, because ``strawberry.lazy``
resolves a reference through the module's ``__dict__`` (``utils/inputs.py::make_input_namespace``
states that lifecycle).

spec-039 Decision 7 holds the shape rules. The two that decide how this module is built:

- A field with a backing model column takes its annotation from the read-side converters, so the
  input and the read ``DjangoType`` agree on the wire (a consumer-declared choice field keeps its
  own generated enum); a serializer-only field uses ``convert_serializer_field``. The two key
  spaces (DRF ``serializers.Field`` / ``models.Field``) stay strictly separate.
- A shape is identified by its ``SerializerInputShape`` descriptor, never by its set of field
  names: ``optional_fields`` and a schema hook can each change a shape while every name stays.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from types import GenericAlias, UnionType
from typing import TYPE_CHECKING, NamedTuple, get_args, get_origin

from rest_framework import serializers
from rest_framework.fields import empty

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import CREATE, PARTIAL
from django_strawberry_framework.registry import register_subsystem_clear
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_class,
    is_mapping,
)
from django_strawberry_framework.utils.inputs import (
    GeneratedFieldSources,
    InputFieldSpec,
    build_strawberry_input_class,
    generated_input_type_name,
    get_or_store_shape_build,
    is_input_attribute_name,
    iter_input_field_collisions,
    make_input_namespace,
    normalize_field_name_sequence,
    optional_input_field,
    pascalize_token,
    predicted_input_field_name,
    resolve_effective_fields,
    write_input_sources,
)
from django_strawberry_framework.utils.relations import is_row_key_column, written_model_field
from django_strawberry_framework.write_mixins import require_model_class

from .accessors import bound_fields
from .serializer_converter import (
    NESTED_MULTI,
    NESTED_SINGLE,
    is_nested_serializer_field,
    nested_serializer_child,
    normalize_serializer_source,
    require_one_segment_source,
    resolve_serializer_field,
    serializer_field_description,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from collections.abc import Set as AbstractSet

    from django.db import models
    from typing_extensions import TypeIs

    from .serializer_converter import DRFBaseSerializer, DRFField, DRFSerializer

# The module ``strawberry.lazy(...)`` references resolve in. Distinct from the model and form
# flavors' modules, so the ``<X>Input`` families never share a module ``__dict__`` slot.
SERIALIZER_INPUTS_MODULE_PATH: str = "django_strawberry_framework.rest_framework.inputs"


def _is_serializer_class(value: object) -> TypeIs[type[DRFSerializer]]:
    """Whether ``value`` is a DRF ``Serializer`` subclass, asked of its real MRO."""
    return is_class(value) and issubclass(value, serializers.Serializer)


# The serializer-input namespace trio; ``_materialized_names`` is the ``name -> input_class``
# ledger.
_materialized_names, _materialize_input, _clear_input_namespace = make_input_namespace(
    SERIALIZER_INPUTS_MODULE_PATH,
    "SerializerMutation",
)


def materialize_serializer_input_class(
    name: str,
    input_cls: type[object],
    owner: str | None = None,
) -> None:
    """Set ``input_cls`` as a real module global of ``rest_framework.inputs`` under ``name``.

    The serializer flavor's ``utils/inputs.py::materialize_generated_input_class``, which owns the
    ``strawberry.lazy`` contract, the idempotent repeat and the refusal of a second, DIFFERENT
    class under one name. ``owner`` names the declaration behind the input in the cross-family
    type-name claim, so a model or form input of different fields under the same generated name is
    reported against both declarations. A collision message also carries the shape registered under
    ``name`` (``describe_serializer_input``).
    """
    try:
        _materialize_input(name, input_cls, owner)
    except ConfigurationError as exc:
        debug = describe_serializer_input(name)
        if debug is None:
            raise
        raise ConfigurationError(f"{exc}\n\nShape registered under {name!r}:\n{debug}") from exc


def serializer_input_slot(mutation_cls: type[object]) -> str:
    """Return the module-global name a ``SerializerMutation``'s ``data:`` reference resolves.

    ``DjangoMutationField`` builds the ``data:`` reference before ``finalize_django_types``, when
    the descriptor-derived class name does not exist yet (spec-039 Decision 5), so the slot is
    derived from the mutation alone. ``SerializerMutation.build_input`` materializes the bound
    class under it beside the class's own name, so the reference resolves to the class the current
    bind built. Two mutations sharing a class name already collide on ``<Mutation>Payload``. The
    slot never ends in ``Input``, so no generated input class name can claim it, and it stays a
    plain identifier, because ``Annotated["<name>", ...]`` compiles the name as a forward
    reference.
    """
    return f"{mutation_cls.__name__}Data"


def clear_serializer_input_namespace() -> None:
    """Reset the serializer-input ledger for a fresh build.

    Clears the materialization ledger and the shape debug registry, on ``registry.clear()`` and
    before every bind. **Materialized class objects are intentionally left parked** as module
    globals: ``utils/inputs.py::make_input_namespace`` says why stripping them would break a held
    ``strawberry.lazy(...)`` reference.
    """
    _clear_input_namespace()
    _SERIALIZER_SHAPE_REGISTRY.clear()


# Importing this module needs DRF, so the callback exists exactly when serializer state can.
register_subsystem_clear(
    clear_serializer_input_namespace,
    owner="rest_framework.input_namespace",
    before_bind=True,
)


# The maximum nesting DEPTH the opt-in nested build descends. The finite config tree and the cycle
# guard already bound the recursion; this rejects a legitimately acyclic but absurdly deep nesting
# instead of generating a wall of nested input types.
_NESTED_MAX_DEPTH: int = 5


@dataclass(frozen=True)
class NestedSerializerConfig:
    """Explicit opt-in configuration for ONE nested serializer input field.

    ``Meta.nested_fields = {"items": NestedSerializerConfig(...)}`` opts the ``items`` nested
    ``Serializer`` / ``ListSerializer`` field into the generated input, recursively. A nested field
    NOT named there fails loud: nesting is never implicit.

    The framework NEVER saves the nested relation. It decodes the nested data and passes it to the
    parent serializer's OWN ``create()`` / ``update()``, which the mutation's ``Meta`` validation
    requires the serializer to override, inside the pipeline transaction.

    Fields (all optional):

    - ``fields`` / ``exclude`` - narrow the NESTED input, as ``Meta.fields`` / ``Meta.exclude``
      narrow the top level (mutually exclusive; an unknown / non-writable name fails loud).
      ``None`` uses the nested serializer's full writable set. Under a create, a narrowing that
      drops a required writable field raises.
    - ``optional_fields`` - force named nested CREATE fields optional.
    - ``nested_fields`` - the DEEPER opt-in: a ``{field_name: NestedSerializerConfig}`` map for the
      nested serializer's own nested fields. Each level names its own children. A serializer that
      re-enters its own path, or a tree more than ``_NESTED_MAX_DEPTH`` serializers deep, the root
      included, fails loud.
    """

    fields: object = None
    exclude: object = None
    optional_fields: object = None
    nested_fields: Mapping[str, NestedSerializerConfig] | None = None

    def __post_init__(self) -> None:
        """Store each selector as a tuple of names (``normalize_field_name_sequence``).

        The input build reads them in several phases (create and partial shapes, the ownership
        walk), and a generator would be drained by the first. A bare string is refused here, when
        the config is constructed.
        """
        for attr, value, ordered in (
            ("fields", self.fields, True),
            ("exclude", self.exclude, False),
            ("optional_fields", self.optional_fields, False),
        ):
            selector = normalize_field_name_sequence(
                value,
                label=attr,
                flavor="SerializerMutation",
                ordered=ordered,
            )
            object.__setattr__(self, attr, selector)


def read_nested_serializer_fields(
    serializer: DRFSerializer,
) -> dict[str, DRFField]:
    """Return an OPTED-IN nested serializer's bound field map.

    The one read of a nested serializer's lazily built ``.fields``, shared by the input build and
    the schema-time ownership walk (``rest_framework/sets.py::_assert_schema_source_ownership``).
    """
    return _schema_time_fields(
        serializer,
        f"Could not read .fields from nested serializer "
        f"{type(serializer).__name__!r} under no-arg construction",
        "Nested serializer fields are read at schema build, where no request exists and the "
        "serializer context is empty. A nested serializer opted in via Meta.nested_fields "
        "must expose a stable, request-independent no-arg .fields (override "
        "get_serializer_for_schema() on the mutation to return a stable field map).",
    )


def _schema_time_fields(
    serializer: DRFSerializer,
    failure: str,
    remedy: str,
) -> dict[str, DRFField]:
    """Return ``serializer``'s bound ``.fields`` as a dict, read at schema build.

    DRF builds ``.fields`` LAZILY by running the serializer's ``get_fields()``, here where
    no request exists and the serializer context is empty, so a ``get_fields()`` reading
    ``self.context["request"]`` (or any other context key) raises ``KeyError``; that is
    re-raised as a ``ConfigurationError`` (``failure``, the ``KeyError``, then ``remedy``)
    with the ``KeyError`` as its ``__cause__``. Any other exception propagates unchanged.
    """
    try:
        fields = bound_fields(serializer)
    except KeyError as exc:
        raise ConfigurationError(
            f"{failure}: {introspection.kind(exc)}: {introspection.text(exc)}. {remedy}",
        ) from exc
    return dict(fields)


def require_nested_fields_mapping(
    owner_name: str,
    nested_fields: object,
) -> Mapping[object, object]:
    """Return a ``nested_fields`` declaration as a mapping, rejecting one that is not.

    Words the container rejection once for the ``Meta`` validation
    (``rest_framework/sets.py::_validate_serializer_nested_fields``) and the per-level key
    validation. The test is ``isinstance``, so a ``Mapping`` subclass and a faithful proxy
    (``SimpleLazyObject``) pass.
    """
    if not is_mapping(nested_fields):
        raise ConfigurationError(
            f"SerializerMutation {owner_name}.Meta.nested_fields must be a mapping of "
            f"{{field_name: NestedSerializerConfig}}; got {nested_fields!r}.",
        )
    return nested_fields


def get_serializer_for_schema(
    serializer_class: type[DRFSerializer],
) -> dict[str, DRFField]:
    """Return the serializer's schema-time field dict, materializing ``.fields`` loudly.

    The default discovery (spec-039 Decision 7): construct ``serializer_class()`` with NO args and
    read ``.fields``, which DRF builds by running ``get_fields()``. No request exists at schema
    build, so a ``get_fields()`` reading a context key raises ``ConfigurationError``
    (``_schema_time_fields``), and a constructor that requires kwargs raises its own error
    unchanged. Such a serializer overrides the ``get_serializer_for_schema()`` classmethod hook,
    whose default this is, to return a stable, request-independent field map.

    The returned fields are BOUND (``field_name`` / ``source`` / ``source_attrs`` populated), which
    the converter's ``source`` resolution relies on.
    """
    return _schema_time_fields(
        serializer_class(),
        "Could not materialize the schema-time field set for serializer "
        f"{serializer_class.__name__!r}",
        "The default discovery constructs the serializer with no args and reads `.fields` at "
        "schema build, where no request exists and the serializer context is empty; a "
        "serializer whose get_fields() reads the request or other context must override "
        "get_serializer_for_schema() to return a stable, request-independent field map.",
    )


def serializer_model(serializer_class: type[DRFBaseSerializer]) -> type[models.Model] | None:
    """Return the ``ModelSerializer``'s ``Meta.model``, or ``None`` for a plain serializer.

    The converter and the write-source ownership guards (``write_source_key``) resolve a field's
    ``source`` against this model; without one every field takes the model-less path. A declared
    ``Meta.model`` that is not a model class (a plain nested ``Serializer`` declaring one, which
    the mutation's own model gate never reads) raises ``ConfigurationError``.
    """
    # A serializer with no ``Meta`` (a bare ``Serializer``) reads ``None``.
    model = introspection.mro_attr(introspection.mro_attr(serializer_class, "Meta"), "model")
    if model is None:
        return None
    return require_model_class(serializer_class.__name__, model, base_label="Serializer")


def write_source_key(model: type[models.Model] | None, source: str) -> str:
    """Return the model attribute a writable one-segment ``source`` writes, as an ownership key.

    DRF assigns ``validated_data[source]`` onto the instance by ``setattr`` (update) or passes it
    as a constructor kwarg (create), so two sources that spell ONE model field (``category`` /
    ``category_id``, ``code`` / ``pk``) are one write target. The key is the concrete field's
    ``name``, so the ownership guards compare write targets, not spellings. A source naming no
    concrete field (a serializer-only key a custom ``create()`` reads, a reverse accessor, any
    source without a model) keys by itself. ``"*"`` never reaches here: star sources are refused
    separately.
    """
    if model is None:
        return source
    field = written_model_field(model, source)
    return source if field is None else field.name


def _writes_primary_key(model: type[models.Model] | None, field: DRFField, name: str) -> bool:
    """Return whether a writable serializer field's write lands on ``model``'s primary key.

    The write target is the model field the field's ``source`` (else its declared ``name``)
    resolves to, so every spelling of the key counts: its own name, its ``attname``, the ``pk``
    alias, and a renamed field sourced on any of them. An inherited parent key under multi-table
    inheritance and each member of a ``CompositePrimaryKey`` count too
    (``utils/relations.py::is_row_key_column``). A nested serializer field never does, even one
    sourced on the key relation: its validated data is a mapping the consumer's own ``create()`` /
    ``update()`` writes, never a value assigned to the key column.
    """
    if model is None or is_nested_serializer_field(field):
        return False
    target = written_model_field(model, field.source or name)
    return target is not None and is_row_key_column(target)


def writable_serializer_fields(
    field_map: Mapping[str, DRFField],
) -> dict[str, DRFField]:
    """Return the schema-time fields that can accept mutation input.

    This is the one writable basis for generated inputs, ``Meta.injected_fields``
    validation, and writable-source collision checks. DRF ``read_only`` fields and
    ``HiddenField`` instances cannot accept client or injected serializer data.
    Field names use their exact string spelling, including under default discovery.
    """
    return {
        introspection.plain_str(name): field
        for name, field in field_map.items()
        if not field.read_only and not isinstance(field, serializers.HiddenField)
    }


def runtime_validated_data_fields(
    field_map: Mapping[str, DRFField],
    *,
    supplied_fields: AbstractSet[str],
    apply_defaults: bool,
) -> dict[str, DRFField]:
    """Return every field capable of contributing to ``validated_data`` when the serializer runs.

    Read at schema time (``rest_framework/sets.py``) to predict which fields a write can
    populate. ``supplied_fields`` are the client-input and injected names the framework can
    place in serializer data. On non-partial validation, DRF can additionally supply
    defaults from narrowed-out fields (including ``HiddenField``); partial updates
    skip defaults. Read-only fields never contribute.
    """
    return {
        name: field
        for name, field in field_map.items()
        if not field.read_only
        and (name in supplied_fields or (apply_defaults and field.default is not empty))
    }


def raise_writable_source_ownership_errors(
    mutation_name: str,
    field_sources: Mapping[str, str | None],
    *,
    location: str | None = None,
    model: type[models.Model] | None,
) -> None:
    """Raise ``ConfigurationError`` when writable sources collide or use ``source='*'``.

    Serves the root and every nested level of the schema-time ownership check
    (``rest_framework/sets.py::_assert_schema_source_ownership``). ``model`` is required so that no
    caller forgets it: ``None`` states a model-less serializer, whose sources compare as spelled.
    ``location`` is a nested level's path phrase (``"nested serializer path 'items'"``).

    A ``source="*"`` field is refused first, as its own failure: DRF merges the mapping its
    ``to_internal_value`` returns into ``validated_data``, so it can overwrite any key, even as a
    narrowed-out or defaulted field the column converter never sees. Every other source is keyed by
    the model attribute it writes (``write_source_key``), and a collision names its owners by their
    declared sources where those differ from that attribute.
    """
    star_fields = sorted(name for name, source in field_sources.items() if source == "*")
    if star_fields:
        where = (
            f"{location} has writable field(s) {star_fields!r} declaring"
            if location is not None
            else f"writable field(s) {star_fields!r} declare"
        )
        raise ConfigurationError(
            f"SerializerMutation {mutation_name}: {where} source='*'. DRF merges a "
            "whole-object field's returned mapping into validated_data, so it can "
            "silently overwrite client or injected values under any key (including "
            "narrowed-out HiddenField / defaulted runtime fields that never reach "
            "the column converter). Remove the field, make it read_only, or give "
            "it a concrete single-column source.",
        )
    source_owners: dict[str, list[str]] = {}
    for name, source in field_sources.items():
        source_owners.setdefault(write_source_key(model, source or name), []).append(name)
    colliding = {source: owners for source, owners in source_owners.items() if len(owners) > 1}
    if not colliding:
        return

    def owner_label(name: str, attribute: str) -> str:
        declared = field_sources.get(name) or name
        return repr(name) if declared == attribute else f"{name!r} (source {declared!r})"

    detail = "; ".join(
        f"source {attribute!r} <- fields "
        f"[{', '.join(owner_label(name, attribute) for name in owners)}]"
        for attribute, owners in sorted(colliding.items())
    )
    where = (
        f"{location} has multiple writable fields that bind one serializer source"
        if location is not None
        else "multiple writable fields bind one serializer source"
    )
    raise ConfigurationError(
        f"SerializerMutation {mutation_name}: {where}: {detail}. DRF resolves a "
        "source collision last-write-wins, so one field's validated value would "
        "silently overwrite another's (including values from HiddenField or "
        "narrowed-out field defaults). Give every runtime writable field a "
        "distinct source.",
    )


def resolve_effective_serializer_fields(
    serializer_class: type[DRFSerializer],
    *,
    fields: object = None,
    exclude: object = None,
    field_map: Mapping[str, DRFField] | None = None,
    operation_kind: str | None = None,
) -> dict[str, DRFField]:
    """Return the effective ``{name: serializers.Field}`` dict after dropping + narrowing.

    ``field_map`` is the ``SerializerMutation.get_serializer_for_schema()`` hook's result; without
    one the module-level default discovery runs. Read-only and ``HiddenField`` fields are dropped
    first, so naming one in EITHER ``fields`` or ``exclude`` raises like an unknown name: excluding
    a read-only field is NOT a silent no-op. ``utils/inputs.py::resolve_effective_fields`` owns the
    remaining selector refusals and the empty-input one.

    Each KEPT name becomes a generated input attribute, so one that is not a Python identifier, or
    is a keyword, raises. A read-only or narrowed-away field may carry any name.

    For the ``PARTIAL`` (update) ``operation_kind`` the writable basis also leaves out every field
    whose write lands on the row's primary key (``_writes_primary_key``): DRF's
    ``ModelSerializer.update`` would assign it and ``save()`` would update or insert a different
    row. Naming one in ``fields`` raises; ``exclude`` accepts it. Any other kind keeps the full
    writable basis: a create's ``CREATE``, and the ``None`` of a nested level, whose rows the
    consumer's own ``create()`` / ``update()`` writes.
    """
    discovered = get_serializer_for_schema(serializer_class) if field_map is None else field_map
    writable = writable_serializer_fields(discovered)
    model = serializer_model(serializer_class)
    effective = resolve_effective_fields(
        writable,
        fields_ordered=True,
        fields=fields,
        exclude=exclude,
        subject=f"SerializerMutation for {serializer_class.__name__}",
        seq_flavor="SerializerMutation",
        unknown_noun="unknown or non-writable serializer field(s)",
        empty_message=(
            f"SerializerMutation input for {serializer_class.__name__} has no fields; "
            "Meta.fields / Meta.exclude narrowed the writable serializer field set to empty "
            "(or the serializer declares no writable fields). A serializer input must define "
            "at least one field."
        ),
        row_identity=(
            frozenset(
                name for name, field in writable.items() if _writes_primary_key(model, field, name)
            )
            if operation_kind == PARTIAL
            else frozenset()
        ),
    )
    unusable = [name for name in effective if not is_input_attribute_name(name)]
    if unusable:
        raise ConfigurationError(
            f"SerializerMutation for {serializer_class.__name__} keeps input field name(s) "
            f"[{', '.join(repr(name) for name in unusable)}] that cannot be "
            "attributes of the generated input class: each must be a Python identifier that is "
            "not a keyword. Rename the field, make it read_only, or narrow it out with "
            "Meta.fields / Meta.exclude (NestedSerializerConfig.fields / exclude for a nested "
            "serializer).",
        )
    return effective


def resolve_optional_fields(
    serializer_class: type[DRFBaseSerializer],
    optional_fields: object,
    effective_field_names: tuple[str, ...],
) -> frozenset[str]:
    """Return the normalized ``optional_fields`` set (create-only requiredness override).

    Each named create field is optional whatever its ``field.required``. A bare string
    (``"__all__"`` included), a duplicate and a name outside the effective set raise; ``None``
    gives the empty set. The key lives on the mutation's ``Meta``, never on the serializer's own.
    """
    names = normalize_field_name_sequence(
        optional_fields,
        label="optional_fields",
        flavor="SerializerMutation",
        ordered=False,
    )
    if names is None:
        return frozenset()
    unknown = [name for name in names if name not in set(effective_field_names)]
    if unknown:
        raise ConfigurationError(
            f"SerializerMutation for {serializer_class.__name__} declares `optional_fields` "
            f"naming field(s) not in the effective input set: {sorted(unknown)!r}.",
        )
    return frozenset(names)


def resolve_injected_field_specs(
    serializer_class: type[DRFBaseSerializer],
    field_map: Mapping[str, DRFField],
    injected_fields: tuple[str, ...] | None,
    *,
    operation_kind: str,
) -> list[InputFieldSpec]:
    """Resolve the schema-time ``InputFieldSpec`` for each ``Meta.injected_fields`` name.

    An injected field is narrowed OUT of the generated input, so it has no spec in
    ``_input_field_specs``. Its spec is resolved here from the SAME field map, so the resolver
    scopes an injected relation's queryset exactly as it scopes an input-exposed one. An
    unsupported injected field fails loud, as it does in the input walk.

    ``operation_kind`` picks the provisional type name the shape walk uses for that operation: a
    serializer-only choice field's generated enum takes its GraphQL name from it
    (``rest_framework/serializer_converter.py::_serializer_choice_enum``), so an operation-blind
    name would build a create-named enum for an update mutation.
    """
    if not injected_fields:
        return []
    model = serializer_model(serializer_class)
    provisional_name = serializer_input_type_name(
        serializer_class,
        operation_kind,
        is_full_shape=True,
    )
    specs: list[InputFieldSpec] = []
    for name in injected_fields:
        if name not in field_map:
            raise ConfigurationError(
                f"SerializerMutation {serializer_class.__name__}.Meta.injected_fields names "
                f"{name!r}, which is not in the serializer's schema-time field map.",
            )
        _python_attr, _annotation, spec = resolve_serializer_field(
            field_map[name],
            model,
            provisional_name,
        )
        specs.append(spec)
    return specs


@dataclass(frozen=True)
class SerializerInputShape:
    """The single derived identity of a generated serializer-input shape (spec-039 Decision 7).

    The generator, the bind's shape cache (whose key this is) and the materialize collision check
    all read it. A key of field names alone would conflate two shapes: ``optional_fields`` changes
    requiredness, and the schema hook can change a field's class, ``source`` or description, under
    the same names.

    - ``field_specs`` - each emitted field's ``InputFieldSpec``, in order. Its annotation text,
      requiredness and description also carry a nested child's emitted shape into the parent's key.
    - ``emitted_annotations`` - the annotations after nullable widening. Native equality separates
      distinct scalars, enums and nested inputs whose printed text coincides (the text the name
      tokens hash), so an ambiguous generated name reaches the materialization refusal. Excluded
      from hashing, because Strawberry scalar definitions and annotation metadata need not be
      hashable; equal descriptors still hash equal from the other axes.
    - ``type_name`` - the generated class name (``serializer_input_type_name``).
    """

    serializer_class: type[DRFBaseSerializer]
    operation_kind: str
    field_specs: tuple[InputFieldSpec, ...]
    emitted_annotations: tuple[object, ...] = dataclass_field(hash=False)
    optional_fields: frozenset[str]
    type_name: str


# Generated input name -> its ``SerializerInputShape``, recorded so ``describe_serializer_input``
# can explain a deliberately opaque descriptor-derived name.
_SERIALIZER_SHAPE_REGISTRY: dict[str, SerializerInputShape] = {}


def describe_serializer_input(name: str) -> str | None:
    """Return a human-readable description of a generated serializer input shape.

    A multi-line summary: the serializer, the operation, whether the name is the canonical one, and
    each field's names, annotation, kind, requiredness, source, relation target, description and
    nested field names. Answers ``None`` for an unregistered name.
    """
    shape = _SERIALIZER_SHAPE_REGISTRY.get(name)
    if shape is None:
        return None
    canonical_name = serializer_input_type_name(
        shape.serializer_class,
        shape.operation_kind,
        is_full_shape=True,
    )
    name_note = (
        "canonical (the DEFAULT full shape)"
        if name == canonical_name
        else "descriptor-derived (a narrowing / optional_fields / hook divergence)"
    )
    lines = [
        f"SerializerMutation input {name!r}:",
        f"  serializer: {shape.serializer_class.__module__}.{shape.serializer_class.__qualname__}",
        f"  operation: {shape.operation_kind}",
        f"  name: {name_note}",
        "  fields:",
    ]
    for spec in shape.field_specs:
        extra = ""
        if spec.source is not None:
            extra += f", source={spec.source!r}"
        if spec.related_model is not None:
            extra += f", relation_target={spec.related_model.__name__}"
        if spec.description is not None:
            extra += f", description={spec.description!r}"
        if spec.nested_specs is not None:
            # name the nested input's own fields so a nested shape is inspectable
            # (the recursive reverse map, one level - deeper levels have their own registry rows).
            nested_names = ", ".join(child.target_name for child in spec.nested_specs)
            extra += f", nested_fields=[{nested_names}]"
        lines.append(
            f"    - {spec.target_name!r} -> {spec.graphql_name!r}: {spec.annotation_repr} "
            f"(kind={spec.kind}, required={spec.required}{extra})",
        )
    return "\n".join(lines)


def _annotation_repr(annotation: object) -> str:
    """Return ``repr(annotation)`` as Python 3.10 to 3.13 print it.

    The text is hashed into a narrowed input type's name (``_shape_token``), so it
    must not move with the interpreter. Python 3.14 prints every union ``X | None``;
    earlier versions print ``typing.Optional[X]`` when a member is neither a class nor
    a builtin generic alias (``strawberry.ID``, an ``Annotated`` alias), and that
    spelling is the one kept.
    """
    if isinstance(annotation, (GenericAlias, UnionType)):
        return _member_repr(annotation)
    return repr(annotation)


def _member_repr(annotation: object) -> str:
    """Spell one annotation the way Python 3.10 to 3.13 print it inside an alias or union."""
    if annotation is ...:
        return "..."
    # Alias first: on Python 3.10 ``isinstance(list[int], type)`` is true.
    if not isinstance(annotation, (GenericAlias, UnionType)):
        if isinstance(annotation, type):
            module = annotation.__module__
            return (
                annotation.__qualname__
                if module == "builtins"
                else f"{module}.{annotation.__qualname__}"
            )
        return repr(annotation)
    members: tuple[object, ...] = get_args(annotation)
    texts = [_member_repr(member) for member in members]
    if isinstance(annotation, GenericAlias):
        return f"{_member_repr(get_origin(annotation))}[{', '.join(texts)}]"
    if all(isinstance(member, (type, GenericAlias)) for member in members):
        return " | ".join("None" if text == "NoneType" else text for text in texts)
    others = [text for text in texts if text != "NoneType"]
    if len(others) == 1 and len(others) < len(texts):
        return f"typing.Optional[{others[0]}]"
    return f"typing.Union[{', '.join(texts)}]"


def _shape_digest(discriminant: str) -> str:
    """Return a stable, non-security digest for a generated name token."""
    return hashlib.sha1(discriminant.encode(), usedforsecurity=False).hexdigest()[:16]


def _shape_token(spec: InputFieldSpec) -> str:
    """Encode one emitted field's descriptor state as a collision-resistant name token.

    The field name goes through ``utils/inputs.py::pascalize_token``, so concatenated tokens stay
    uniquely decomposable. The digest covers the emitted annotation (a ``T`` / ``T | None``
    difference included), requiredness, kind, source, relation target, description and both input
    names; ``graphql_name`` is the default converter's prediction, so a type name moves with a
    field's default-config wire name.

    The digest is collision-RESISTANT, not injective. Two distinct descriptors that hashed to one
    name would meet the materialization ledger's ``ConfigurationError``, never a silent reuse.
    """
    base = pascalize_token(spec.target_name)
    parts = [
        str(spec.annotation_repr),
        str(spec.required),
        spec.kind,
        spec.input_attr,
        spec.graphql_name,
        str(spec.source),
        # module + qualname is deterministic across processes (unlike ``id()`` / salted ``hash``),
        # so two shapes differing only in relation target get distinct, stable names.
        "None"
        if spec.related_model is None
        else f"{spec.related_model.__module__}.{spec.related_model.__qualname__}",
    ]
    if spec.description is not None:
        parts.append(f"description={spec.description}")
    discriminant = "|".join(parts)
    # The sixteen lowercase hex digits are stable across processes and keep uppercase
    # boundaries exclusive to the start of each token, so concatenated tokens remain
    # distinguishable.
    return f"{base}{_shape_digest(discriminant)}"


def serializer_input_type_name(
    serializer_class: type[DRFBaseSerializer],
    operation_kind: str,
    *,
    is_full_shape: bool,
    field_specs: tuple[InputFieldSpec, ...] = (),
    optional_fields: frozenset[str] | None = None,
) -> str:
    """Return the generated input-class name for a serializer shape (spec-039 Decision 7).

    ``is_full_shape`` picks the stable ``<Serializer>Input`` / ``<Serializer>PartialInput`` name,
    which is also the provisional name a shape's choice enums take before its walk;
    ``build_serializer_input_class`` decides which shape earns it. Any other shape gets a
    deterministic name from its per-field tokens (``_shape_token``), plus a token for a nonempty
    optional override, added even when the override leaves every field's emitted requiredness
    unchanged.
    """
    token = "".join(_shape_token(spec) for spec in field_specs)
    if optional_fields:
        token += f"OptionalFields{_shape_digest(chr(0).join(sorted(optional_fields)))}"
    return generated_input_type_name(
        serializer_class.__name__,
        is_partial=operation_kind == PARTIAL,
        is_full_shape=is_full_shape,
        token=token,
    )


def guard_create_required_serializer_fields(
    serializer_class: type[DRFSerializer],
    effective_field_names: Iterable[str],
    *,
    injected_fields: Iterable[str] | None = None,
    field_map: dict[str, DRFField],
    nested_field: str | None = None,
) -> None:
    """Raise if a create narrowing drops a still-declared required writable serializer field.

    ``is_valid()`` fails for a required writable field absent from the input, so such a create
    would compile to a schema that can never succeed. ``injected_fields``
    (``Meta.injected_fields``) are the only field-level subtraction.

    Callers run this once per mutation DECLARATION, before the shape cache: the cache key excludes
    the injection state, so a mutation that builds a narrowed shape first must not suppress the
    guard for a later one reusing it.

    ``nested_field`` names the opted-in nested field whose own input was narrowed. A nested level
    has no injection seam, so every required field it drops raises.
    """
    required = {
        name for name, field in writable_serializer_fields(field_map).items() if field.required
    }
    dropped = sorted(required - set(effective_field_names) - set(injected_fields or ()))
    if dropped and nested_field is not None:
        raise ConfigurationError(
            f"SerializerMutation create input for nested serializer field {nested_field!r} "
            f"({serializer_class.__name__}) drops required serializer field(s) {dropped!r} via "
            "NestedSerializerConfig.fields / exclude; the serializer can never validate a nested "
            "item without them. Keep them in the nested input.",
        )
    if dropped:
        raise ConfigurationError(
            f"SerializerMutation create input for {serializer_class.__name__} drops required "
            f"serializer field(s) {dropped!r} via Meta.fields / Meta.exclude; the "
            "serializer can never validate without them. Keep them in the input, or declare them "
            "in Meta.injected_fields and supply them from a get_serializer_injected_data "
            "override.",
        )


class _WalkedFields(NamedTuple):
    """One serializer field walk: each field's spec and input-class triple, and their sources."""

    field_specs: list[InputFieldSpec]
    triples: list[tuple[str, object, dict[str, object]]]
    sources: GeneratedFieldSources


class _ShapeIdentity(NamedTuple):
    """What the canonical input name is reserved by: each field's spec and emitted annotation.

    The annotations are kept as built, never resolved, so a Strawberry lazy reference is
    not evaluated before materialization; their native equality already keeps the scalar,
    enum or input identity and the list / nullable structure.
    """

    field_specs: tuple[InputFieldSpec, ...]
    annotations: tuple[object, ...]

    @classmethod
    def of(cls, walked: _WalkedFields) -> _ShapeIdentity:
        """Return a walk's identity."""
        annotations = tuple(annotation for _, annotation, _ in walked.triples)
        return cls(tuple(walked.field_specs), annotations)


def _walk_serializer_fields(
    effective: Mapping[str, DRFField],
    model: type[models.Model] | None,
    provisional_name: str,
    *,
    serializer_class: type[DRFBaseSerializer],
    is_partial: bool,
    optional_fields: frozenset[str],
    nested_configs: Mapping[str, NestedSerializerConfig] | None = None,
    nested_path: tuple[type[DRFBaseSerializer], ...] = (),
) -> _WalkedFields:
    """Resolve an effective field dict to the per-field build state.

    Each ``InputFieldSpec`` carries the field's EMITTED ``annotation_repr`` (after nullable
    widening), effective ``required`` and generated ``description``, so the descriptor sees all
    three. A partial makes every field optional; a create honors ``field.required`` minus
    ``optional_fields``.

    ``_default_full_shape_identity`` re-walks the DEFAULT full shape through this same function, so
    the canonical-name choice cannot drift from the build.

    **Aggregate diagnostics.** Every per-field conversion error is COLLECTED, joined with the
    input-name and source collisions, and raised as ONE ``ConfigurationError``, so a serializer
    with several bad fields shows them all at once. A single problem is raised verbatim.
    """
    nested_operation_kind = PARTIAL if is_partial else CREATE
    field_specs: list[InputFieldSpec] = []
    triples: list[tuple[str, object, dict[str, object]]] = []
    field_errors: list[str] = []
    for name, field in effective.items():
        try:
            if is_nested_serializer_field(field) and nested_configs and name in nested_configs:
                # A nested field NOT in ``nested_configs`` falls through to the converter, which
                # refuses it.
                python_attr, annotation, spec = _resolve_nested_field(
                    field,
                    name,
                    nested_configs[name],
                    operation_kind=nested_operation_kind,
                    nested_path=nested_path,
                )
            else:
                python_attr, annotation, spec = resolve_serializer_field(
                    field,
                    model,
                    provisional_name,
                )
        except ConfigurationError as exc:
            field_errors.append(f"{name}: {exc}")
            continue

        required = False if is_partial else (field.required and name not in optional_fields)

        # Nullable covers ``allow_null`` and optional alike; ``build_serializer_input_class`` says
        # why a required nullable field is still omittable.
        nullable = getattr(field, "allow_null", False) or not required
        annotation, field_kwargs = optional_input_field(annotation, widen=nullable)
        description = serializer_field_description(field)
        if description is not None:
            field_kwargs["description"] = description
        annotation_repr = _annotation_repr(annotation)
        field_specs.append(
            replace(
                spec,
                annotation_repr=annotation_repr,
                required=required,
                description=description,
            ),
        )
        triples.append((python_attr, annotation, field_kwargs))

    # ``source_of`` keys each source through ``write_source_key``, so a bare name collides with an
    # alias naming it as ``source`` and a ``source="pk"`` field with the primary key. Two names the
    # schema's ``NameConverter`` names alike are refused per schema
    # (``schema.py::_refuse_field_name_collisions``).
    sources = write_input_sources(
        f"SerializerMutation for {serializer_class.__name__!r}",
        "serializer",
        {spec.input_attr: spec.target_name for spec in field_specs},
        rename_clause="Rename one,",
    )
    problems = field_errors + list(
        iter_input_field_collisions(
            field_specs,
            sources=sources,
            name_of=lambda spec: spec.target_name,
            source_of=lambda spec: write_source_key(model, spec.source or spec.target_name),
        ),
    )
    if len(problems) == 1:
        raise ConfigurationError(problems[0])
    if problems:
        bullets = "\n".join(f"  - {message}" for message in problems)
        raise ConfigurationError(
            f"SerializerMutation input for {serializer_class.__name__} has "
            f"{len(problems)} schema-time problem(s):\n{bullets}",
        )
    return _WalkedFields(field_specs, triples, sources)


def guard_nested_recursion(
    nested_class: type[DRFBaseSerializer],
    nested_path: tuple[type[DRFBaseSerializer], ...],
    field_name: str,
) -> None:
    """Fail loud on a nested-serializer CYCLE or excessive DEPTH.

    ``nested_path`` holds the serializer classes already on the recursion path, the one whose
    ``field_name`` field is being descended into included. A ``nested_class`` already on it is a
    cycle; a path at ``_NESTED_MAX_DEPTH`` is too deep.
    """
    if nested_class in nested_path:
        raise ConfigurationError(
            f"Nested serializer field {field_name!r} re-enters {nested_class.__name__}, which is "
            "already on the nesting path (a nested-serializer cycle); the recursive input build "
            "would never terminate. Break the cycle, or drop the field from Meta.nested_fields.",
        )
    if len(nested_path) >= _NESTED_MAX_DEPTH:
        raise ConfigurationError(
            f"Nested serializer field {field_name!r} exceeds the maximum nesting depth "
            f"({_NESTED_MAX_DEPTH}); flatten the nested write or reduce Meta.nested_fields depth.",
        )


def dedupe_serializer_input_shape(
    input_cls: type[object],
    shape: SerializerInputShape,
) -> tuple[type[object], SerializerInputShape]:
    """Return the canonical ``(class, shape)`` pair for ``shape`` from the per-pass shape cache.

    The key is the frozen descriptor, which exists only after the build walks, so the
    top-level bind (``sets.SerializerMutation.build_input``) and nested opt-in builds
    build first and dedupe here through ``utils/inputs.py::get_or_store_shape_build``.
    """
    return get_or_store_shape_build(
        _serializer_shape_build_cache,
        shape,
        lambda: (input_cls, shape),
    )


def _resolve_nested_field(
    field: DRFBaseSerializer,
    field_name: str,
    nested_config: NestedSerializerConfig,
    *,
    operation_kind: str,
    nested_path: tuple[type[DRFBaseSerializer], ...],
) -> tuple[str, object, InputFieldSpec]:
    """Resolve ONE opted-in nested serializer field to ``(python_attr, annotation, spec)``.

    The nested serializer's OWN bound fields go through the same ``build_serializer_input_class``
    the top level uses, under ``nested_config``'s selectors, and the result is deduped and
    materialized, so identical nested shapes share one type. The spec's ``nested_specs`` is the
    nested input's reverse map, which the decode recurses with. The annotation is the nested input
    class, or a ``list`` of it for ``many=True``; the caller applies the nullable widening.

    A dotted or ``"*"`` source has no single write-back attribute for a nested write and fails loud
    (``require_one_segment_source``).
    """
    child_serializer, many = nested_serializer_child(field)
    nested_class = type(child_serializer)
    guard_nested_recursion(nested_class, nested_path, field_name)
    require_one_segment_source(
        field,
        field_label=f"Nested serializer field {field_name!r}",
        must_map_to="a nested write must map to a single attribute",
    )
    source = normalize_serializer_source(field, field_name)
    nested_field_map = read_nested_serializer_fields(child_serializer)
    nested_cls, nested_shape = build_serializer_input_class(
        nested_class,
        operation_kind=operation_kind,
        fields=nested_config.fields,
        exclude=nested_config.exclude,
        optional_fields=nested_config.optional_fields,
        field_map=nested_field_map,
        nested_configs=nested_config.nested_fields,
        _nested_path=nested_path,
    )
    if operation_kind == CREATE:
        # Per declaration, before the nested dedupe, as the root guard runs.
        guard_create_required_serializer_fields(
            nested_class,
            [spec.target_name for spec in nested_shape.field_specs],
            field_map=nested_field_map,
            nested_field=field_name,
        )
    # Identical nested shapes (within one build or across mutations) must resolve to ONE class
    # or Strawberry rejects two types under one name; materializing a cache hit is idempotent
    # and keeps the cache from assuming the independently reset ledger is still warm.
    nested_cls, nested_shape = dedupe_serializer_input_shape(nested_cls, nested_shape)
    materialize_serializer_input_class(
        nested_shape.type_name,
        nested_cls,
        f"the nested input of serializer {nested_class.__module__}.{nested_class.__qualname__}",
    )
    kind = NESTED_MULTI if many else NESTED_SINGLE
    annotation: object = GenericAlias(list, (nested_cls,)) if many else nested_cls
    spec = InputFieldSpec(
        input_attr=field_name,
        graphql_name=predicted_input_field_name(field_name),
        target_name=field_name,
        kind=kind,
        source=source,
        related_model=None,
        nested_specs=tuple(nested_shape.field_specs),
    )
    return field_name, annotation, spec


def validate_nested_config_keys(
    serializer_class: type[DRFSerializer],
    effective: Mapping[str, DRFField],
    nested_configs: Mapping[str, NestedSerializerConfig] | None,
) -> dict[str, tuple[NestedSerializerConfig, DRFBaseSerializer]]:
    """Prove one nesting level's ``nested_fields`` (``_proven_nested_configs``)."""
    return _proven_nested_configs(serializer_class, effective, nested_configs)


def _proven_nested_configs(
    serializer_class: type[DRFSerializer],
    effective: Mapping[str, DRFField],
    nested_configs: object,
    owner: str | None = None,
) -> dict[str, tuple[NestedSerializerConfig, DRFBaseSerializer]]:
    """Fail loud if a ``nested_fields`` key does not name an effective NESTED serializer field.

    Runs on ``Meta.nested_fields`` (``owner`` names the mutation) and at EVERY nesting level, so a
    typo in a deeper ``NestedSerializerConfig.nested_fields`` fails loud too. Each value must be a
    ``NestedSerializerConfig`` (an ``isinstance`` test, so a faithful lazy proxy passes), and each
    key must name a nested ``Serializer`` / ``ListSerializer`` field of ``effective``. An empty
    declaration is no declaration. Returns each key's config and nested serializer field.
    """
    nested: dict[str, tuple[NestedSerializerConfig, DRFBaseSerializer]] = {}
    if not nested_configs:
        return nested
    owner_name = owner or serializer_class.__name__
    names = (
        f"SerializerMutation {owner}.Meta.nested_fields names"
        if owner
        else f"SerializerMutation for {owner_name} declares nested_fields for"
    )
    for name, config in require_nested_fields_mapping(owner_name, nested_configs).items():
        if not isinstance(config, NestedSerializerConfig):
            raise ConfigurationError(
                f"SerializerMutation {owner_name}.Meta.nested_fields[{name!r}] must be a "
                f"NestedSerializerConfig; got {config!r}.",
            )
        if not isinstance(name, str) or (field := effective.get(name)) is None:
            raise ConfigurationError(
                f"{names} {name!r}, which is not in the effective input set (unknown, "
                "read-only, or narrowed away by Meta.fields / Meta.exclude).",
            )
        if not is_nested_serializer_field(field):
            raise ConfigurationError(
                f"{names} {name!r}, but it is a {type(field).__name__}, not a nested serializer. "
                "nested_fields is only for nested Serializer / ListSerializer fields (a relation "
                "is a PrimaryKeyRelatedField).",
            )
        nested[name] = (config, field)
    return nested


def _default_full_shape_identity(
    serializer_class: type[DRFSerializer],
    model: type[models.Model] | None,
    provisional_name: str,
    *,
    is_partial: bool,
    operation_kind: str | None = None,
) -> _ShapeIdentity | None:
    """Return the per-field identity of the DEFAULT full shape, or ``None``.

    The default shape is what the module-level discovery produces with no narrowing and no
    ``optional_fields``; ``build_serializer_input_class`` grants the canonical name only to a shape
    equal to it.

    This is a SPECULATIVE run of the serializer's own ``get_fields()`` that the framework, not the
    consumer, chose to make. A serializer that needs the ``get_serializer_for_schema()`` override
    precisely because its no-arg ``.fields`` raises has no default shape, so any exception from the
    probe answers ``None`` and never escapes; so does a ``ConfigurationError`` from the walk. The
    input then takes a derived name.
    """
    try:
        default_effective = resolve_effective_serializer_fields(
            serializer_class,
            operation_kind=operation_kind,
        )
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        # The probe's failure IS its answer: no constructible default shape.
        return None
    try:
        walked = _walk_serializer_fields(
            default_effective,
            model,
            provisional_name,
            serializer_class=serializer_class,
            is_partial=is_partial,
            optional_fields=frozenset(),
        )
    except ConfigurationError:
        return None
    return _ShapeIdentity.of(walked)


def build_serializer_input_class(
    serializer_class: type[DRFSerializer],
    *,
    operation_kind: str,
    fields: object = None,
    exclude: object = None,
    optional_fields: object = None,
    field_map: dict[str, DRFField] | None = None,
    nested_configs: Mapping[str, NestedSerializerConfig] | None = None,
    _nested_path: tuple[type[DRFBaseSerializer], ...] = (),
) -> tuple[type[object], SerializerInputShape]:
    """Build ONE ``@strawberry.input`` class from a serializer's schema-time fields.

    ``operation_kind`` is ``CREATE`` or ``PARTIAL`` (every field optional). ``optional_fields``,
    ``field_map`` and ``nested_configs`` are the mutation's ``Meta.optional_fields``, its schema
    hook's result and its ``Meta.nested_fields``. ``_nested_path`` is the internal recursion-path
    accumulator for the cycle / depth guard; direct callers omit it.

    A nullable input field (``allow_null=True`` OR optional) widens to ``annotation | None`` AND
    defaults to ``strawberry.UNSET``. GraphQL cannot express required-AND-nullable, so a
    ``required=True, allow_null=True`` field is omittable at coercion, and DRF raises its own
    field-keyed required error for the missing key. A non-nullable required field gets NO default,
    so GraphQL itself enforces its presence.

    The caller publishes the returned class under the shape's ``type_name``; nested input classes
    are deduplicated and published during the walk.
    """
    # The row-identity rule is the ROOT update input's: a nested level's rows are
    # written by the consumer's own ``create()`` / ``update()`` override.
    root_operation_kind = None if _nested_path else operation_kind
    effective = resolve_effective_serializer_fields(
        serializer_class,
        fields=fields,
        exclude=exclude,
        field_map=field_map,
        operation_kind=root_operation_kind,
    )
    _ = validate_nested_config_keys(serializer_class, effective, nested_configs)
    effective_optional: frozenset[str] = resolve_optional_fields(
        serializer_class,
        optional_fields,
        tuple(effective),
    )
    is_partial = operation_kind == PARTIAL
    if is_partial:
        # Update inputs validate the optional field names and then discard that override
        # for shape identity.
        effective_optional = frozenset()
    model = serializer_model(serializer_class)

    # The descriptor-derived name needs the walked specs, so the walk's choice enums are named
    # under the canonical one.
    provisional_name = serializer_input_type_name(
        serializer_class,
        operation_kind,
        is_full_shape=True,
    )

    walked = _walk_serializer_fields(
        effective,
        model,
        provisional_name,
        serializer_class=serializer_class,
        is_partial=is_partial,
        optional_fields=effective_optional,
        nested_configs=nested_configs,
        nested_path=(*_nested_path, serializer_class),
    )

    # The canonical name is reserved for the DEFAULT full shape: a hook returning a "full" shape
    # that differs from the default (a relation pointed at a different model, another description)
    # must not claim it too, or two distinct descriptors collide on it at materialize. An explicit
    # selector or a nonempty optional override takes a derived name even when it reproduces the
    # default fields.
    current_identity = _ShapeIdentity.of(walked)
    default_identity = _default_full_shape_identity(
        serializer_class,
        model,
        provisional_name,
        is_partial=is_partial,
        operation_kind=root_operation_kind,
    )
    is_full_shape = (
        default_identity is not None
        and current_identity == default_identity
        and not effective_optional
        and fields is None
        and exclude is None
    )
    type_name = serializer_input_type_name(
        serializer_class,
        operation_kind,
        is_full_shape=is_full_shape,
        field_specs=current_identity.field_specs,
        optional_fields=effective_optional,
    )

    input_cls = build_strawberry_input_class(type_name, walked.triples, sources=walked.sources)
    shape = SerializerInputShape(
        serializer_class=serializer_class,
        operation_kind=operation_kind,
        field_specs=current_identity.field_specs,
        emitted_annotations=current_identity.annotations,
        optional_fields=effective_optional,
        type_name=type_name,
    )
    _SERIALIZER_SHAPE_REGISTRY[type_name] = shape
    return input_cls, shape


# The serializer shape cache outlives one bind. Clear it with the generated-input
# ledgers before every bind so nested cache hits cannot suppress re-materialization and
# a rebuild re-walks every shape against the registry it finalizes.
_serializer_shape_build_cache: dict[
    SerializerInputShape,
    tuple[type[object], SerializerInputShape],
] = {}
clear_serializer_shape_build_cache: Callable[[], None] = _serializer_shape_build_cache.clear
register_subsystem_clear(
    clear_serializer_shape_build_cache,
    owner="rest_framework.shape_cache",
    before_bind=True,
)

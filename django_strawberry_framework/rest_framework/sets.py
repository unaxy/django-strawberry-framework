"""Declarations and input binding for DRF serializer mutations.

``SerializerMutation`` uses the ``DjangoMutation`` declaration registry and binder; its
``Meta.serializer_class`` supplies the model and the input fields. spec-039 Decision 6 holds the
``Meta`` contract. This module imports ``rest_framework.serializers`` at its top, so importing it
requires DRF.

The flavor deliberately has **no** coarse ``get_serializer`` constructor hook: ``partial`` and the
authorized actor's ``context["request"]`` cannot be entrusted to a consumer-overridable
constructor, so the resolver constructs the serializer, and
``rest_framework/resolvers.py::_serializer_kwargs`` lays the framework-owned arguments over what
``get_serializer_kwargs`` returns.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from rest_framework import serializers
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import CREATE
from django_strawberry_framework.mutations.operations import (
    NON_DELETE_OPERATION_INPUT_KIND,
    NON_DELETE_WRITE_OPERATIONS,
)
from django_strawberry_framework.mutations.sets import DjangoMutation
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import dict_of, is_mapping, require
from django_strawberry_framework.utils.inputs import (
    normalize_field_name_sequence,
    reject_unknown_meta_keys,
)
from django_strawberry_framework.write_mixins import (
    MODEL_BACKED_WRITE_META_KEYS,
    _ValidatedMutationMeta,
    build_and_stash_input,
    model_backed_permission_and_lock,
    normalize_meta_field_selection,
    own_backing_class,
    require_backing_class,
    require_operation,
    require_subclass,
    resolve_backed_model_or_raise,
    resolve_meta_model,
)

from .inputs import (
    SERIALIZER_INPUTS_MODULE_PATH,
    NestedSerializerConfig,
    SerializerInputShape,
    _is_serializer_class,
    _proven_nested_configs,
    build_serializer_input_class,
    dedupe_serializer_input_shape,
    guard_create_required_serializer_fields,
    guard_nested_recursion,
    materialize_serializer_input_class,
    raise_writable_source_ownership_errors,
    read_nested_serializer_fields,
    require_nested_fields_mapping,
    resolve_effective_serializer_fields,
    resolve_injected_field_specs,
    resolve_optional_fields,
    runtime_validated_data_fields,
    serializer_input_slot,
    serializer_model,
    writable_serializer_fields,
)
from .inputs import (
    get_serializer_for_schema as _default_serializer_schema_fields,
)
from .serializer_converter import is_nested_serializer_field, nested_serializer_child

if TYPE_CHECKING:
    from collections.abc import Mapping

    from strawberry.types import Info

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.inputs import InputFieldSpec

    from .hook_context import SerializerHookContext
    from .serializer_converter import DRFBaseSerializer, DRFField, DRFSerializer

# The serializer ``Meta``'s allowed-key set (spec-039 Decision 6), composed from
# the shared ``MODEL_BACKED_WRITE_META_KEYS`` plus serializer-specific keys.
_ALLOWED_SERIALIZER_META_KEYS: frozenset[str] = MODEL_BACKED_WRITE_META_KEYS | frozenset(
    {
        "serializer_class",
        "optional_fields",
        "injected_fields",
        "nested_fields",
    },
)


def _validate_schema_field_map(name: str, field_map: object) -> dict[str, DRFField]:
    """Validate and snapshot the map returned by ``get_serializer_for_schema``.

    The hook is consumer code, so a malformed result becomes a ``ConfigurationError`` here instead
    of an ``AttributeError`` / ``TypeError`` later in class creation or finalization. Each key must
    spell its field's bound name, and the snapshot keys are exact strings. The map and each value
    are tested with ``isinstance``, so a subclass and a faithful proxy (``SimpleLazyObject``) pass.

    A key is not held to the identifier rule here: only the KEPT input set is
    (``rest_framework/inputs.py::resolve_effective_serializer_fields``), so a read-only or
    narrowed-away field may carry any name.
    """
    if not is_mapping(field_map):
        raise ConfigurationError(
            f"SerializerMutation {name}.get_serializer_for_schema() must return a mapping of "
            f"field name -> DRF serializers.Field; got {field_map!r}.",
        )
    normalized: dict[str, DRFField] = {}
    errors: list[str] = []
    for key, field in dict_of(field_map).items():
        if not isinstance(field, serializers.Field):
            errors.append(f"field {key!r} must be a DRF serializers.Field; got {field!r}")
            continue
        if not isinstance(key, str) or field.field_name != key:
            errors.append(
                f"field-map key {key!r} does not match the DRF field's bound name "
                f"{field.field_name!r}",
            )
            continue
        normalized[introspection.text(key)] = field

    if errors:
        details = "; ".join(errors)
        raise ConfigurationError(
            f"SerializerMutation {name}.get_serializer_for_schema() returned an invalid field "
            f"map: {details}. Return a mapping of bound field name -> DRF serializers.Field.",
        )
    return normalized


def _validate_serializer_nested_fields(
    name: str,
    serializer_class: type[DRFSerializer],
    operation: str,
    field_map: Mapping[str, DRFField],
    nested_fields: object,
) -> Mapping[str, NestedSerializerConfig] | None:
    """Validate + normalize ``Meta.nested_fields`` at class creation.

    ``_proven_nested_configs`` proves the root level's entries; the deeper levels are checked by
    the source-ownership walk and the recursive build. A nonempty declaration also requires the
    serializer to override the write method the ``operation`` uses, because the framework NEVER
    saves the nested relation and DRF's default method refuses nested data. Returns the normalized
    ``dict`` (``None`` when unset).
    """
    if nested_fields is None:
        return None
    proven = _proven_nested_configs(
        serializer_class,
        field_map,
        dict_of(require_nested_fields_mapping(name, nested_fields)),
        name,
    )
    normalized = {field_name: config for field_name, (config, _field) in proven.items()}
    if not normalized:
        # An EMPTY declaration passes no nested data, so it demands no create()/update() override.
        return normalized
    # The DRF write method shares the operation's name, so the method IS the operation.
    write_method = operation
    if not introspection.overrides(serializer_class, serializers.ModelSerializer, write_method):
        raise ConfigurationError(
            f"SerializerMutation {name}.Meta.nested_fields is declared, but "
            f"{serializer_class.__name__} "
            f"does not override {write_method}(); DRF's default ModelSerializer.{write_method}() "
            "raises on writable nested data (an AssertionError that would escape the error "
            f"envelope). Implement {write_method}() to perform the nested write yourself (the "
            "framework decodes + validates the nested data but never auto-saves the relation), or "
            "remove Meta.nested_fields.",
        )
    return normalized


def _assert_schema_source_ownership(
    name: str,
    field_map: Mapping[str, DRFField],
    *,
    serializer_class: type[DRFSerializer],
    supplied_fields: set[str],
    apply_defaults: bool,
    nested_fields: Mapping[str, NestedSerializerConfig] | None = None,
    path: str = "",
    nested_path: tuple[type[DRFBaseSerializer], ...] = (),
) -> None:
    """Reject star / colliding writable sources at schema time (root + nested).

    The root surface (effective input + injected) and every opted-in nested level run this one
    walker, so their wording cannot drift apart. Each level passes its own serializer's
    ``Meta.model`` (``None`` for a model-less nested serializer), so sources are keyed by the model
    field they resolve to at that level.
    """
    runtime_fields = runtime_validated_data_fields(
        field_map,
        supplied_fields=supplied_fields,
        apply_defaults=apply_defaults,
    )
    runtime_sources = {field_name: field.source for field_name, field in runtime_fields.items()}
    location = f"nested serializer path {path!r}" if path else None
    raise_writable_source_ownership_errors(
        name,
        runtime_sources,
        location=location,
        model=serializer_model(serializer_class),
    )
    nested_configs = _proven_nested_configs(
        serializer_class,
        {k: v for k, v in field_map.items() if k in supplied_fields},
        nested_fields,
    )
    for field_name, (config, nested_field) in nested_configs.items():
        child_serializer, _many = nested_serializer_child(nested_field)
        child_class = type(child_serializer)
        guard_nested_recursion(child_class, nested_path, field_name)
        child_fields = read_nested_serializer_fields(child_serializer)
        effective = resolve_effective_serializer_fields(
            child_class,
            fields=config.fields,
            exclude=config.exclude,
            field_map=child_fields,
        )
        child_path = f"{path}.{field_name}" if path else field_name
        _assert_schema_source_ownership(
            name,
            child_fields,
            serializer_class=child_class,
            supplied_fields=set(effective),
            apply_defaults=apply_defaults,
            nested_fields=config.nested_fields,
            path=child_path,
            nested_path=(*nested_path, child_class),
        )


class SerializerMutation(DjangoMutation):
    """A DRF-``ModelSerializer``-backed write mutation (spec-039 Decision 6).

    The shared ``DjangoMutation`` metaclass validates and registers the declaration.
    Finalization binds the model's primary ``DjangoType``, materializes its payload,
    and generates the input from the serializer's schema-time fields.

    A concrete subclass declares ``Meta.serializer_class`` (a
    ``serializers.ModelSerializer`` subclass with a concrete ``Meta.model``) +
    ``Meta.operation in {"create", "update"}`` (plus optional ``Meta.fields`` /
    ``Meta.exclude`` / ``Meta.optional_fields`` / ``Meta.injected_fields`` /
    ``Meta.nested_fields`` / ``Meta.select_for_update`` / ``Meta.permission_classes``).
    """

    # Resolve the lazy data reference in the serializer-input namespace.
    input_module_path: ClassVar[str] = SERIALIZER_INPUTS_MODULE_PATH

    # The schema-time specs for ``Meta.injected_fields``, stashed at bind so the resolver
    # scopes an injected relation's queryset as it scopes an input field's. ``[]`` when no
    # fields are injected.
    if TYPE_CHECKING:
        _injected_field_specs: ClassVar[list[InputFieldSpec]]
    else:
        _injected_field_specs = None

    # The consumer's nested ``Meta`` (declared on every concrete subclass; the metaclass
    # validates it before the snapshot exists).
    Meta: ClassVar[type[object]]

    @classmethod
    @override
    def _resolve_model(cls, meta: type[object]) -> object:
        """Resolve the model from ``Meta.serializer_class.Meta.model``.

        Return ``None`` when a link in that chain is missing. The declaration validator
        checks the serializer class before resolving the model and reports an unresolved model
        as ``ConfigurationError``.
        """
        return resolve_meta_model(meta, key="serializer_class", meta_attr="Meta")

    @classmethod
    @override
    def _validate_meta(cls, meta: object) -> _ValidatedMutationMeta:
        """Validate a serializer-mutation ``Meta`` at class creation (spec-039 Decision 6).

        An invalid declaration raises ``ConfigurationError``; an exception
        ``get_serializer_for_schema`` lets escape propagates unchanged. The serializer-class checks
        run BEFORE ``_resolve_model``, so a wrong-type or model-less serializer is a clean error,
        never a raw ``AttributeError``.

        An unset ``permission_classes`` takes the ``DjangoModelPermission`` default (spec-039
        Decision 11). The snapshot stores the selectors as normalized tuples, so a one-shot
        iterable survives until finalization. An update validates the ``optional_fields`` names and
        is otherwise independent of them, since every field of its input is optional.
        """
        name = cls.__name__
        meta = reject_unknown_meta_keys(
            f"SerializerMutation {name}",
            meta,
            _ALLOWED_SERIALIZER_META_KEYS,
        )

        serializer_class: type[DRFSerializer] = require_subclass(
            name,
            require_backing_class(
                name,
                meta,
                key="serializer_class",
                base_label="SerializerMutation",
                expected_label="serializers.ModelSerializer",
            ),
            base_label="SerializerMutation",
            key="serializer_class",
            expected=serializers.Serializer,
            expected_label="DRF serializers.Serializer",
        )
        if not issubclass(serializer_class, serializers.ModelSerializer):
            raise ConfigurationError(
                f"SerializerMutation {name}.Meta.serializer_class "
                f"{serializer_class.__name__} "
                "must be a serializers.ModelSerializer with a concrete Meta.model; a plain "
                "serializers.Serializer has no backing model + no DjangoType to return.",
            )

        model = resolve_backed_model_or_raise(
            cls,
            meta,
            base_label="SerializerMutation",
            key="serializer_class",
            noun="ModelSerializer",
        )

        operation = require_operation(
            "SerializerMutation",
            name,
            meta,
            allowed=NON_DELETE_WRITE_OPERATIONS,
        )

        fields, exclude = normalize_meta_field_selection(
            meta,
            flavor="SerializerMutation",
            fields_ordered=True,
        )
        # Through the OVERRIDABLE hook, so a serializer whose ``.fields`` cannot be read no-arg is
        # validated through the consumer's override.
        field_map = _validate_schema_field_map(name, cls.get_serializer_for_schema())
        effective = resolve_effective_serializer_fields(
            serializer_class,
            fields=fields,
            exclude=exclude,
            field_map=field_map,
            operation_kind=NON_DELETE_OPERATION_INPUT_KIND[operation],
        )
        # Checked here as the earliest point; the bind resolves the names again for the shape.
        optional_fields = normalize_field_name_sequence(
            introspection.mro_attr(meta, "optional_fields"),
            label="optional_fields",
            flavor="SerializerMutation",
            ordered=False,
        )
        _ = resolve_optional_fields(serializer_class, optional_fields, tuple(effective))
        injected_fields = normalize_field_name_sequence(
            introspection.mro_attr(meta, "injected_fields"),
            label="injected_fields",
            flavor="SerializerMutation",
            ordered=False,
        )
        if injected_fields:
            writable = writable_serializer_fields(field_map)
            unknown_injected = [name for name in injected_fields if name not in writable]
            if unknown_injected:
                raise ConfigurationError(
                    f"SerializerMutation {name}.Meta.injected_fields names field(s) that are "
                    f"unknown or non-writable at schema time: {sorted(unknown_injected)!r}. "
                    "Injected fields must use the same writable field basis as generated input "
                    "fields; read_only and HiddenField entries cannot accept injected data.",
                )
            # Left in the input, the client's value and the hook's would silently compete for one
            # serializer key.
            exposed_injected = sorted(set(injected_fields) & set(effective))
            if exposed_injected:
                raise ConfigurationError(
                    f"SerializerMutation {name}.Meta.injected_fields names field(s) "
                    f"{exposed_injected!r} that are still in the generated GraphQL input; an "
                    "injected field is server-supplied and must be narrowed out of the input "
                    "(Meta.fields / Meta.exclude). Remove it from the input or from "
                    "Meta.injected_fields.",
                )
            # The bind resolves injected specs through the flat field converter, whose refusal of a
            # nested field names an opt-in the declaration may already carry.
            nested_injected = sorted(
                field_name
                for field_name in injected_fields
                if is_nested_serializer_field(writable[field_name])
            )
            if nested_injected:
                raise ConfigurationError(
                    f"SerializerMutation {name}.Meta.injected_fields names nested serializer "
                    f"field(s) {nested_injected!r}; a nested Serializer / ListSerializer field "
                    "cannot accept injected data. Expose it in the generated input under "
                    "Meta.nested_fields instead; the serializer's write method owns the nested "
                    "write.",
                )
        nested_fields = _validate_serializer_nested_fields(
            name,
            serializer_class,
            operation,
            field_map,
            introspection.mro_attr(meta, "nested_fields"),
        )
        # Every field that can contribute to ``validated_data`` counts, not only the input and
        # injected ones: on a create, a ``HiddenField`` or a narrowed-out field with a default can
        # silently replace client data written to the same model field.
        _assert_schema_source_ownership(
            name,
            field_map,
            serializer_class=serializer_class,
            supplied_fields=set(effective) | set(injected_fields or ()),
            apply_defaults=operation == CREATE,
            nested_fields=nested_fields,
            nested_path=(serializer_class,),
        )

        permission_classes, select_for_update = model_backed_permission_and_lock(
            name,
            meta,
            flavor="SerializerMutation",
        )

        return _ValidatedMutationMeta(
            model=model,
            operation=operation,
            fields=fields,
            exclude=exclude,
            permission_classes=permission_classes,
            serializer_class=serializer_class,
            optional_fields=optional_fields,
            injected_fields=injected_fields,
            select_for_update=select_for_update,
            nested_fields=nested_fields,
        )

    @classmethod
    def get_serializer_for_schema(cls) -> dict[str, DRFField]:
        """Return the serializer's SCHEMA-TIME field map (the overridable Decision-7 hook).

        The input is generated before any request exists, so the default constructs
        ``serializer_class()`` with no args and reads its ``.fields``. A serializer that cannot
        answer that way - its constructor requires kwargs, or its ``get_fields()`` needs
        ``self.context`` - **overrides this classmethod** to return a stable, request-INDEPENDENT
        field map (spec-039 Decision 7). ``get_serializer_kwargs`` shapes the per-request
        serializer and cannot substitute for it.

        Consulted at class-creation validation AND at the phase-2.5 ``build_input`` bind; never on
        the query path. The hook is trusted to return the same shape on every call: the bind builds
        the input from its own read.
        """
        # Both windows read the serializer class ``_validate_meta`` gated before this hook runs.
        serializer_class = require(
            own_backing_class(cls, "serializer_class"),
            _is_serializer_class,
        )
        return _default_serializer_schema_fields(serializer_class)

    @classmethod
    @override
    def build_input(
        cls,
        meta: _ValidatedMutationMeta,
        primary_type: type[DjangoType],
    ) -> type[object] | None:
        """Build and materialize the serializer-derived input for this operation.

        Identical ``SerializerInputShape`` descriptors reuse one class. The descriptor exists only
        once the build has walked, so the build runs before the lookup.

        The schema hook is read once per bind. The create-required guard runs PER declaration,
        before that lookup (``guard_create_required_serializer_fields``). The bind also stashes the
        reverse-map specs of the input and of ``Meta.injected_fields`` on the mutation, for the
        resolver.
        """
        # The serializer input derives from the serializer, not the model primary.
        del primary_type
        operation_kind = NON_DELETE_OPERATION_INPUT_KIND[meta.operation]
        # The serializer flavor's ``_validate_meta`` stored a validated serializer class.
        serializer_class = require(meta.serializer_class, _is_serializer_class)
        field_map = _validate_schema_field_map(cls.__name__, cls.get_serializer_for_schema())
        effective = resolve_effective_serializer_fields(
            serializer_class,
            fields=meta.fields,
            exclude=meta.exclude,
            field_map=field_map,
            operation_kind=operation_kind,
        )
        cls._injected_field_specs = resolve_injected_field_specs(
            serializer_class,
            field_map,
            meta.injected_fields,
            operation_kind=operation_kind,
        )

        def _build() -> tuple[type[object], SerializerInputShape]:
            if operation_kind == CREATE:
                guard_create_required_serializer_fields(
                    serializer_class,
                    effective,
                    injected_fields=meta.injected_fields,
                    field_map=field_map,
                )
            input_cls, shape = build_serializer_input_class(
                serializer_class,
                operation_kind=operation_kind,
                fields=meta.fields,
                exclude=meta.exclude,
                optional_fields=meta.optional_fields,
                field_map=field_map,
                nested_configs=meta.nested_fields,
            )
            return dedupe_serializer_input_shape(input_cls, shape)

        def _materialize(name: str, input_cls: type[object], owner: str) -> None:
            materialize_serializer_input_class(name, input_cls, owner)
            # The ``data:`` reference names this mutation's slot (``input_type_name``).
            materialize_serializer_input_class(serializer_input_slot(cls), input_cls, owner)

        return build_and_stash_input(
            cls,
            build=_build,
            materialize=_materialize,
            specs_of=lambda shape: list(shape.field_specs),
        )

    @classmethod
    @override
    def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
        """Return the name the ``data:`` reference resolves: this mutation's input slot.

        The field factory calls this before finalization, so it reads nothing the bind
        decides; see ``serializer_input_slot``.
        """
        del meta
        return serializer_input_slot(cls)

    def get_serializer_kwargs(
        self,
        info: Info[object, object],
        *,
        data: Mapping[str, object],
        hook_context: SerializerHookContext,
    ) -> dict[str, object]:
        """Return the default serializer-construction kwargs - CONSTRUCTOR-ONLY, resolver-consumed.

        Override this to add constructor kwargs (an extra ``context`` key, a constructor argument
        like ``tenant``), never to reshape the write itself.

        **``data``, ``instance``, ``partial``, ``context["request"]``, and
        ``context["write_alias"]`` are FRAMEWORK-OWNED**, set over the hook's return: a ``data``
        returned here is replaced. ``data`` arrives as a shallow copy of the decoded client data
        plus the injected values. To supply a required field the input narrows away, use
        ``Meta.injected_fields`` + ``get_serializer_injected_data``. The framework sets
        ``instance`` and ``partial=True`` on update alone; a hook returning either on create is
        outside this contract.

        ``context["write_alias"]`` is the transaction's database alias: custom serializer code that
        queries should route through it. ``hook_context`` is the frozen ``SerializerHookContext``
        (``operation`` / ``write_alias`` / ``instance_pk``); the live located row never reaches a
        hook.
        """
        del info, hook_context  # the default ignores them; an override may consult them.
        # Update injects ``instance`` from the framework merge, never from this hook.
        return {"data": data}

    def get_serializer_injected_data(
        self,
        info: Info[object, object],
        *,
        data: Mapping[str, object],
        hook_context: SerializerHookContext,
    ) -> dict[str, object]:
        """Supply the ``Meta.injected_fields`` values merged into the serializer data.

        The resolver merges this hook's return over the decoded client data. The keys must be
        exactly the ``Meta.injected_fields``, which class creation keeps OUT of the GraphQL input.
        NOTHING checks the returned keys against that declaration: an undeclared key is merged too.
        It replaces a client value of the same name, and an undeclared relation the input does not
        expose is looked up without the visibility scope. The default injects nothing - a mutation
        declaring ``Meta.injected_fields`` MUST override this.

        ``data`` is a shallow copy of the decoded client data (uploads appear as the uploaded files
        themselves, so a hook that reads one must not exhaust its stream); ``hook_context`` is the
        frozen ``SerializerHookContext`` - ``instance_pk`` is the authorized target's pk snapshot
        on update (``None`` on create).
        """
        del info, data, hook_context  # the default injects nothing; overrides may consult.
        return {}

    def get_serializer_save_kwargs(
        self,
        info: Info[object, object],
        *,
        data: Mapping[str, object],
        hook_context: SerializerHookContext,
    ) -> dict[str, object]:
        """Return extra kwargs for ``serializer.save(**kwargs)``.

        For request-derived data the serializer expects at SAVE time
        (``serializer.save(notify=True)``) rather than in its constructor
        (``get_serializer_kwargs``). DRF merges the save kwargs over ``serializer.validated_data``.
        A validation or integrity error this hook raises maps to the error envelope like one from
        ``save()``. The default returns ``{}``.

        ``data`` is a shallow copy of the decoded client data, without the injected values;
        ``hook_context`` is the frozen ``SerializerHookContext``.
        """
        del info, data, hook_context  # the default injects nothing; overrides may consult.
        return {}

    # Imported by name at resolve time, so this module has no load-time edge to the resolver.
    _resolver_entry: ClassVar[str] = (
        "django_strawberry_framework.rest_framework.resolvers.resolve_serializer_sync"
    )

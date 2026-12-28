"""``DjangoMutation`` declarations, model-backed validation, and phase-2.5 binding.

A concrete subclass declares a nested ``Meta``. ``write_mixins.py::DjangoMutationMetaclass``
has the class validate it and records the class in the declaration registry here, which
``bind_mutations`` drains at phase 2.5 (spec-036 Decisions 5, 11 and 12). A declaration after
finalization is refused.

The bind walks that registry, not ``registry.iter_definitions()``: a ``DjangoMutation`` is NOT a
``DjangoType`` sidecar. Its ``Meta`` is its own namespace too, so the allowed keys here never
extend ``types/base.py``'s.

A declared mutation no ``DjangoMutationField`` exposes is bound but never resolved.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, TypeGuard, get_origin

import strawberry
from asgiref.sync import sync_to_async
from strawberry.types import get_object_definition
from strawberry.types.base import StrawberryContainer, StrawberryMaybe

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_class,
    read_attr,
    require,
)
from django_strawberry_framework.utils.inputs import (
    InputFieldSpec,
    get_or_store_shape_build,
    reject_unknown_meta_keys,
)
from django_strawberry_framework.utils.relations import is_model_class
from django_strawberry_framework.utils.typing import peel_strawberry_containers
from django_strawberry_framework.utils.write_values import relation_takes_global_id
from django_strawberry_framework.write_mixins import (
    MODEL_BACKED_WRITE_META_KEYS,
    DeclarationRegistry,
    DjangoMutationMetaclass,
    _ValidatedMutationMeta,
    bind_write_declarations,
    dispatch_resolver_entry,
    model_backed_permission_and_lock,
    normalize_meta_field_selection,
    require_model_class,
    require_operation,
)

from .inputs import (
    INPUTS_MODULE_PATH,
    build_mutation_input,
    editable_input_fields,
    materialize_mutation_input_class,
    model_column_input_attr,
    mutation_input_field_specs,
    mutation_input_shape,
    relation_input_annotation,
)
from .operations import (
    _OPERATION_INPUT_OVERRIDE_ATTR,
    _VALID_OPERATIONS,
    NON_DELETE_OPERATION_INPUT_KIND,
)
from .permissions import run_permission_classes

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from django.db import models
    from strawberry.types import Info
    from strawberry.types.base import WithStrawberryObjectDefinition

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.write_mixins import _BoundDeclaration

    from .inputs import ModelFieldIndex


# The mutation ``Meta``'s own allowed-key set, separate from
# ``types/base.py::ALLOWED_META_KEYS`` (spec-036 Decision 12).
_ALLOWED_MUTATION_META_KEYS: frozenset[str] = MODEL_BACKED_WRITE_META_KEYS | frozenset(
    {"model", "input_class", "partial_input_class"},
)


# Keyed by input shape and override class (``None`` for a generated input), so declarations that
# match in both share one class: the materialization ledger refuses two classes under one name
# (spec-036 Decision 6). The pre-bind reset empties it, so a class a failed pass built never
# reaches a retry.
_shape_build_cache: dict[
    tuple[type[models.Model], str, frozenset[str], type[object] | None],
    type[object],
] = {}
clear_mutation_shape_build_cache: Callable[[], None] = _shape_build_cache.clear
register_subsystem_clear(
    clear_mutation_shape_build_cache,
    owner="mutations.shape_cache",
    before_bind=True,
)


_mutation_declaration_registry: DeclarationRegistry[type[DjangoMutation]] = DeclarationRegistry(
    "DjangoMutation",
)
register_mutation: Callable[[type[DjangoMutation]], None] = _mutation_declaration_registry.register
clear_mutation_registry: Callable[[], None] = _mutation_declaration_registry.clear
iter_mutations: Callable[[], tuple[type[DjangoMutation], ...]] = (
    _mutation_declaration_registry.iter_
)
register_subsystem_clear(clear_mutation_registry, owner="mutations.declarations")


def _is_input_type(value: object) -> TypeGuard[type[WithStrawberryObjectDefinition]]:
    """Return whether the value is a Strawberry input class."""
    definition = get_object_definition(value) if is_class(value) else None
    return definition is not None and definition.is_input


def _declares_maybe(strawberry_type: object) -> bool:
    """Return whether a Strawberry field type wraps ``strawberry.Maybe`` at any container depth."""
    while isinstance(strawberry_type, StrawberryContainer):
        if isinstance(strawberry_type, StrawberryMaybe):
            return True
        strawberry_type = strawberry_type.of_type
    return False


def _validate_input_class(
    mutation_name: str,
    input_class: object,
    *,
    attr_name: str,
    operation_kind: str,
    model: type[models.Model],
    fields: tuple[str, ...] | None,
    exclude: tuple[str, ...] | None,
) -> type[WithStrawberryObjectDefinition]:
    """Validate a consumer ``input_class`` / ``partial_input_class``.

    It must be a ``@strawberry.input`` type whose every field name is one the generator emits for
    this selection (``model_column_input_attr``), else ``ConfigurationError``: the decode maps an
    attr back to its column by that name (spec-036 Decision 6). A relation field's type waits for
    the bind, when the target's primary type is known.
    """
    if not _is_input_type(input_class):
        raise ConfigurationError(
            f"DjangoMutation {mutation_name}.Meta.{attr_name} must be a "
            f"@strawberry.input-decorated type; got {input_class!r}.",
        )

    expected = {
        model_column_input_attr(field)
        for field in editable_input_fields(
            model,
            fields=fields,
            exclude=exclude,
            operation_kind=operation_kind,
        )
    }
    supplied = {field.python_name for field in input_class.__strawberry_definition__.fields}
    diverging = sorted(supplied - expected)
    if diverging:
        raise ConfigurationError(
            f"DjangoMutation {mutation_name}.Meta.{attr_name} declares field(s) "
            f"{diverging!r} that diverge from the generated naming scheme "
            f"(scalars use the model field name, forward FK/OneToOne use "
            f"`<field>_id`, M2M uses the field name). Expected names: "
            f"{sorted(expected)!r}.",
        )
    return input_class


class DjangoMutation(metaclass=DjangoMutationMetaclass):
    """Consumer-facing write-side base class (spec-036 Decision 3 / Decision 5).

    A concrete mutation declares a nested ``class Meta`` with ``model`` and ``operation``, and
    optionally ``input_class`` / ``partial_input_class``, ``fields`` / ``exclude``,
    ``permission_classes`` and ``select_for_update``. The ``Meta`` is validated when the class is
    created, and the generated input and payload are published at finalization. The mutation is
    inert until a ``DjangoMutationField`` exposes it.
    """

    # The validated ``Meta`` snapshot the metaclass stashes on a concrete
    # subclass; the bind and the resolver read it. ``None`` on the abstract
    # base (which carries no ``Meta``). A type checker sees the snapshot's own
    # type, since the pipeline reads only a validated subclass's snapshot, never
    # the abstract base's ``None``.
    if TYPE_CHECKING:
        _mutation_meta: ClassVar[_ValidatedMutationMeta]
        #: The consumer's nested ``class Meta`` a concrete mutation declares (the
        #: abstract base declares none, so there is no run-time default).
        Meta: ClassVar[type]
    else:
        _mutation_meta = None

    #: The declaration ledger ``DjangoMutationMetaclass`` registers a concrete subclass in.
    _register_declaration: ClassVar[Callable[[type[DjangoMutation]], None]] = staticmethod(
        register_mutation,
    )

    # Bind outputs store the resolved primary type, the operation's input
    # class, and the materialized payload name. Field mounting derives its
    # lazy references before bind through the declaration's naming hooks.
    if TYPE_CHECKING:
        _primary_type: ClassVar[type[DjangoType]]
        _payload_type_name: ClassVar[str]
    else:
        _primary_type = _payload_type_name = None
    _input_class: ClassVar[type[object] | None] = None
    # Bind-stashed reverse map the model decode rides
    # (``utils/write_values.py::decode_provided_fields``). Empty until bind (and
    # stays empty for ``delete``, which has no input). Form / serializer
    # subclasses overwrite ``_input_field_specs`` with their own flavor map.
    _input_field_specs: ClassVar[Sequence[InputFieldSpec]] = ()
    _model_fields_by_attr: ClassVar[ModelFieldIndex | None] = None

    @classmethod
    def _resolve_model(cls, meta: type[object]) -> object:
        """Resolve the mutation's Django model from ``Meta`` (the model-resolution seam).

        ``Meta.model`` here, ``None`` when absent; the ``ModelForm`` and serializer flavors
        override it. The value is as the consumer wrote it: ``_validate_meta`` checks that it is a
        model class.
        """
        return introspection.mro_attr(meta, "model")

    @classmethod
    def _validate_meta(cls, meta: object) -> _ValidatedMutationMeta:
        """Validate a concrete mutation's nested ``Meta`` at class creation (spec-036 Decision 5).

        The overridable validation seam the metaclass invokes; the ``ModelForm`` and serializer
        flavors have their own matrices. The model default raises ``ConfigurationError`` for:

        - a key outside ``_ALLOWED_MUTATION_META_KEYS`` in ``Meta``'s own body;
        - a ``model`` that is missing or no Django model class;
        - an ``operation`` other than ``create``, ``update`` or ``delete``;
        - ``fields`` with ``exclude``, or either on a delete, which takes no input;
        - a create or update selection ``editable_input_fields`` refuses;
        - an input override the operation does not read, or one ``_validate_input_class`` refuses;
        - a bad ``permission_classes`` or ``select_for_update`` value.
        """
        name = cls.__name__
        meta = reject_unknown_meta_keys(
            f"DjangoMutation {name}",
            meta,
            _ALLOWED_MUTATION_META_KEYS,
        )

        model = cls._resolve_model(meta)
        if model is None:
            raise ConfigurationError(
                f"DjangoMutation {name}.Meta declares no resolvable model; set Meta.model.",
            )
        model = require_model_class(name, model, base_label="DjangoMutation")

        operation = require_operation("DjangoMutation", name, meta, allowed=_VALID_OPERATIONS)

        fields, exclude = normalize_meta_field_selection(
            meta,
            flavor="DjangoMutation",
            fields_ordered=False,
        )
        if fields is not None and exclude is not None:
            raise ConfigurationError(
                f"DjangoMutation {name}.Meta declares both `fields` and `exclude`; "
                "supply at most one.",
            )
        if operation == "delete" and (fields is not None or exclude is not None):
            # They would have no effect, and ``editable_input_fields`` never runs for a delete,
            # so even a misspelled name in them would finalize silently.
            raise ConfigurationError(
                f"DjangoMutation {name}.Meta.operation is 'delete', which is id-only and "
                "takes no input; remove the inapplicable Meta.fields / Meta.exclude.",
            )

        # The bind runs this selector again; running it here raises before the class registers.
        if operation != "delete":
            _ = editable_input_fields(
                model,
                fields=fields,
                exclude=exclude,
                operation_kind=NON_DELETE_OPERATION_INPUT_KIND[operation],
            )

        # ``build_input`` selects the override through this same table.
        overrides: dict[str, type[WithStrawberryObjectDefinition]] = {}
        for applies_to, override_key in _OPERATION_INPUT_OVERRIDE_ATTR.items():
            declared = introspection.mro_attr(meta, override_key)
            if declared is None:
                continue
            if operation != applies_to:
                raise ConfigurationError(
                    f"DjangoMutation {name}.Meta.{override_key} applies only to "
                    f"operation='{applies_to}' (it customizes the {applies_to} input); this "
                    f"mutation declares operation={operation!r}, so Meta.{override_key} would be "
                    "silently ignored at the bind. Remove it.",
                )
            overrides[override_key] = _validate_input_class(
                name,
                declared,
                attr_name=override_key,
                operation_kind=NON_DELETE_OPERATION_INPUT_KIND[operation],
                model=model,
                fields=fields,
                exclude=exclude,
            )

        permission_classes, select_for_update = model_backed_permission_and_lock(
            name,
            meta,
            flavor="DjangoMutation",
        )

        return _ValidatedMutationMeta(
            model=model,
            operation=operation,
            input_class=overrides.get("input_class"),
            partial_input_class=overrides.get("partial_input_class"),
            fields=fields,
            exclude=exclude,
            permission_classes=permission_classes,
            select_for_update=select_for_update,
        )

    # Namespace of the lazy ``data:`` reference; the form and serializer flavors set their own.
    input_module_path: ClassVar[str] = INPUTS_MODULE_PATH

    @classmethod
    def build_input(
        cls,
        meta: _ValidatedMutationMeta,
        primary_type: type[DjangoType],
    ) -> type[object] | None:
        """Build + materialize the operation's generated input class (the bind hook seam).

        ``bind_write_declarations`` calls it; the ``ModelForm`` and serializer flavors override it.
        The model default returns ``None`` for a ``delete``, and otherwise also stashes
        ``_input_field_specs`` and ``_model_fields_by_attr`` for the decode.

        A consumer ``input_class`` / ``partial_input_class`` is **merged**: the generator fills in
        the fields it does not declare. A ``strawberry.Maybe`` field in it, or a relation to a
        Relay target retyped away from the generated id, raises ``ConfigurationError`` here
        (spec-036 Decision 6).
        """
        del primary_type  # the model input resolves each RELATED model's primary itself.
        operation_kind = NON_DELETE_OPERATION_INPUT_KIND.get(meta.operation)
        if operation_kind is None:
            return None  # delete: id-only, no input.
        model = meta.backing_model
        shape = mutation_input_shape(
            model,
            operation_kind,
            fields=meta.fields,
            exclude=meta.exclude,
        )
        owner = f"the input of {cls.__module__}.{cls.__qualname__}"
        # The operation table names the override slot this operation honors.
        override_attr = _OPERATION_INPUT_OVERRIDE_ATTR[meta.operation]
        declared = read_attr(meta, override_attr)
        if declared is None:
            input_cls = get_or_store_shape_build(
                _shape_build_cache,
                (*shape.cache_key, None),
                lambda: build_mutation_input(model, shape),
            )
            materialize_mutation_input_class(input_cls.__name__, input_cls, owner)
        else:
            consumer_input = require(declared, _is_input_type)
            consumer_fields = {
                field.python_name: field
                for field in consumer_input.__strawberry_definition__.fields
            }
            maybe_attrs = sorted(
                name for name, field in consumer_fields.items() if _declares_maybe(field.type)
            )
            if maybe_attrs:
                raise ConfigurationError(
                    f"DjangoMutation {cls.__name__}.Meta.{override_attr} declares "
                    f"{maybe_attrs!r} as strawberry.Maybe, which the input decode does not "
                    "unwrap: a provided value would reach it as its Some(...) wrapper and an "
                    "omitted field without a default as an explicit null. Declare a plain type; "
                    "an optional field defaulting to strawberry.UNSET is left out of the write "
                    "when omitted.",
                )
            # Lock each relation override to a Relay target to the generated id's
            # ``strawberry.ID`` core and container shape (spec-036 Decision 6). It runs here,
            # not at class creation, because the Relay check reads ``registry.get``, populated
            # only at finalization. A ``relay.GlobalID`` core would also render the input
            # ``GlobalID`` under ``relay_use_legacy_global_id`` while the root ``id:`` stays
            # ``ID``.
            for field in shape.selected:
                if not getattr(field, "is_relation", False):
                    continue
                # A relation field's ``related_model`` is its resolved target model class.
                related_primary_type = registry.get(require(field.related_model, is_model_class))
                if not relation_takes_global_id(related_primary_type):
                    continue  # raw-pk relation (non-Relay target): no GlobalID decode to feed.
                python_attr, annotation = relation_input_annotation(
                    field,
                    related_primary_type=related_primary_type,
                )
                consumer_field = consumer_fields.get(python_attr)
                if consumer_field is None:
                    continue  # not overridden; the generated ID remainder is used.
                expected_depth = 1 if get_origin(annotation) is list else 0
                consumer_depth, consumer_core = peel_strawberry_containers(consumer_field.type)
                if consumer_core is not strawberry.ID or consumer_depth != expected_depth:
                    expected = "list[strawberry.ID]" if expected_depth else "strawberry.ID"
                    kind = "M2M" if expected_depth else "forward FK/OneToOne"
                    raise ConfigurationError(
                        f"DjangoMutation {cls.__name__}.Meta.{override_attr} overrides "
                        f"relation field {python_attr!r} with an id type/shape that diverges "
                        "from the generated input. "
                        f"{introspection.name(field.related_model)} has a primary Relay-Node "
                        f"type, so the {kind} relation input is {expected} - the raw id string, "
                        "decoded, type- and visibility-checked by the package (spec-036 "
                        "Decision 6). Another core type either cannot carry the id string "
                        "(every id is an invalid relation) or, as relay.GlobalID, is parsed by "
                        "Strawberry before the decode (a malformed id is a top-level error, not "
                        "the relation FieldError); a divergent container shape rejects every id "
                        "as an invalid relation. "
                        f"Declare {python_attr!r} as {expected}.",
                    )

            overrides = frozenset(consumer_fields)

            def build_merged_input() -> type[object]:
                # Disjoint attributes let Strawberry inherit the consumer metadata verbatim.
                remainder = build_mutation_input(model, shape, overrides=overrides)
                return strawberry.input(
                    type(shape.type_name, (consumer_input, remainder), {}),
                    name=shape.type_name,
                )

            input_cls = get_or_store_shape_build(
                _shape_build_cache,
                (*shape.cache_key, consumer_input),
                build_merged_input,
            )
            materialize_mutation_input_class(shape.type_name, input_cls, owner)
        cls._input_field_specs, cls._model_fields_by_attr = mutation_input_field_specs(
            model,
            input_cls,
            shape.selected,
        )
        return input_cls

    @classmethod
    def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
        """Return the generated input class name for a create / update mutation (the name seam).

        The field factory's lazy ``data:`` reference reads it before finalization, so it is derived
        from the declaration alone, as ``build_input`` derives it again at bind. A delete has no
        ``data:`` argument.
        """
        return mutation_input_shape(
            meta.backing_model,
            NON_DELETE_OPERATION_INPUT_KIND[meta.operation],
            fields=meta.fields,
            exclude=meta.exclude,
        ).type_name

    #: The resolver module and the entry name the ``resolve_sync`` seam dispatches to. The
    #: **model default** names ``mutations/resolvers.py::resolve_mutation_sync``; the
    #: ``ModelForm`` + serializer flavors set their own pipeline's module and entry.
    _resolver_module: ClassVar[str] = "django_strawberry_framework.mutations.resolvers"
    _resolver_entry: ClassVar[str] = "resolve_mutation_sync"

    # The overridable resolver-dispatch seams (``mutations/fields.py::_resolve`` calls them).
    # ``resolve_async`` is ONE ``sync_to_async`` call, so the pipeline's transaction and every
    # ORM call share one worker thread. Bare ``Info`` takes Strawberry's ``Any`` TypeVar
    # defaults, so an override may type ``info`` with its own context and root.
    @classmethod
    def resolve_sync(
        cls,
        info: Info,
        *,
        data: object,
        id: object,  # noqa: A002 - the GraphQL argument name
    ) -> object:
        """Dispatch the mutation synchronously."""
        return dispatch_resolver_entry(
            cls._resolver_module,
            cls._resolver_entry,
            cls,
            info,
            data=data,
            id=id,
        )

    @classmethod
    def resolve_async(
        cls,
        info: Info,
        *,
        data: object,
        id: object,  # noqa: A002 - the GraphQL argument name
    ) -> object:
        """Run the ``resolve_sync`` seam in one ``sync_to_async`` call."""
        return sync_to_async(cls.resolve_sync)(info, data=data, id=id)

    def check_permission(
        self,
        info: Info,
        operation: str,
        # basedpyright: consumer hook: a narrower base fails an override typing its own data
        data: Any,  # pyright: ignore[reportExplicitAny, reportAny]  # noqa: ANN401 - consumer hook; an override narrows it
        # basedpyright: consumer hook: an override typing ``Item | None`` fails a narrower base
        instance: Any = None,  # pyright: ignore[reportExplicitAny, reportAny]  # noqa: ANN401 - consumer hook; an override narrows it
    ) -> bool:
        """Return whether the request is authorized for ``operation`` (spec-036 Decision 15).

        The imperative override point: a subclass redefines this to replace or extend the
        class-based check. The default asks each ``Meta.permission_classes`` entry and denies as
        soon as one does. The pipeline calls it once, before the decode, with the located
        ``instance`` on an update or delete and ``None`` on a create, and raises a top-level
        ``GraphQLError`` on ``False``.

        An override must be a sync method returning a ``bool``; any other return, a coroutine
        included, raises instead of counting as "allow"
        (``mutations/permissions.py::_require_sync_bool_auth_result``).
        """
        # basedpyright: the consumer-hook Any parameters above, handed on to the shared walk
        return run_permission_classes(self, info, operation, data, instance)  # pyright: ignore[reportAny]


def _resolve_primary_type(
    mutation_cls: _BoundDeclaration[type[DjangoType]],
    model: type[models.Model],
) -> type[DjangoType]:
    """Resolve ``model``'s primary ``DjangoType`` for a mutation, or raise (spec-036 Decision 11).

    Distinguishes the two finalize-time error cases (spec-036 Error shapes):

    - **no registered type at all** (``types_for(model)`` empty) -> "no type to
      return" because the payload object type cannot be resolved.
    - **multiple types, no declared primary** (``get`` returns ``None`` but
      ``types_for`` is non-empty) -> the ``Meta.primary`` ambiguity error.

    ``registry.get`` returning ``None`` does not distinguish them, so ``types_for``
    is consulted to phrase the right message. (A model with multiple types and no
    primary already fails the Phase-1 ``_audit_primary_ambiguity`` upstream, but
    the bind raises its own clear message for the zero-type case and stays robust
    if the model reaches the bind unaudited.)
    """
    primary = registry.get(model)
    if primary is not None:
        return primary
    if registry.types_for(model):
        raise ConfigurationError(
            f"DjangoMutation {mutation_cls.__name__} targets {model.__name__}, which has "
            "multiple registered DjangoTypes and no declared primary; set Meta.primary on "
            "one of them so the mutation return type is unambiguous.",
        )
    raise ConfigurationError(
        f"DjangoMutation {mutation_cls.__name__} targets {model.__name__}, which has no "
        "registered DjangoType; the mutation has no type to return. Declare a "
        f"DjangoType for {model.__name__}.",
    )


def bind_mutations() -> None:
    """Bind every registered ``DjangoMutation`` (the finalizer phase-2.5 entry point).

    The ``ModelForm`` and serializer mutations are in this registry too.
    ``write_mixins.py::bind_write_declarations`` states the steps and their order.
    """
    bind_write_declarations(
        iterate=iter_mutations,
        resolve_object_type=lambda mutation_cls, meta: _resolve_primary_type(
            mutation_cls,
            meta.backing_model,
        ),
    )

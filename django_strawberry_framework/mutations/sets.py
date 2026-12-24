"""``DjangoMutation`` declarations, model-backed validation, and phase-2.5 binding.

Concrete subclasses declare a nested ``Meta`` (spec-036 Decisions 3 and 5).
``write_mixins.py::DjangoMutationMetaclass`` calls the concrete class's validation
hook and registers it. This module supplies the model-based validation matrix
and the model-backed declaration registry. ``register_mutation`` rejects
declarations after ``registry.mark_finalized()`` (spec-036 Edge cases).

At phase 2.5, ``bind_mutations`` resolves each declaration's primary
``DjangoType`` (spec-036 Decision 11). Each flavor publishes its create or
update data input in its own namespace. Model-column inputs use
``mutations.inputs``, ModelForm inputs use ``forms.inputs``, and serializer
inputs use ``rest_framework.inputs``. Delete takes only an ID. The shared
bind drain publishes every mutation payload in ``mutations.inputs``
before schema construction (spec-036 Decision 12).

Deliberate divergence from ``_bind_sidecar_sets`` (spec-036 Decision 5): a
``DjangoMutation`` is NOT a ``DjangoType`` sidecar (it has its own ``Meta.model``,
not a ``DjangoType``-definition attr like ``orderset_class``), so the bind iterates
the **mutation-declaration registry**, not ``registry.iter_definitions()``. It is a
sibling of ``filterset_binder`` / ``orderset_binder`` at the *placement* level
(same phase-2.5 window), not a ``_bind_sidecar_sets`` consumer.

The mutation ``Meta`` is its OWN validation namespace, disjoint from the
``DjangoType`` ``Meta`` (spec-036 Decision 12): this module defines its own
allowed-key set and does NOT import / extend ``types/base.py``'s
``ALLOWED_META_KEYS`` / ``DEFERRED_META_KEYS``.

**No resolver, no ``DjangoMutationField``, no permission *enforcement* lands
here.** Those live in ``resolvers.py`` + ``fields.py``. A ``DjangoMutation``
declared here is inert until a field exposes it: registered + bound at finalize,
never resolved.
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
    DjangoMutationMetaclass,
    _ValidatedMutationMeta,
    backing_model_of,
    bind_write_declarations,
    dispatch_resolver_entry,
    make_declaration_registry,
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
    from django_strawberry_framework.write_mixins import DeclarationRegistry, _BoundDeclaration

    from .inputs import ModelFieldIndex


# The mutation ``Meta``'s own allowed-key set (spec-036 Decision 12). Disjoint
# from ``types/base.py::ALLOWED_META_KEYS``: a mutation
# ``Meta`` is the mutation class's own namespace, composed from the shared
# ``MODEL_BACKED_WRITE_META_KEYS`` plus model-flavor specific keys.
_ALLOWED_MUTATION_META_KEYS: frozenset[str] = MODEL_BACKED_WRITE_META_KEYS | frozenset(
    {"model", "input_class", "partial_input_class"},
)


# The model, input kind, and effective field set derive the generated name
# (spec-036 Decision 6). The cache also keys on the override class, or
# ``None`` for a generated input. Equivalent field selections share a
# class when the override matches. The materialization ledger rejects
# distinct classes claiming the same name, including a generated and a
# merged representation of the same shape.
#
# ``bind_mutations`` clears the build cache before draining declarations.
# ``registry.clear()`` resets it as well. The emitted-name ledger is cleared
# separately.
_shape_build_cache: dict[
    tuple[type[models.Model], str, frozenset[str], type[object] | None],
    type[object],
] = {}
clear_mutation_shape_build_cache: Callable[[], None] = _shape_build_cache.clear
register_subsystem_clear(clear_mutation_shape_build_cache, owner="mutations.shape_cache")


# The model-flavor declaration registry: every concrete ``DjangoMutation`` records
# itself here at class creation; ``bind_mutations`` drains it at phase 2.5 and
# ``registry.clear()`` resets it via ``clear_mutation_registry``. The plain-form
# flavor instantiates the same factory over its own list (spec-038 Decision 13).
_mutation_declaration_registry: DeclarationRegistry[type[DjangoMutation]] = (
    make_declaration_registry("DjangoMutation")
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

    ``operation_kind`` is the generator kind of the operation the override
    customizes (``mutations/operations.py::NON_DELETE_OPERATION_INPUT_KIND``).

    Two checks (spec-036 Decision 5 error-shapes + Decision 6,
    spec-036-mutations-0_0_11.md #"Custom inputs follow the generated field-naming scheme"):

    1. It is a ``@strawberry.input``-decorated type - a class carrying
       ``__strawberry_definition__`` with ``is_input`` True. A plain class or a
       non-class value raises ``ConfigurationError``.
    2. Its field names do not diverge from the generated naming scheme. The scheme
       comes from ``model_column_input_attr`` for each selected editable field.
       Forward foreign keys and one-to-one relations use ``<field>_id``.
       Scalars and many-to-many relations use the model field name. This check
       only needs names. Bind determines relation annotations from the
       published targets. A field outside the expected set raises
       ``ConfigurationError`` naming the divergence and expected names.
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

    A concrete mutation declares a nested ``class Meta`` with ``model`` +
    ``operation`` (and optional ``input_class`` / ``partial_input_class`` /
    ``fields`` / ``exclude`` / ``permission_classes``); the metaclass validates it
    at class creation and registers it for the phase-2.5 bind. Uniform with
    ``DjangoType`` / ``FilterSet`` / ``OrderSet`` - a base class with a nested
    ``Meta``, never a decorator.

    A declared mutation is inert until a field exposes it: it is registered +
    bound at finalize (its generated ``Input`` / ``PartialInput`` /
    ``<Name>Payload`` classes are materialized), but never resolved. The
    resolver pipeline, the ``DjangoMutationField`` factory, and permission
    *enforcement* live in ``resolvers.py`` + ``fields.py``.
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
    else:
        _primary_type = None
    _input_class: ClassVar[type[object] | None] = None
    if TYPE_CHECKING:
        _payload_type_name: ClassVar[str]
    else:
        _payload_type_name = None
    # Bind-stashed reverse map the model decode rides
    # (``utils/write_values.py::decode_provided_fields``). Empty until bind (and
    # stays empty for ``delete``, which has no input). Form / serializer
    # subclasses overwrite ``_input_field_specs`` with their own flavor map.
    _input_field_specs: ClassVar[Sequence[InputFieldSpec]] = ()
    _model_fields_by_attr: ClassVar[ModelFieldIndex | None] = None

    @classmethod
    def _resolve_model(cls, meta: type[object]) -> object:
        """Resolve the mutation's Django model from ``Meta`` (the model-resolution seam).

        The model default reads ``Meta.model`` and returns ``None`` if absent.
        The ModelForm and serializer flavors override both this hook and
        ``_validate_meta``. Their validators resolve the model from
        ``Meta.form_class._meta.model`` or ``Meta.serializer_class.Meta.model``
        respectively (spec-036 Decision 5). Each validator checks its resolved
        value before registering the declaration.
        """
        return introspection.mro_attr(meta, "model")

    @classmethod
    def _validate_meta(cls, meta: object) -> _ValidatedMutationMeta:
        """Validate a concrete mutation's nested ``Meta`` at class creation (spec-036 Decision 5).

        The overridable validation seam the metaclass invokes
        (``DjangoMutationMetaclass.__new__``). The ModelForm and serializer
        flavors have their own matrices. The model default raises
        ``ConfigurationError`` at class creation for the following declarations:

        - **unknown ``Meta`` key** - the typo guard over
          ``_ALLOWED_MUTATION_META_KEYS`` (own keys only, no MRO walk), mirroring
          ``types/base.py::_validate_meta``.
        - **no resolvable model** - ``cls._resolve_model(meta)`` returns ``None``
          (for the model flavor a missing ``Meta.model``; the seam lets the form
          and serializer flavors supply it differently).
        - **resolved model is not a Django model class** - a string name, a model
          instance, or any non-``models.Model`` type (mirrors
          ``types/base.py::_validate_meta``; without this the bind crashes with a
          raw ``AttributeError`` / ``TypeError``).
        - **bad ``operation``** - missing or not in
          ``{"create", "update", "delete"}``, via ``require_operation``.
        - **``fields`` + ``exclude`` both supplied** - mutual exclusion.
        - **unknown field names or a selection leaving no fields** on create or
          update, checked by ``editable_input_fields``.
        - **inapplicable consumer input override** - ``input_class`` on anything
          other than create, or ``partial_input_class`` on anything other than
          update; delete accepts neither because it has no input.
        - **bad ``input_class`` / ``partial_input_class``** - not a
          ``@strawberry.input`` type, or field names diverging from the generated
          scheme.

        ``permission_classes`` + ``select_for_update`` are validated by
        ``model_backed_permission_and_lock`` (the ``DjangoModelPermission``
        default when unset, plus the ``FOR UPDATE`` lock). A bad permission
        entry is rejected here at class creation rather than as a request-time
        ``TypeError`` / ``AttributeError`` inside ``check_permission``
        (spec-036 Decision 15 - the write-auth seam; the enforcement runs in
        the resolver).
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
        # Mirror ``types/base.py::_validate_meta``: a non-model value (a string name,
        # a model *instance*, an unrelated class) must fail at class creation as
        # ``ConfigurationError``. Without this gate the bad value is snapshotted and
        # the phase-2.5 bind crashes with a raw ``AttributeError`` / ``TypeError``
        # (a missing ``_meta`` / unhashable instance) instead of a typed config error.
        # Shared with ModelForm / serializer ``_validate_meta`` via
        # ``require_model_class`` so those overrides cannot skip the gate.
        model = require_model_class(name, model, base_label="DjangoMutation")

        operation = require_operation("DjangoMutation", name, meta, allowed=_VALID_OPERATIONS)

        # The model-flavor field-sequence pair routes through the shared
        # ``normalize_meta_field_selection`` (spec-039 - no per-flavor
        # re-binding wrapper); the ``DjangoMutation`` flavor label keeps the
        # messages byte-identical.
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
            # A ``delete`` is ``id:``-only and materializes NO input (spec-036
            # Decision 14), so ``fields`` / ``exclude`` have no effect. Because
            # delete skips input generation, an unknown / malformed name in them is
            # never validated by ``editable_input_fields`` either, so a typo'd field
            # silently finalizes. Reject the inapplicable keys outright: declaring
            # them on a delete is a configuration mistake regardless of whether the
            # names are valid.
            raise ConfigurationError(
                f"DjangoMutation {name}.Meta.operation is 'delete', which is id-only and "
                "takes no input; remove the inapplicable Meta.fields / Meta.exclude.",
            )

        # Validate the narrowed create or update fields at class creation through
        # the same selector used at bind. An invalid name or empty selection raises
        # before the class registers. Delete takes no input.
        if operation != "delete":
            _ = editable_input_fields(
                model,
                fields=fields,
                exclude=exclude,
                operation_kind=NON_DELETE_OPERATION_INPUT_KIND[operation],
            )

        # Reject consumer input overrides that the declared operation cannot use.
        # Delete has no input; create and update each read only their matching
        # override. Without this guard, a valid customization is accepted and then
        # silently discarded at bind time. The same mapping selects the override in
        # ``DjangoMutation.build_input``, so validation cannot drift from materialization.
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

    # Namespace of the lazy ``data:`` reference. Model-column inputs use
    # ``mutations.inputs``, ModelForm inputs use ``forms.inputs``, and serializer
    # inputs use ``rest_framework.inputs``.
    input_module_path: ClassVar[str] = INPUTS_MODULE_PATH

    @classmethod
    def build_input(
        cls,
        meta: _ValidatedMutationMeta,
        primary_type: type[DjangoType],
    ) -> type[object] | None:
        """Build + materialize the operation's generated input class (the bind hook seam).

        The overridable input-materialization seam ``bind_write_declarations`` calls at
        phase 2.5. The **model default** builds the model-column ``<Model>Input``
        (create) / ``<Model>PartialInput`` (update) from the editable columns, or returns
        ``None`` for a ``delete`` (id-only, spec-036 Decision 14), then stashes
        ``_input_field_specs`` and ``_model_fields_by_attr`` for decoding.
        ModelForm and serializer declarations override this hook to publish
        inputs from their own flavor (spec-038 Decision 13 and spec-039 Decision 6).

        A consumer ``input_class`` / ``partial_input_class`` is **merged** with the
        generated input, not a wholesale replacement (the spec-010 relation-override
        contract): it declares the field(s) it customizes under the generated naming
        scheme (validated at class creation) and the generator fills the rest. A consumer
        field declared as ``strawberry.Maybe`` raises ``ConfigurationError`` here, since the
        input decode reads plain values.
        """
        del primary_type  # the model input resolves each RELATED model's primary itself.
        operation_kind = NON_DELETE_OPERATION_INPUT_KIND.get(meta.operation)
        if operation_kind is None:
            return None  # delete: id-only, no input.
        model = backing_model_of(meta)
        # The descriptor supplies the generated name and the shape portion
        # of the cache key. Pass it to the remainder builder to reuse the
        # selected fields.
        shape = mutation_input_shape(
            model,
            operation_kind,
            fields=meta.fields,
            exclude=meta.exclude,
        )
        # The operation table names the override slot this operation honors.
        override_attr = _OPERATION_INPUT_OVERRIDE_ATTR[meta.operation]
        declared = read_attr(meta, override_attr)
        if declared is None:
            # Identical shapes share one cached class object, so materializing it again
            # dedupes idempotently instead of colliding on the name (spec-036 Decision 6).
            input_cls = get_or_store_shape_build(
                _shape_build_cache,
                (*shape.cache_key, None),
                lambda: build_mutation_input(model, shape),
            )
            materialize_mutation_input_class(
                input_cls.__name__,
                input_cls,
                f"the input of DjangoMutation {cls.__name__!r}",
            )
        else:
            consumer_input = require(declared, _is_input_type)
            consumer_fields = {
                field.python_name: field
                for field in consumer_input.__strawberry_definition__.fields
            }
            # Strawberry hands a provided ``Maybe`` field over as ``Some(value)`` and an
            # omitted one without a default as ``None``; the decode reads plain values
            # (``UNSET`` omitted, ``None`` an explicit null).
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
            # ``strawberry.ID`` core and container shape (spec-036 Decision 6) before the
            # remainder is built. It runs here, not at class creation, because the Relay
            # check reads ``registry.get``, populated only at finalization; which relations
            # are locked is the decode's own ``relation_takes_global_id`` rule, and the list
            # depth reads the generated annotation, so neither drifts from the generator.
            # A ``relay.GlobalID`` core also renders the input ``GlobalID`` under
            # ``relay_use_legacy_global_id`` while the root ``id:`` stays ``ID``; an FK
            # overridden as a list fails because the FK decoder wraps the value in a
            # one-element list and the inner list is not an id string.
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
            materialize_mutation_input_class(shape.type_name, input_cls)
        # The decode's bind-time hand-off: total-coverage specs (merged dataclass, consumer
        # overrides included) + the Django-field index (``relation_field.null`` and
        # ``_model_decode_step``'s FK-to-field-name reversal).
        cls._input_field_specs, cls._model_fields_by_attr = mutation_input_field_specs(
            model,
            input_cls,
            shape.selected,
        )
        return input_cls

    @classmethod
    def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
        """Return the generated input class name for a create / update mutation (the name seam).

        The field factory uses this name for its lazy ``data:`` reference.
        The model naming and bind hooks independently derive their descriptors
        with ``mutation_input_shape``. ModelForm and serializer declarations
        override the naming hook. Delete has no ``data:`` argument.
        """
        return mutation_input_shape(
            backing_model_of(meta),
            NON_DELETE_OPERATION_INPUT_KIND[meta.operation],
            fields=meta.fields,
            exclude=meta.exclude,
        ).type_name

    #: The resolver module and the entry name the ``resolve_sync`` seam dispatches to. The
    #: **model default** names ``mutations/resolvers.py::resolve_mutation_sync``; the
    #: ``ModelForm`` + serializer flavors set their own pipeline's module and entry.
    _resolver_module: ClassVar[str] = "django_strawberry_framework.mutations.resolvers"
    _resolver_entry: ClassVar[str] = "resolve_mutation_sync"

    # The overridable sync / async resolver-dispatch seams
    # (``mutations/fields.py::_resolve`` calls them). ``resolve_sync`` imports its entry by
    # name at resolve time (``write_mixins.py::dispatch_resolver_entry``), so the
    # module-load order stays independent of the resolver modules; ``resolve_async`` runs
    # ``resolve_sync`` in one ``sync_to_async(thread_sensitive=True)`` call, so the
    # pipeline's ``transaction.atomic()`` and every ORM call share one worker thread. Bare
    # ``Info`` takes Strawberry's ``Any`` TypeVar defaults, so an override may type
    # ``info`` with its own context and root.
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

        The imperative override point: a subclass redefines this to replace /
        extend the class-based check. The default delegates to every
        ``Meta.permission_classes`` entry, returning ``False`` as soon as one
        denies and ``True`` only when all allow. The resolver maps a ``False``
        return to a raised ``GraphQLError`` (the top-level authorization failure,
        distinct from the field-keyed validation envelope).

        **Defined here; invoked only by the resolver**, at
        the pipeline placement spec-036 Decision 8 / Decision 15 pins
        (before the write for ``create``; after the visibility lookup for
        ``update`` / ``delete``). This module ships only the default method body
        + the ``permission_classes`` default assignment; the raise-on-denial lives
        in ``resolvers.py``.

        An ``async def has_permission`` entry returns a coroutine, which is truthy:
        a naive ``if not has_permission(...)`` would never deny it, so an async
        deny-check would be silently treated as ALLOW - an authorization bypass. The pipeline
        is synchronous (spec-036 Decision 15), so the coroutine can never be awaited here;
        it is closed and raised as a ``SyncMisuseError``, the same discipline
        ``apply_type_visibility_sync`` applies to an async ``get_queryset``. (An async
        ``check_permission`` override is caught by the resolver's ``authorize_or_raise`` one
        level up.)

        The walk body is single-sited in
        ``mutations/permissions.py::run_permission_classes``,
        shared with the plain ``DjangoFormMutation`` (which is not a
        ``DjangoMutation`` subclass), so the authorization seam cannot fork.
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

    Resolve the declaration model's primary type for the payload object slot.
    The shared drain calls the flavor's input hook for create or update. Model
    data inputs publish in ``mutations.inputs``, ModelForm inputs in
    ``forms.inputs``, and serializer inputs in ``rest_framework.inputs``.
    Delete has no data input. The shared drain publishes each payload in
    ``mutations.inputs`` before the schema is constructed.
    """
    bind_write_declarations(
        cache=_shape_build_cache,
        iterate=iter_mutations,
        resolve_object_type=lambda mutation_cls, meta: _resolve_primary_type(
            mutation_cls,
            backing_model_of(meta),
        ),
    )

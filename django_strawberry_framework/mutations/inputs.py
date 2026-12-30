"""Generated mutation-input namespace and the payload wrapper.

The phase-2.5 bind publishes the generated model inputs, every write flavor's payload and
``current_user``'s return alias as globals of this module, where ``strawberry.lazy(...)``
references find them. ``utils/inputs.py::make_input_namespace`` states their lifecycle.
spec-036 Decision 6 owns the column mapping, with spec-037 Decision 6 for file columns, and
spec-036 Decision 7 the payload.
"""

from __future__ import annotations

from types import GenericAlias
from typing import TYPE_CHECKING, NamedTuple, cast

import strawberry
from django.db import models
from strawberry.types import get_object_definition
from strawberry.types.base import has_object_definition

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import convert_scalar, scalar_for_field
from django_strawberry_framework.types.relay import implements_relay_node
from django_strawberry_framework.utils._narrowing import is_concrete_field, require
from django_strawberry_framework.utils.errors import FieldError
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
    InputFieldSpec,
    build_strawberry_input_class,
    make_input_namespace,
    name_set_input_type_name,
    normalize_field_selection,
    optional_input_field,
    predicted_input_field_name,
    raise_first_input_field_collision,
    resolve_effective_fields,
    write_input_sources,
)
from django_strawberry_framework.utils.relations import (
    carrier_backed_link,
    is_many_side_relation_kind,
    is_model_class,
    is_row_key_column,
    non_pk_relation_key_attname,
    relation_bool,
    relation_kind,
    stored_value_link,
)
from django_strawberry_framework.utils.write_values import relation_takes_global_id

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable
    from typing import Protocol, TypeAlias

    from strawberry.types.base import WithStrawberryObjectDefinition

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

    # The bind-time ``input attr -> Django field`` index the model decode reads.
    ModelFieldIndex: TypeAlias = dict[str, ModelField]

    class _GeneratedPayload(WithStrawberryObjectDefinition, Protocol):
        """An instance of a bind-materialized ``<Name>Payload`` class.

        A Strawberry dataclass built from keyword field values: ``ok`` / ``errors`` for
        the model-less shape, the object slot / ``errors`` for the model-backed one.
        """

        def __init__(self, **fields: object) -> None: ...


# Module path the ``strawberry.lazy(...)`` marker references; pinned as a
# single constant so any forward-ref and ``materialize_mutation_input_class``
# stay in sync. Mirrors
# ``django_strawberry_framework/orders/inputs.py::INPUTS_MODULE_PATH``.
INPUTS_MODULE_PATH: str = "django_strawberry_framework.mutations.inputs"

# Model-local decode kind: a provided input attr captured out of model
# construction (the spec-040 Decision 6 exclusion seam; the register flavor's ``password``).
# ``utils/inputs.py`` does not own this kind - nested writes are serializer-only;
# exclusion is model-only. Bind writes it onto the stashed ``InputFieldSpec``.
EXCLUDED: str = "excluded"

# Operation kinds the input GENERATOR understands. ``CREATE`` honors the
# per-field required rule; ``PARTIAL`` forces every field optional (the
# ``update`` shape). The mutation ``operation`` ``Meta`` value ("create" /
# "update" / "delete") is ``operations.py``'s namespace; the generator only distinguishes
# "build a create input" from "build a partial input".
CREATE: str = "create"
PARTIAL: str = "partial"


def _operation_kind_display_word(operation_kind: str) -> str:
    """Return the human-facing word for an input generator kind."""
    return "create" if operation_kind == CREATE else "update"


# The shared namespace ledger records the input and payload classes the binder publishes.
_materialized_names, _materialize_input, _clear_input_namespace = make_input_namespace(
    INPUTS_MODULE_PATH,
    "DjangoMutation",
    owner="mutations.input_namespace",
)
materialize_mutation_input_class = _materialize_input
clear_mutation_input_namespace = _clear_input_namespace


def editable_input_fields(
    model: type[models.Model],
    *,
    fields: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    operation_kind: str,
) -> list[ConcreteField]:
    """Return the model's editable, settable input columns (spec-036 Decision 6).

    The basis is each concrete ``editable`` column and forward many-to-many field, without a key
    Django assigns itself, a multi-table parent link, or a forward ``ForeignObject`` that is not a
    ``ForeignKey``, whose carrier columns are inputs on their own terms instead. ``CREATE`` keeps a
    client-assigned primary key, the one way a create names its row; any other kind drops every
    primary-key column. ``fields`` / ``exclude`` then narrow the basis, and the result keeps the
    model's column order whatever order ``fields`` names it in. Deliberately not the rule of
    ``orders/inputs.py::_get_concrete_field_names_for_order``, which keeps read-only columns and a
    ``ForeignObject`` link and leaves many-to-many fields out.

    Raises ``ConfigurationError`` for both selectors at once, a bare string, a repeated name, a
    name outside the basis, a primary key named in an update's ``fields``, a ``ForeignObject``
    named in either selector, and an empty result (spec-055 Decision 10). The auth adapter calls
    this without ``DjangoMutation._validate_meta``, so each of these is checked here too.
    """
    selected, _full_names = _editable_fields_and_full_names(
        model,
        fields=fields,
        exclude=exclude,
        operation_kind=operation_kind,
    )
    return selected


def _editable_fields_and_full_names(
    model: type[models.Model],
    *,
    fields: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    operation_kind: str,
) -> tuple[list[ConcreteField], tuple[str, ...]]:
    """Select editable fields and keep the full input's names from the same model walk."""
    opts = model._meta
    carrier_links = {
        field.name: link
        for field in opts.fields
        if (link := carrier_backed_link(field)) is not None
    }
    writable = {*opts.concrete_fields, *opts.many_to_many}
    # Django assigns the ``_meta.auto_field`` (left out of the INSERT, the database value
    # taken) and every multi-table parent link (``Model._save_parents``), the child's key
    # or not; an id sent for a link would save that parent row over with the child's
    # columns. Every other key takes the client's value, as ``ModelForm`` and
    # ``ModelSerializer`` publish it on create. ``formfield()`` returning ``None`` says
    # nothing about who assigns the key.
    by_name = {
        field.name: field
        for field in opts.get_fields()
        if is_concrete_field(field)
        and field in writable
        and field.editable
        and field is not field.model._meta.auto_field
        and not relation_bool(field.remote_field, "parent_link")
    }
    # A create keeps a client-assigned key; any other input never carries one.
    row_identity: frozenset[str] = (
        frozenset()
        if operation_kind == CREATE
        else frozenset(name for name, column in by_name.items() if is_row_key_column(column))
    )
    fields, exclude = normalize_field_selection(fields, exclude, "DjangoMutation", ordered=False)
    if fields is None or exclude is None:
        for key, names in (("fields", fields), ("exclude", exclude)):
            for name in names or ():
                if name not in carrier_links:
                    continue
                # The ``fields`` remedy offers only the carriers that are inputs, by the field
                # NAME ``Meta.fields`` takes (``owner``, not its column ``owner_id``).
                carrier_link = carrier_links[name]
                inputs = [input_name for input_name in by_name if input_name not in row_identity]
                writable = [c.name for c in carrier_link.carriers if c.name in inputs]
                unwritable = [c.name for c in carrier_link.carriers if c.name not in inputs]
                if key == "exclude":
                    remedy = "It is never part of the generated input; drop it from `exclude`."
                elif not writable:
                    remedy = (
                        f"Its carrier field(s) ({', '.join(unwritable)}) are not mutation "
                        "inputs, so a generated input cannot set it; drop it from `fields`."
                    )
                else:
                    remedy = (
                        f"Name its carrier field(s) ({', '.join(writable)}) in `fields` instead."
                    )
                    if unwritable:
                        remedy += (
                            f" Its other carrier field(s) ({', '.join(unwritable)}) are not "
                            "mutation inputs."
                        )
                raise ConfigurationError(
                    f"DjangoMutation for {model.__name__} declares `{key}` naming "
                    f"{model.__name__}.{name}, a ForeignObject that targets "
                    f"{carrier_link.targets[0].model.__name__} "
                    f"({', '.join(carrier_link.target_attnames)}) through the carrier column(s) "
                    f"({', '.join(carrier_link.carrier_attnames)}). It has no column of its own "
                    f"and cannot be generated as a mutation input. {remedy}",
                )

    # An empty selection is refused here because Strawberry refuses an empty input only at
    # ``Schema(...)``, with a raw ``ValueError`` naming the generated type.
    effective = resolve_effective_fields(
        by_name,
        fields_ordered=False,
        fields=fields,
        exclude=exclude,
        subject=f"DjangoMutation for {model.__name__}",
        seq_flavor="DjangoMutation",
        unknown_noun="non-editable or unknown field(s)",
        empty_message=(
            f"DjangoMutation {_operation_kind_display_word(operation_kind)} input for "
            f"{model.__name__} has no fields; Meta.fields / Meta.exclude narrowed the "
            "editable column set to empty (or the model declares no editable columns). "
            "A mutation input must define at least one field."
        ),
        row_identity=row_identity,
    )
    return list(effective.values()), tuple(name for name in by_name if name not in row_identity)


def input_field_required(field: ConcreteField) -> bool:
    """Return whether a create-input field is required.

    True only for a column with no ``default``, no ``db_default``, ``null=False`` and
    ``blank=False`` (spec-036 Decision 6). DRF derives ``required`` the same way but never reads
    ``db_default``. Only the create input asks, and never for a many-to-many field.
    """
    if field.has_default() or field.has_db_default() or field.null:
        return False
    return not field.blank


def relation_id_scalar(
    related_model: type[models.Model],
    related_primary_type: type[DjangoType] | None,
) -> object:
    """Return the GraphQL id scalar for a write-input relation to ``related_model``.

    The one id-type rule the three write flavors share. ``strawberry.ID`` when
    ``utils/write_values.py::relation_takes_global_id`` holds for the related primary: the raw
    string, never ``relay.GlobalID``, for the reason the root ``id:`` argument is
    (``mutations/fields.py`` module docstring). Otherwise the scalar of the column storing the
    related model's primary key, a one-to-one key or parent-link chain followed to the column it
    references. A flavor that requires a registered primary (the serializer) raises before it
    calls this.
    """
    if relation_takes_global_id(related_primary_type):
        return strawberry.ID
    return scalar_for_field(stored_value_link(related_model._meta.pk)[0])


def relation_id_annotation(
    related_model: type[models.Model],
    related_primary_type: type[DjangoType] | None,
    *,
    many: bool,
) -> object:
    """Return ``list[id]`` or ``id`` for a write-input relation."""
    id_scalar = relation_id_scalar(related_model, related_primary_type)
    return GenericAlias(list, (id_scalar,)) if many else id_scalar


def related_model_of_queryset(queryset: object) -> type[models.Model] | None:
    """Return ``queryset.model`` when a relation queryset is typed, else ``None``.

    A form or serializer may leave the queryset ``None`` until its ``__init__``. Schema-time
    builders raise through ``annotate_queryset_relation``; runtime probes use this form.
    """
    return getattr(queryset, "model", None)


def annotate_queryset_relation(
    queryset: object,
    *,
    many: bool,
    python_attr: str,
    primary_of: Callable[[type[models.Model]], type[DjangoType] | None],
    missing: Callable[[], ConfigurationError],
) -> tuple[str, object, type[models.Model]]:
    """Return ``(python_attr, id-annotation, related_model)`` for a column-less relation.

    A form or serializer relation field with no backing model column is typed from
    ``queryset.model``; ``missing`` builds the error raised when there is none. Finding the
    queryset, that error's wording, whether a registered primary is required and the input's name
    stay with each flavor.
    """
    related_model = related_model_of_queryset(queryset)
    if related_model is None:
        raise missing()
    annotation = relation_id_annotation(related_model, primary_of(related_model), many=many)
    return python_attr, annotation, related_model


def model_column_input_attr(field: ModelField) -> str:
    """Return the generated input attr for a model column (the 036 naming scheme).

    ``<field.name>_id`` for a ``relation_single`` column, else the field name. The model and form
    generators, the class-creation check of a consumer input and the model flavor's bind-time
    reverse map all read the scheme here.
    """
    if model_column_write_kind(field) == RELATION_SINGLE:
        return f"{field.name}_id"
    return field.name


def relation_input_annotation(
    field: ModelField,
    *,
    related_primary_type: type[DjangoType] | None,
) -> tuple[str, object]:
    """Map a relation field to its ``(python_attr, annotation)`` pair.

    ``related_primary_type`` is the related model's primary ``DjangoType``, or ``None`` when none
    is registered, in which case the id is the raw key's scalar.
    """
    many = model_column_write_kind(field) == RELATION_MULTI
    # A relation field's ``related_model`` is its resolved target model class.
    annotation = relation_id_annotation(
        require(field.related_model, is_model_class),
        related_primary_type,
        many=many,
    )
    return model_column_input_attr(field), annotation


def model_column_write_kind(field: ModelField) -> str:
    """Return the write-input decode kind for a backing model field.

    Every flavor classifies a column here: ``relation_single`` / ``relation_multi``, ``file`` or
    ``scalar``. A relation is ``relation_multi`` when its side is collection-valued
    (``utils/relations.py::is_many_side_relation_kind``): a many-to-many from either side, a
    reverse ``ManyToOneRel`` or a ``GenericRelation``, whose writer assigns a list of related rows.
    Every other relation, a reverse ``OneToOneRel`` and a ``GenericForeignKey`` included, points at
    one row and is ``relation_single``.
    """
    if getattr(field, "is_relation", False):
        many = is_many_side_relation_kind(relation_kind(field))
        return RELATION_MULTI if many else RELATION_SINGLE
    if isinstance(field, (models.FileField, models.ImageField)):
        return FILE
    return SCALAR


def mutation_input_field_specs(
    model: type[models.Model],
    input_cls: type[object],
    selected: Iterable[ConcreteField],
    *,
    excluded_attrs: Collection[str] = (),
) -> tuple[list[InputFieldSpec], ModelFieldIndex]:
    """Build total-coverage reverse-map specs + the Django-field index for ``input_cls``.

    ``selected`` is ``MutationInputShape.selected``, the columns the input was generated from.
    Every field of the (possibly merged) input gets a spec, so the decode's lookup cannot miss; an
    attr no selected column generates raises ``ConfigurationError`` here, at bind.

    ``excluded_attrs`` are recorded with kind ``EXCLUDED``, which the decode captures apart from
    the model attrs (spec-040 Decision 6). ``utils/inputs.py::InputFieldSpec`` documents the
    record.
    """
    field_by_attr: ModelFieldIndex = {model_column_input_attr(field): field for field in selected}
    specs: list[InputFieldSpec] = []
    model_fields: ModelFieldIndex = {}
    for field in get_object_definition(input_cls, strict=True).fields:
        python_name = field.python_name
        graphql_name = field.graphql_name or predicted_input_field_name(python_name)
        django_field = field_by_attr.get(python_name)
        if django_field is None:
            raise ConfigurationError(
                f"DjangoMutation input field {python_name!r} does not map to a "
                f"concrete column of {model.__name__}.",
            )
        kind = EXCLUDED if python_name in excluded_attrs else model_column_write_kind(django_field)
        related_model = (
            django_field.related_model if kind in (RELATION_SINGLE, RELATION_MULTI) else None
        )
        model_fields[python_name] = django_field
        specs.append(
            InputFieldSpec(
                input_attr=python_name,
                graphql_name=graphql_name,
                target_name=python_name,
                kind=kind,
                related_model=related_model,
                key_attname=(
                    None if related_model is None else non_pk_relation_key_attname(django_field)
                ),
            ),
        )
    return specs, model_fields


def model_column_write_annotation(
    field: ModelField,
    type_name: str,
    *,
    primary_of: Callable[[type[models.Model]], type[DjangoType] | None],
) -> object:
    """Return the GraphQL annotation for a backing column, without naming.

    A scalar comes back unwidened (``force_nullable=False``): the caller decides requiredness. The
    serializer flavor uses this for relation and file columns only and types its scalars itself.
    """
    kind = model_column_write_kind(field)
    if kind in (RELATION_SINGLE, RELATION_MULTI):
        # A relation field's ``related_model`` is its resolved target model class.
        related_primary_type = primary_of(require(field.related_model, is_model_class))
        return relation_input_annotation(field, related_primary_type=related_primary_type)[1]
    if kind == FILE:
        return Upload
    # ``model_column_write_kind`` classifies every reverse ``ForeignObjectRel`` as a
    # relation, so a SCALAR column is a concrete ``Field``.
    return convert_scalar(require(field, is_concrete_field), type_name, force_nullable=False)


class MutationInputShape(NamedTuple):
    """A generated model input's ordered field selection, name, and cache identity.

    ``selected`` is in the model's editable basis order, whatever order ``fields``
    names it in. ``type_name`` follows the full or narrowed shape naming rule, and
    ``cache_key`` includes the model, operation kind, and an order-independent
    set of the selected names.
    """

    operation_kind: str
    selected: tuple[ConcreteField, ...]
    type_name: str
    cache_key: tuple[type[models.Model], str, frozenset[str]]


def mutation_input_shape(
    model: type[models.Model],
    operation_kind: str,
    *,
    fields: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
) -> MutationInputShape:
    """Derive the generated input name and identity from one editable field basis.

    Signature naming and binding derive their own descriptors with this
    helper. The input builder uses the descriptor supplied at bind.
    Narrowing consumes each supplied iterable once.
    """
    narrowed, full_field_names = _editable_fields_and_full_names(
        model,
        fields=fields,
        exclude=exclude,
        operation_kind=operation_kind,
    )
    selected = tuple(narrowed)
    effective_field_names = frozenset(field.name for field in selected)
    # Canonical ``<Model>Input`` / ``<Model>PartialInput`` for the full editable shape, a
    # deterministic set-derived name for a ``Meta.fields`` / ``Meta.exclude`` narrowing.
    type_name = name_set_input_type_name(
        model.__name__,
        is_partial=operation_kind != CREATE,
        effective_field_names=tuple(field.name for field in selected),
        full_field_names=full_field_names,
    )
    return MutationInputShape(
        operation_kind=operation_kind,
        selected=selected,
        type_name=type_name,
        cache_key=(model, operation_kind, effective_field_names),
    )


class _GeneratedInputFieldName(NamedTuple):
    """Minimal model-field naming record consumed by the shared collision walk."""

    input_attr: str
    model_field_name: str


def build_mutation_input(
    model: type[models.Model],
    shape: MutationInputShape,
    *,
    overrides: Collection[str] = (),
) -> type[WithStrawberryObjectDefinition]:
    """Build the ``<Model>Input`` / ``<Model>PartialInput`` ``@strawberry.input`` class.

    ``shape`` carries the selected fields, the type name and the kind: ``CREATE`` honors the
    per-field required rule, ``PARTIAL`` makes every field optional.

    ``overrides`` names the attrs a consumer ``input_class`` supplies. They are left out of the
    class, their names still count in the collision check, and a class with no field left means the
    consumer supplies every selected one.

    Returns an UNMATERIALIZED class: the bind publishes it, or the class it merges it into.
    """
    operation_kind = shape.operation_kind
    is_create = operation_kind == CREATE
    selected = shape.selected
    type_name = shape.type_name

    triples: list[tuple[str, object, dict[str, object]]] = []
    selected_names: list[_GeneratedInputFieldName] = []
    for field in selected:
        python_attr = model_column_input_attr(field)
        selected_names.append(_GeneratedInputFieldName(python_attr, field.name))
        if python_attr in overrides:
            continue

        annotation = model_column_write_annotation(field, type_name, primary_of=registry.get)

        # M2M is ALWAYS optional, even in the create input, so that omitting it can mean "leave
        # it unchanged" (spec-036 Decision 6). ``input_field_required`` would call one declared
        # without ``blank=True`` required.
        is_m2m = relation_bool(field, "many_to_many")
        required = is_create and not is_m2m and input_field_required(field)
        annotation, field_kwargs = optional_input_field(annotation, widen=not required)
        triples.append((python_attr, annotation, field_kwargs))

    # An attr collision is ambiguous even when a consumer override hides both
    # generated fields.
    sources = write_input_sources(
        f"DjangoMutation {_operation_kind_display_word(operation_kind)} input for {model.__name__}",
        "model",
        {name.input_attr: name.model_field_name for name in selected_names},
        # A ``Meta.input_class`` field over one column replaces its generated field and
        # takes an explicit ``name=``, which no migration needs.
        name_clause="Declare one on Meta.input_class with a different explicit name=,",
    )
    raise_first_input_field_collision(
        selected_names,
        sources=sources,
        name_of=lambda name: name.model_field_name,
    )
    return build_strawberry_input_class(type_name, triples, sources=sources)


def payload_object_slot(primary_type: type[DjangoType]) -> str:
    """Return the uniform payload object-slot name for a primary type."""
    return "node" if implements_relay_node(primary_type) else "result"


def payload_type_name(mutation_name: str) -> str:
    """Return the payload class name ``build_payload_type`` creates and every lazy return ref names."""
    return f"{mutation_name}Payload"


def build_payload_type(
    mutation_name: str,
    *,
    object_type: type[DjangoType] | None,
) -> type[_GeneratedPayload]:
    """Build the shared payload with an explicit published GraphQL name.

    A model-backed payload has the nullable ``payload_object_slot``, a model-less one an ``ok``
    flag that defaults to ``False``; both have ``errors``. Without the pinned name Strawberry
    recases a class name that contains an underscore.
    """
    if object_type is None:
        namespace: dict[str, object] = {
            "__annotations__": {"ok": bool, "errors": list[FieldError]},
            "ok": False,
            "errors": strawberry.field(default_factory=list),
        }
    else:
        slot = payload_object_slot(object_type)
        namespace = {
            "__annotations__": {slot: object_type | None, "errors": list[FieldError]},
            slot: None,
            "errors": strawberry.field(default_factory=list),
        }
    type_name = payload_type_name(mutation_name)
    payload_cls = strawberry.type(type(type_name, (), namespace), name=type_name)
    # ``strawberry.type``'s signature returns its argument's type unchanged; Strawberry's own
    # guard proves the definition the decorator attached.
    if not has_object_definition(payload_cls):
        raise TypeError(f"strawberry.type attached no object definition to {type_name!r}")
    return cast("type[_GeneratedPayload]", payload_cls)

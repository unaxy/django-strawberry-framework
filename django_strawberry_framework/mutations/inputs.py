"""Generated mutation-input namespace, the public ``FieldError`` envelope, and the payload wrapper.

This module selects and builds generated model inputs and the shared payload
types. The phase-2.5 binder publishes both in this module so references such
as ``strawberry.lazy("django_strawberry_framework.mutations.inputs")`` can resolve.
The namespace registers its ledger clear for the pre-bind reset and registry
clear. See ``utils/inputs.py::make_input_namespace`` for the parked module globals.

Scalar and choice columns reuse the read-side converters. Relations use the
target's ID scalar and collection shape. File and image columns use ``Upload``
(spec-036 Decision 6 and spec-037 Decision 6).
"""

from __future__ import annotations

from types import GenericAlias
from typing import TYPE_CHECKING, NamedTuple

import strawberry
from django.db import models
from strawberry.types import get_object_definition
from strawberry.types.base import has_object_definition

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import convert_scalar, scalar_for_field
from django_strawberry_framework.types.relay import implements_relay_node
from django_strawberry_framework.utils._narrowing import is_concrete_field, require

# ``FieldError`` and ``NON_FIELD_ERROR_KEY`` are defined in ``utils/errors.py``
# (below every write flavor, so the shared constructors import nothing upward).
from django_strawberry_framework.utils.errors import FieldError
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
    InputFieldSpec,
    build_strawberry_input_class,
    in_basis_order,
    make_input_namespace,
    name_set_input_type_name,
    normalize_field_name_sequence,
    optional_input_field,
    predicted_input_field_name,
    raise_first_input_field_collision,
    resolve_effective_fields,
    write_input_sources,
)
from django_strawberry_framework.utils.relations import (
    RelationLink,
    carrier_backed_link,
    is_forward_many_to_many,
    is_many_side_relation_kind,
    is_model_class,
    is_row_key_column,
    is_stored_column,
    non_pk_relation_key_attname,
    relation_bool,
    relation_kind,
    stored_value_link,
)
from django_strawberry_framework.utils.write_values import relation_takes_global_id

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable
    from typing import TypeAlias

    from strawberry.types.base import WithStrawberryObjectDefinition

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

    # The bind-time ``input attr -> Django field`` index the model decode reads.
    ModelFieldIndex: TypeAlias = dict[str, ModelField]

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
# "update" / "delete") is ``sets.py``'s namespace; the generator only distinguishes
# "build a create input" from "build a partial input".
CREATE: str = "create"
PARTIAL: str = "partial"


def _operation_kind_display_word(operation_kind: str) -> str:
    """Return the human-facing word for an input generator kind.

    ``CREATE`` reads ``"create"``; any other kind (today only ``PARTIAL``)
    reads ``"update"``. Single-sites the mapping both configuration-error
    subjects use (the generated input's subject in
    ``build_mutation_input`` and the empty-input message in
    ``editable_input_fields``), so a new generator kind updates one body
    instead of two message sites.
    """
    return "create" if operation_kind == CREATE else "update"


# The shared namespace ledger records the input and payload classes the binder publishes.
_materialized_names, _materialize_input, _clear_input_namespace = make_input_namespace(
    INPUTS_MODULE_PATH,
    "DjangoMutation",
)
materialize_mutation_input_class = _materialize_input
clear_mutation_input_namespace = _clear_input_namespace


# Register the mutation input-namespace clear as a canonical PRE-BIND clear:
# the ``finalize_django_types`` pre-bind reset AND
# ``TypeRegistry.clear()`` both iterate ``registry.iter_subsystem_clears()``.
# This owner registers the executable callback once; the stable owner key makes
# reload replace it without a central attribute lookup that can drift.
register_subsystem_clear(
    clear_mutation_input_namespace,
    owner="mutations.input_namespace",
    before_bind=True,
)


def editable_input_fields(
    model: type[models.Model],
    *,
    fields: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    operation_kind: str,
) -> list[ConcreteField]:
    """Return the model's editable, settable input columns (spec-036 Decision 6).

    The write-side counterpart to ``orders/inputs.py::_get_concrete_field_names_for_order``
    - deliberately the OPPOSITE selection: writes EXCLUDE read-only timestamps
    (``editable=False`` covers ``auto_now`` / ``auto_now_add``) and a forward
    ``ForeignObject`` link, and INCLUDE M2M, where the order side does the
    reverse. So this is a genuinely new selector, not a duplication; this one
    walks ``model._meta.get_fields()`` and the order side ``model._meta.fields``,
    and both recognize a forward ``ForeignObject`` through
    ``utils/relations.py::carrier_backed_link`` and a stored column of the
    model's table through ``utils/relations.py::is_stored_column``.

    Kept (in declaration order): concrete editable columns whose ``editable``
    flag is ``True`` and that are not the primary key, plus forward M2M fields,
    plus - on the ``CREATE`` ``operation_kind`` only - a client-assigned primary
    key (one Django does not assign: a ``OneToOneField(primary_key=True)``, a
    text / integer key Django does not assign itself, or each member column of a
    ``CompositePrimaryKey``), the one way a create names its
    row; it is required exactly when ``input_field_required`` says so (a key with a
    ``default`` or a ``db_default`` is optional). Dropped: a primary key Django assigns itself (the auto
    ``AutoField`` reports ``editable=True``, so the ``primary_key`` flag - not
    ``editable`` - is what drops it; FK targets come via ``<field>_id``), every
    primary-key column on the ``PARTIAL`` (update) input, a composite key's members
    included (``is_row_key_column``; the ``id`` argument names the
    row and an update never writes its key; naming it in ``fields`` raises the
    shared row-identity error of ``utils/inputs.py::resolve_effective_fields``, and
    naming it in ``exclude`` is accepted),
    every ``editable=False`` column (the ``auto_now`` / ``auto_now_add``
    timestamps and any consumer ``editable=False`` column), reverse
    relations (no stored column: a reverse FK, OneToOne or M2M accessor), and a forward
    ``ForeignObject`` that is not a ``ForeignKey`` (one carrier column or
    several): its value lives in its carrier fields, so the relation has no
    column of its own to write. Each carrier is an input exactly when this
    basis keeps it on its own terms, including the editable client-assigned key
    case on create. Naming the relation in ``fields`` or ``exclude``
    raises a ``ConfigurationError`` naming its carrier and target columns and,
    under ``fields``, the carrier fields that are inputs.

    Then narrowed by the mutation's own ``fields`` / ``exclude`` through the
    shared ``utils/inputs.py::resolve_effective_fields`` spine (at most one may
    be supplied; ``ConfigurationError`` names any unknown field so a typo fails
    loud rather than silently dropping a column). Only the BASIS - which columns
    are editable at all - is this flavor's own; the narrowing rules are the same
    ones the form and serializer flavors run, the empty-selection refusal included:
    an empty result (``fields=()``, an ``exclude`` naming every editable column, or
    a model with no editable columns) raises the flavor's "has no fields"
    ``ConfigurationError`` here, the one place the model flavor decides emptiness.
    The result is in the model's column order under every selector: ``fields``
    selects and the columns order (``utils/inputs.py::in_basis_order``).

    Model declarations and the auth adapter call this selector directly.
    The selector applies the same sequence validation as
    ``mutations/sets.py::DjangoMutation._validate_meta`` even when the caller
    bypasses that method. It rejects a bare string or a duplicate name.
    """
    selected: list[ConcreteField] = []
    carrier_links: dict[str, RelationLink] = {}
    for field in model._meta.get_fields():
        link = carrier_backed_link(field)
        if link is not None:
            carrier_links[field.name] = link
            continue
        if is_forward_many_to_many(field):
            # A forward ``ManyToManyField`` is writable when ``editable``; a reverse
            # M2M accessor stores no column and falls out below.
            if getattr(field, "editable", False):
                selected.append(field)
            continue
        # Stored columns of the model's table only; a reverse relation stores none.
        # Drop every ``editable=False`` column (the ``auto_now`` / ``auto_now_add``
        # timestamps among them) and a pk Django assigns itself (``is_row_key_column`` - the auto
        # ``AutoField`` is ``editable=True``); a client-assigned pk, each member of a
        # composite one included, stays in the basis for the row-identity rule below
        # to keep (create) or drop (update).
        if not is_stored_column(field) or not getattr(field, "editable", False):
            continue
        # Django assigns the ``_meta.auto_field`` (left out of the INSERT, the database value
        # taken) and a multi-table child's parent link (``Model._save_parents``); every other
        # key takes the client's value, as ``ModelForm`` and ``ModelSerializer`` publish it on
        # create. ``formfield()`` returning ``None`` says nothing about who assigns the key.
        remote = field.remote_field
        if not is_row_key_column(field) or (
            field is not field.model._meta.auto_field
            and (remote is None or not remote.parent_link)
        ):
            selected.append(field)

    by_name = {field.name: field for field in selected}
    # A create keeps a client-assigned key; any other input never carries one.
    row_identity: frozenset[str] = (
        frozenset()
        if operation_kind == CREATE
        else frozenset(name for name, column in by_name.items() if is_row_key_column(column))
    )
    fields = normalize_field_name_sequence(
        fields,
        label="fields",
        flavor="DjangoMutation",
        ordered=True,
    )
    exclude = normalize_field_name_sequence(
        exclude,
        label="exclude",
        flavor="DjangoMutation",
        ordered=False,
    )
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

    # The one empty-input rule of the model flavor: an empty selection would build
    # an empty ``@strawberry.input``, which Strawberry refuses only at ``Schema(...)``
    # with a raw ``ValueError`` naming the generated type (spec-036 - empty input
    # fails at the framework boundary). A consumer ``input_class`` cannot fill an
    # empty selection: its accepted names are this same selection
    # (``mutations/sets.py::_validate_input_class``), so the class-creation walk
    # in ``DjangoMutation._validate_meta`` and the generator both refuse here.
    effective = resolve_effective_fields(
        by_name,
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
    return list(in_basis_order(by_name, effective).values())


def input_field_required(field: ConcreteField) -> bool:
    """Return whether a create-input field is required.

    A field is required **only when it has no usable default**: no Django
    ``default`` (``field.has_default()`` is ``False``), no database default
    (``field.has_db_default()`` is ``False``: an omitted ``db_default`` column is
    filled by the database on insert), ``null=False``, and - where ``blank`` is a
    meaningful "may be omitted" signal - ``blank=False``. So ``description``
    (``blank=True, default=""``) and ``is_private`` (``default=False``) are OPTIONAL
    even in the create input, matching DRF's "required is derived from ``default`` /
    ``blank`` / ``null``" rule, while ``name`` / ``category_id`` stay required. The
    ``db_default`` arm is this package's own extension: DRF never reads ``db_default``. A
    client-assigned primary key follows the same rule, so a key with a ``default`` or
    a ``db_default`` is an optional create input.

    The ``update`` / partial input forces every field optional regardless, so
    this predicate is consulted only by the create-input generator.
    """
    if field.has_default() or field.has_db_default() or field.null:
        return False
    return not field.blank


def relation_id_scalar(
    related_model: type[models.Model],
    related_primary_type: type[DjangoType] | None,
) -> object:
    """Return the GraphQL id scalar for a write-input relation to ``related_model``.

    ``strawberry.ID`` when the related model's primary ``DjangoType`` is
    Relay-Node-shaped (``utils/write_values.py::relation_takes_global_id``); otherwise
    the scalar of the column storing the related model's primary key via
    ``scalar_for_field`` (a one-to-one primary key or a parent-link chain is followed to
    the column it references, ``utils/relations.py::stored_value_link``). This is the
    one id-type rule the three write flavors share: model-backed
    ``relation_input_annotation`` and column-less ``annotate_queryset_relation`` (form +
    serializer). Primary-required vs raw-pk fallback stays at those call sites (the
    serializer flavor requires a registered primary and raises before calling this,
    spec-039; form / model pass ``registry.get``, which may be ``None``).

    A Relay relation id is the raw ``ID`` string, never ``relay.GlobalID``, for the
    reason the root ``id:`` argument is (``mutations/fields.py`` module docstring): the
    package decodes it server-side (``utils/write_values.py::type_check_relation_id``),
    so a malformed id is the relation ``FieldError`` in the payload rather than an
    argument-conversion failure Strawberry raises before the resolver runs.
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
    """Return ``list[id]`` or ``id`` for a write-input relation.

    Cardinality wrap around ``relation_id_scalar``: a multi relation is a
    list of the same id scalar a single relation uses. Naming (``<name>_id``
    vs declared name vs id-like-suffix dedupe) stays at each flavor.
    """
    id_scalar = relation_id_scalar(related_model, related_primary_type)
    return GenericAlias(list, (id_scalar,)) if many else id_scalar


def related_model_of_queryset(queryset: object) -> type[models.Model] | None:
    """Return ``queryset.model`` when a relation queryset is typed, else ``None``.

    Column-less write-input relations (form ``ModelChoiceField``, serializer
    ``PrimaryKeyRelatedField``) type their GraphQL id from the queryset's model.
    A ``None`` queryset (assigned in ``__init__``) or a queryset with no
    ``model`` cannot be typed. Schema-time builders raise via
    ``annotate_queryset_relation``; runtime probes use this non-raising form.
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

    Form ``forms/inputs.py::_field_triple_and_spec`` and serializer
    ``serializer_only_relation_annotation`` both type a relation with no backing
    model column from ``queryset.model``. This helper owns that shared spine:
    resolve the related model (fail-loud via ``missing``), apply the flavor's
    primary lookup, and package ``relation_id_annotation`` with the related
    model the reverse map records.

    Queryset discovery (form ``field.queryset`` vs serializer
    ``child_relation``), missing-queryset wording, primary-required vs raw-pk
    fallback, and naming (``<name>_id`` vs id-like-suffix) stay at each flavor.
    """
    related_model = related_model_of_queryset(queryset)
    if related_model is None:
        raise missing()
    annotation = relation_id_annotation(related_model, primary_of(related_model), many=many)
    return python_attr, annotation, related_model


def model_column_input_attr(field: ModelField) -> str:
    """Return the generated input attr for a model column (the 036 naming scheme).

    A single-valued relation (forward FK / OneToOne) -> ``<field.name>_id``; a scalar,
    a file or a collection-valued relation -> the plain field name. Which relation is
    single-valued is ``model_column_write_kind``'s ``relation_single`` rule, read here
    rather than restated. The model and form generators and the bind-time reverse map
    (``mutation_input_field_specs``) spell the scheme once: the class-creation
    validator (``mutations/sets.py::_validate_input_class``) and the relation-override
    lock already compose the generator by name, and the reverse map is the other half
    of the same grammar. A scheme change moves this one body; both halves follow.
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

    Forward FK / OneToOne become a single ``<field>_id`` input; M2M becomes
    ``list[<id>]`` (spec-036 Decision 6). List-vs-single is
    ``model_column_write_kind``'s collection rule, the same answer the python attr
    reads. The id type rides
    ``relation_id_annotation`` (Relay ``ID`` vs raw pk scalar).

    The python attr is ``<field.name>_id`` for FK / OneToOne so the
    resolver maps it back to the column with no per-field declaration (and a
    custom ``input_class`` must follow the same scheme); the schema's
    ``NameConverter`` names the field from it (``categoryId`` by default). M2M
    keeps the plain field name (``genres``) - it is already a collection of ids.

    ``related_primary_type`` is the resolved primary ``DjangoType`` of the
    related model (the bind looks it up via ``registry.get`` after the
    registry is fully populated); ``None`` means no primary is registered, in
    which case the raw pk scalar is used.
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

    ``model_column_input_annotation`` (036 naming + GraphQL annotation) and the
    form / serializer reverse maps all classify a column the same way: relation
    -> ``relation_single`` / ``relation_multi``, ``FileField`` / ``ImageField``
    -> ``file``, else ``scalar``. Naming, source, type-override, and the
    serializer's required-primary policy stay at each flavor.

    A relation is ``relation_multi`` when its side is collection-valued, the
    kinds ``utils/relations.py::is_many_side_relation_kind`` renders as GraphQL
    lists: a many-to-many relation from either side, a reverse FK
    ``ManyToOneRel`` or a ``GenericRelation``, whose writer assigns a list of
    related rows. Every other relation (forward FK / OneToOne, a reverse
    ``OneToOneRel``, a ``GenericForeignKey``) points at one row and is
    ``relation_single``.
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

    ``selected`` is the shape's selected columns (``MutationInputShape.selected``), the
    set the input was generated from and the class-creation validator holds a consumer
    ``input_class`` to. Walks every field of the (possibly merged) input dataclass so
    ``decode_provided_fields``'s ``spec_by_attr[python_name]`` lookup cannot
    ``KeyError``. Each attr maps back to its column through ``model_column_input_attr``;
    an attr no selected column generates (a non-column attr, a ``GenericForeignKey``)
    is a ``ConfigurationError`` at bind, never a request-time ``KeyError``.

    ``excluded_attrs`` is the spec-040 Decision 6 exclusion seam: those python attrs are
    recorded with kind ``EXCLUDED`` so the decode capture handler runs instead of
    the column/relation handler. Kind classification is the shared
    ``model_column_write_kind``. ``target_name`` is
    the model attr the decode writes (``category_id`` for a forward FK /
    OneToOne, the field name for a scalar / M2M). ``graphql_name`` is the
    field's explicit ``name=`` or ``utils/inputs.py::predicted_input_field_name``'s
    bind-time prediction, which a request replaces with the executing schema's name
    (``utils/inputs.py::published_input_specs``).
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

    Relation rides ``relation_input_annotation`` (primary lookup via ``primary_of``);
    file -> ``Upload``; else ``convert_scalar(..., force_nullable=False)``.
    ``model_column_input_annotation`` adds the 036 ``<name>_id`` naming; the
    serializer overlay uses this for relation / file columns and then applies
    ``serializer_field_input_attr``. Serializer SCALAR type-override stays at
    ``_model_backed_scalar_annotation``.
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


def model_column_input_annotation(
    field: ConcreteField,
    type_name: str,
    *,
    primary_of: Callable[[type[models.Model]], type[DjangoType] | None],
) -> tuple[str, object]:
    """Return ``(python_attr, annotation)`` for a model column.

    The write kind selects the annotation. Relations use the related primary
    lookup ``primary_of`` and the target ID shape. File and image columns use
    ``Upload`` with the plain field name. Scalar and choice columns use
    ``convert_scalar(..., force_nullable=False)`` so the caller applies
    optionality (spec-036 Decision 6). The generated model input uses both
    helpers separately to skip conversion for consumer-authored attributes.
    """
    annotation = model_column_write_annotation(field, type_name, primary_of=primary_of)
    return model_column_input_attr(field), annotation


class MutationInputShape(NamedTuple):
    """A generated model input's ordered field selection, name, and cache identity.

    ``selected`` follows explicit ``fields`` order or the model's editable basis
    order. ``type_name`` follows the full or narrowed shape naming rule, and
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
    selected = tuple(
        editable_input_fields(
            model,
            fields=fields,
            exclude=exclude,
            operation_kind=operation_kind,
        ),
    )
    full_field_names = tuple(
        field.name for field in editable_input_fields(model, operation_kind=operation_kind)
    )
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

    ``shape`` is the ``mutation_input_shape`` descriptor: its selected fields and
    type name are emitted as computed, and its ``operation_kind`` is ``CREATE``
    (honor the per-field required rule) or ``PARTIAL`` (force every field
    optional). The relation-id strategy resolves the
    RELATED model's primary inside ``relation_input_annotation`` via the registry.

    ``overrides`` names python attrs a consumer ``input_class`` supplies
    (spec-036 relation-override / spec-010 contract). The builder counts their
    generated names for collision checks and skips annotation conversion for
    those fields. ``mutations/sets.py`` supplies these names from
    ``Meta.input_class`` or ``Meta.partial_input_class``.
    Shape selection refuses an empty input before binding reads any overrides.
    An empty generated remainder means the consumer supplies every selected field.

    Returns an UNMATERIALIZED ``@strawberry.input`` class. The phase-2.5
    bind calls ``materialize_mutation_input_class`` to pin it as a module global.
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

        # M2M is ALWAYS optional, even in the create input: a parent row cannot
        # carry M2M rows until it has a pk, and the resolver contract is
        # "replace-on-provide / clear-on-empty / unchanged-on-omit" -
        # which requires the M2M input to be omittable. The per-field required
        # rule (``input_field_required``) is meaningless for M2M (a forward M2M
        # always reports ``null=False, blank=False, has_default()=False``), so it
        # is consulted only for scalar / FK columns.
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
    """Return the uniform payload object-slot name for a primary type.

    ``"node"`` for a Relay-Node-shaped primary type, ``"result"`` otherwise.
    Single-sited so the payload builder and the resolver agree on the slot
    without re-deriving the Relay check.
    """
    return "node" if implements_relay_node(primary_type) else "result"


def payload_type_name(mutation_name: str) -> str:
    """Return the payload class name ``build_payload_type`` creates and every lazy return ref names."""
    return f"{mutation_name}Payload"


def build_payload_type(
    mutation_name: str,
    *,
    object_type: type[DjangoType] | None,
) -> type[WithStrawberryObjectDefinition]:
    """Build the shared payload with an explicit published GraphQL name.

    A model-backed payload has a nullable object slot, ``node`` for Relay or
    ``result`` otherwise, defaulting to ``None``. A model-less payload has an
    ``ok`` flag defaulting to ``False``. Both give each instance a fresh empty
    ``errors`` list. Pinning the name prevents Strawberry from recasing a
    payload class name that contains an underscore.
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
    return payload_cls

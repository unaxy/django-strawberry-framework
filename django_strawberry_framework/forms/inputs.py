"""Form-derived ``@strawberry.input`` generation substrate.

Builds the ``<FormClass>Input`` (create, plain form) and ``<FormClass>PartialInput`` (update)
classes from a form's declared fields (spec-038 Decision 7). Nothing here instantiates a form: the
basis is the class-level ``base_fields``, or the mapping a mutation's ``get_form_fields()`` hook
returns.

Generated input classes MUST become real globals of this module because
``strawberry.lazy("django_strawberry_framework.forms.inputs")`` resolves through
``module.__dict__``. ``materialize_form_input_class`` / ``clear_form_input_namespace`` own that
lifecycle.

A ``ModelForm`` field with a backing column is typed by the column, through the converters the read
``DjangoType`` uses, and must agree with its kind (``require_column_kind_agreement``). A field
whose static choices admit fewer values than the column lists publishes an enum of its own
(``_form_choice_narrowing``), and ``_input_typing_column`` decides which fields the form field
types instead. The two key spaces (``forms.Field`` / ``models.Field``) stay strictly separate: the
column is resolved first, then handed to the ``models.Field``-keyed converters.

A shape is identified by the form CLASS OBJECT, the operation kind, the effective field names and
the basis content (``_form_basis_content_identity``). Identical shapes share one class; two
distinct shapes on one name raise ``ConfigurationError`` at finalization.
"""

from __future__ import annotations

from types import GenericAlias
from typing import TYPE_CHECKING, Any

from django import forms
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models
from django.utils.choices import CallableChoiceIterator

from django_strawberry_framework import logger
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import (
    PARTIAL,
    annotate_queryset_relation,
    model_column_input_attr,
    model_column_write_annotation,
    model_column_write_kind,
    related_model_of_queryset,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import (
    build_enum_from_choices,
    choice_column_pairs,
    choice_enum_name,
    holds_values_as_given,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._array_field import array_element_field
from django_strawberry_framework.utils._narrowing import (
    dict_of,
    is_concrete_field,
    is_instance,
    is_mapping,
    is_real_instance,
    is_str,
    list_of,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
    InputFieldSpec,
    build_strawberry_input_class,
    is_input_attribute_name,
    make_input_namespace,
    name_set_input_type_name,
    optional_input_field,
    predicted_input_field_name,
    raise_first_input_field_collision,
    resolve_effective_fields,
    write_input_sources,
)
from django_strawberry_framework.utils.relations import (
    choice_key_field,
    is_forward_many_to_many,
    is_model_class,
    is_row_key_column,
    is_stored_column,
    non_pk_relation_key_attname,
)

from .converter import (
    convert_form_field,
    form_field_kind,
    form_field_reads_one_value,
    form_field_required,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from typing import TypeAlias

    from django_strawberry_framework.utils.typing import ConcreteField

    # A declarative form class - the only kind a form mutation's ``Meta.form_class``
    # validates to (``forms.Form`` / ``forms.ModelForm`` are siblings under
    # ``forms.BaseForm``, and only they carry the metaclass-built ``base_fields``).
    # ``ModelForm``'s model parameter is invariant in the stubs, so ``Any`` is the one
    # argument a consumer's ``ModelForm[Item]`` satisfies.
    # basedpyright: invariant model TypeVar; a consumer's ModelForm[Item] must be accepted
    FormClass: TypeAlias = type[forms.Form | forms.ModelForm[Any]]  # pyright: ignore[reportExplicitAny]
    #: Any ``ModelChoiceField``: its model parameter is read-only here.
    _ModelChoiceFieldAny: TypeAlias = forms.ModelChoiceField[models.Model]
else:
    # ``ModelChoiceField`` has no ``__class_getitem__`` at runtime: the hint stays the class.
    _ModelChoiceFieldAny = forms.ModelChoiceField

_MODEL_CHOICE_FIELD: type[_ModelChoiceFieldAny] = forms.ModelChoiceField

# Module path the ``strawberry.lazy(...)`` marker references for the FORM input
# namespace. Distinct from ``mutations.inputs``, so the model ``<Model>Input`` and the
# form ``<FormClass>Input`` never share a module ``__dict__`` slot.
INPUTS_MODULE_PATH: str = "django_strawberry_framework.forms.inputs"

# Plain ``DjangoFormMutation`` uses its own cache kind (spec-038 Decision 7).
# The plain form uses create-shaped naming and requiredness.
FORM: str = "form"

# The materialization ledger is scoped to this module by
# ``utils/inputs.py::make_input_namespace``. The factory supplies the writer
# and the namespace clear that the registry calls. Model-derived and form-derived
# input names live in separate module dictionaries.
_materialized_names, _materialize_input, _clear_input_namespace = make_input_namespace(
    INPUTS_MODULE_PATH,
    "DjangoFormMutation",
    owner="forms.input_namespace",
)
materialize_form_input_class = _materialize_input
clear_form_input_namespace = _clear_input_namespace


def get_form_fields(form_class: FormClass) -> dict[str, forms.Field]:
    """Return the form's declared field dict from ``base_fields`` - NO instantiation.

    ``base_fields`` is the class-level dict Django's form metaclasses fill at class creation; a
    ``ModelForm``'s holds its model-derived fields too. A form whose ``__init__`` requires
    constructor kwargs therefore still has a stable, request-independent shape
    (spec-038 Decision 7). The bases' overridable ``get_form_fields`` classmethod delegates here
    for its default.
    """
    return dict(form_class.base_fields)


def _form_field_basis(form_class: FormClass, form_fields: object = None) -> dict[str, forms.Field]:
    """Return the validated field basis used by every form-input operation.

    ``form_fields`` is the mapping a mutation's ``get_form_fields`` hook returned, which the hook
    must keep request-independent; without it the form's ``base_fields`` are read. The copy keeps
    later passes from observing a caller's mutation. A hook value that is no ``Mapping``, a name no
    input attribute can take and a value that is no ``forms.Field`` raise ``ConfigurationError``.
    The mapping is the consumer's and is copied untouched, so whatever its ``keys()`` /
    ``__getitem__`` raise, a ``TypeError`` included, propagates.
    """
    source = get_form_fields(form_class) if form_fields is None else form_fields
    if not is_mapping(source):
        raise ConfigurationError(
            f"DjangoFormMutation for {form_class.__name__} get_form_fields() must return "
            "a mapping of field names to forms.Field instances.",
        )
    basis = dict_of(source)
    # A field name becomes a generated input attribute, so a name
    # ``is_input_attribute_name`` refuses is reported here instead of failing the build.
    # ``base_fields`` keys are always identifiers (declared form attributes / model
    # columns), so this rejects only hook names that could never have built an input.
    # A kept name is read as its text (``introspection.plain_str``): a ``StrEnum`` / ``TextChoices``
    # member publishes the exact ``str`` it spells, never the member, as the attribute name.
    invalid_names: list[object] = []
    invalid_fields: list[object] = []
    valid: dict[str, forms.Field] = {}
    for name, field in basis.items():
        valid_name = is_input_attribute_name(name)
        if not valid_name:
            invalid_names.append(name)
        # The same hook can map a name to any value; a lazy proxy is refused by its real class.
        if not is_real_instance(field, forms.Field):
            invalid_fields.append(name)
        elif valid_name:
            valid[introspection.plain_str(name)] = field
    if invalid_names or invalid_fields:
        # The per-entry join keeps the benign ``['a', 'b']`` list-repr byte shape.
        raise ConfigurationError(
            f"DjangoFormMutation for {form_class.__name__} get_form_fields() must return "
            "a mapping of string names to forms.Field instances; invalid names "
            f"[{', '.join(repr(name) for name in invalid_names)}], invalid "
            f"fields [{', '.join(repr(name) for name in invalid_fields)}].",
        )
    return valid


def normalize_form_field_basis(
    form_class: FormClass,
    form_fields: object,
) -> dict[str, forms.Field]:
    """Normalize a mutation hook's returned field basis with typed diagnostics.

    The same hook runs for class validation, input-name derivation and input building, each
    through here. A hook's own exceptions propagate unchanged.
    """
    if form_fields is None:
        raise ConfigurationError(
            f"DjangoFormMutation for {form_class.__name__} get_form_fields() must return "
            "a mapping of field names to forms.Field instances, not None.",
        )
    return _form_field_basis(form_class, form_fields)


def _form_basis_content_identity(
    form_class: FormClass,
    form_fields: Mapping[str, forms.Field] | None = None,
    *,
    effective_field_names: frozenset[str],
) -> tuple[tuple[str, type[forms.Field], str, bool, object, object], ...]:
    """Return a hashable projection of the hook basis that determines input content.

    The fourth component of the shape identity (spec-038 Decision 7). Hooks that return equal
    content share one input class; different content builds a separate class, which the
    materialization ledger refuses under a shared name. Each entry holds what a basis field gives
    the input: its name, class, decode kind, effective requiredness, queryset model and narrowed
    choice values.

    ``effective_field_names`` decides which choice refusals raise. One for a field the input emits
    escapes here, before the cache lookup; an excluded field's projects ``None``. A malformed basis
    raises ``ConfigurationError``.
    """
    basis = _form_field_basis(form_class, form_fields)
    # The backing column is resolved once per field and shared by the requiredness decision and
    # the choice-narrowing projection, the same resolution ``_field_triple_and_spec`` receives.
    return tuple(
        (
            name,
            type(field),
            form_field_kind(field),
            form_field_required(field, column=column),
            related_model_of_queryset(getattr(field, "queryset", None)),
            _choice_narrowing_identity(
                name,
                field,
                column,
                form_class,
                emitted=name in effective_field_names,
            ),
        )
        for name, field in basis.items()
        for column in (_model_column_for(form_class, name),)
    )


def resolve_effective_form_fields(
    form_class: FormClass,
    *,
    fields: object = None,
    exclude: object = None,
    form_fields: Mapping[str, forms.Field] | None = None,
    operation_kind: str | None = None,
) -> dict[str, forms.Field]:
    """Return the effective ``{name: forms.Field}`` dict after ``fields`` / ``exclude``.

    The shared ``utils/inputs.py::resolve_effective_fields`` over the validated basis: supplying
    both selectors, a bare string, a duplicate, a name outside the basis and an empty result each
    raise ``ConfigurationError``. The result is in basis order whichever selector narrows it.

    On an update (``PARTIAL``) a field backed by an editable row-key column, a composite key's
    member included, is no input, and naming it in ``fields`` raises. It can stay on the bound
    form, which validates it against its initial. Any other ``operation_kind``, ``None`` included,
    keeps it.
    """
    basis = _form_field_basis(form_class, form_fields)
    return resolve_effective_fields(
        basis,
        fields_ordered=False,
        fields=fields,
        exclude=exclude,
        subject=f"DjangoFormMutation for {form_class.__name__}",
        seq_flavor="DjangoFormMutation / DjangoModelFormMutation",
        unknown_noun="unknown form field(s)",
        empty_message=(
            f"DjangoFormMutation input for {form_class.__name__} has no fields; "
            "Meta.fields / Meta.exclude narrowed the form field set to empty (or the "
            "form declares no fields). A form input must define at least one field."
        ),
        # An editable primary-key column (``utils/relations.py::is_row_key_column``) is
        # never written by an update: ``construct_instance`` would assign it to the located
        # instance and ``save()`` would write a different row. ``editable=False`` keys are
        # never assigned, and a create keeps its client-assigned key.
        row_identity=frozenset(
            name
            for name in basis
            if operation_kind == PARTIAL
            and (column := _model_column_for(form_class, name)) is not None
            and is_row_key_column(column)
            and column.editable
        ),
    )


def form_input_type_name(
    form_class: FormClass,
    operation_kind: str,
    effective_field_names: tuple[str, ...],
    *,
    form_fields: Mapping[str, forms.Field] | None,
) -> str:
    """Return the generated input-class name for a form shape (spec-038 Decision 7).

    The un-narrowed shape takes ``<FormClass>Input`` (create, plain form) or
    ``<FormClass>PartialInput`` (update); a narrowed one takes a deterministic name built from its
    field names. Un-narrowed is read for the same operation, so an update input that drops only the
    row key keeps the canonical name.

    The name reads only the form class's ``__name__``, the operation kind and the field names. Two
    shapes that differ in basis content alone share a name, as two form classes of one
    ``__name__`` can, and collide loudly at the materialize ledger.
    """
    return name_set_input_type_name(
        form_class.__name__,
        is_partial=operation_kind == PARTIAL,
        effective_field_names=effective_field_names,
        full_field_names=tuple(
            resolve_effective_form_fields(
                form_class,
                form_fields=form_fields,
                operation_kind=operation_kind,
            ),
        ),
    )


def _model_column_for(form_class: FormClass, name: str) -> ConcreteField | None:
    """Return the backing model column for a ``ModelForm`` field ``name``, or ``None``.

    ``None`` for a plain ``Form``, and for a ``ModelForm`` field that stands for no model column
    (``backing_column``): a ``confirm``, or one reusing the name of a reverse relation,
    ``GenericForeignKey`` or ``GenericRelation``. ``get_field`` resolves those names too, and
    treating one as a column would publish a relation id input or crash on a missing related model.
    The caller types such a field through ``convert_form_field``.
    """
    # A ``ModelForm``'s ``_meta`` is its ``ModelFormOptions``, whose ``model`` is the
    # ``Meta.model`` class ``ModelFormMetaclass`` already read ``_meta`` from
    # (``fields_for_model``); a plain ``Form`` has no ``_meta``.
    model: type[models.Model] | None = getattr(
        introspection.class_mro_attr(form_class, "_meta", None),
        "model",
        None,
    )
    return None if model is None else backing_column(model, name)


def backing_column(model: type[models.Model], name: str) -> ConcreteField | None:
    """Return the ``model`` column a form field ``name`` stands for, or ``None``.

    Named as ``get_field`` names it, by field name or by a forward relation's ``attname``:
    an extra ``category_id = forms.IntegerField()`` takes the ``category`` column's id. The
    input build and an update's omitted fields (``forms/resolvers.py::_disable_omitted``) both
    ask here, so a field the input makes optional has a stored value to clean.
    """
    try:
        column = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    # A reverse relation (``ForeignObjectRel``) is no model ``Field``; of the rest, only a
    # forward M2M or a stored column (Django's ``concrete_fields``) backs a form field.
    if not is_concrete_field(column):
        return None
    if not (is_forward_many_to_many(column) or is_stored_column(column)):
        return None
    return column


def relation_target_model(
    form_class: FormClass,
    name: str,
    field: forms.Field,
) -> type[models.Model] | None:
    """Return the model a relation form field's ids are decoded against, or ``None``.

    The backing column's related model for a ``ModelForm`` column (a relation column:
    ``require_column_kind_agreement`` refuses a relation field over any other), else the
    field's class-level ``queryset.model``: the basis the input build records on the field's
    ``InputFieldSpec.related_model``. ``None`` when neither names a model (a column-less
    field whose queryset is assigned per request).
    """
    column = _model_column_for(form_class, name)
    model = (
        related_model_of_queryset(getattr(field, "queryset", None))
        if column is None
        else column.related_model
    )
    return model if is_model_class(model) else None


def _names_one_row(model: type[models.Model], field: ConcreteField) -> bool:
    """Return whether ``field`` alone is unique on ``model``: Django's fields.E311 test, extended.

    ``unique=True`` (a primary key included), a one-field ``unique_together`` entry, or a
    ``UniqueConstraint`` over that field alone with no condition and no expression
    (``Options.total_unique_constraints``). E311 reads only the target's own declarations;
    this extends it to the declarations the target inherits, which Django keeps on the
    declaring class, so a proxy or multi-table child is unique through its parent's.
    """
    if field.unique:
        return True
    alone = ({field.name}, {field.attname})
    return any(
        any(set(group) in alone for group in declarer._meta.unique_together)
        or any(
            set(constraint.fields) in alone
            for constraint in declarer._meta.total_unique_constraints
        )
        for declarer in (model, *model._meta.all_parents)
    )


# The plain-word name of each write kind, for the kind-agreement refusal's message.
_KIND_WORDS: dict[str, str] = {
    SCALAR: "scalar",
    RELATION_SINGLE: "single-relation",
    RELATION_MULTI: "multi-relation",
    FILE: "file",
}


# Django's built-in temporal form classes. Each reads only the temporal kind it parses, so
# one over a temporal column whose value it cannot read fails or truncates every value the
# input carries (``_require_temporal_reader``).
_TEMPORAL_FORM_CLASSES: tuple[type[forms.Field], ...] = (
    forms.DateField,
    forms.DateTimeField,
    forms.TimeField,
    forms.DurationField,
    forms.SplitDateTimeField,
)

# Each temporal column class with the built-in form classes that read its value: first the
# form class Django's ``ModelForm`` builds for it (the column's own ``formfield()``), then
# admin's ``SplitDateTimeField`` over a ``DateTimeField``
# (``django.contrib.admin.options.FORMFIELD_FOR_DBFIELD_DEFAULTS``). A ``DateTimeField`` over
# a ``DateField`` pairs with nothing: its ``to_python`` makes the input's date midnight in the
# current time zone and the column's ``to_python`` takes the date of that instant in the
# default zone, so a current zone ahead of the default stores an earlier day
# (``_TEMPORAL_ZONE_SHIFTS``). The most specific class in a column's MRO answers
# (``introspection.mro_entry``), so a ``DateTimeField`` reads its own row, never its ``DateField``
# base's.
_TEMPORAL_COLUMN_FORM_CLASSES: dict[type, tuple[type, ...]] = {
    models.DateTimeField: (type(models.DateTimeField().formfield()), forms.SplitDateTimeField),
    models.DateField: (type(models.DateField().formfield()),),
    models.TimeField: (type(models.TimeField().formfield()),),
}

# Each temporal column class with the built-in form class that parses its value but shifts it
# through the current time zone, for ``_require_temporal_reader``'s refusal message.
_TEMPORAL_ZONE_SHIFTS: dict[type, type[forms.Field]] = {
    models.DateField: forms.DateTimeField,
}


def require_column_kind_agreement(
    form_class: FormClass,
    form_fields: Mapping[str, forms.Field] | None = None,
) -> None:
    """Refuse a declared field whose kind disagrees with the model column it is named after.

    The input types and decodes a column-backed field by the column's kind
    (``model_column_write_kind``), while the bound form reads it by its own
    (``converter.form_field_kind``). A field of another kind fails or drops every value, or writes
    one no relation decode checked: a ``ModelChoiceField`` over a text column stores the ``str()``
    of any row its queryset holds, one the target's visibility query hides included. So it is a
    ``ConfigurationError``.

    A scalar field over a relation column agrees: the decode hands it the visible row's key, as an
    HTML form posts it, and the form resolves the key itself (a ``clean_<field>`` returning the
    row). A built-in temporal field must also read its column's value
    (``_require_temporal_reader``).

    ``form_fields`` is the set the operation binds: every declared field for an update, the input's
    own fields for a create.
    """
    for name, field in _form_field_basis(form_class, form_fields).items():
        column = _model_column_for(form_class, name)
        if column is None:
            continue
        column_kind = model_column_write_kind(column)
        field_kind = form_field_kind(field)
        if field_kind != column_kind and not (
            field_kind == SCALAR and column_kind in (RELATION_SINGLE, RELATION_MULTI)
        ):
            raise ConfigurationError(
                f"Form {form_class.__name__} field {name!r} ({introspection.kind(field)}) is a "
                f"{_KIND_WORDS[field_kind]} field over the {_KIND_WORDS[column_kind]} column "
                f"{column.model.__name__}.{column.name}: the input carries the column's "
                "value and the form reads the field's. Declare a form field of the column's "
                "kind, or name the field after no model column; an update binds every declared "
                "field, including those Meta.fields / Meta.exclude leave out of its input.",
            )
        _require_temporal_reader(form_class, name, field, column)


def _require_temporal_reader(
    form_class: FormClass,
    name: str,
    field: forms.Field,
    column: ConcreteField,
) -> None:
    """Refuse a built-in temporal form field over a temporal column whose value it cannot read.

    The input carries a temporal column's value as the column's own Python type, and each of
    Django's temporal form classes reads only the kind it parses: ``forms.DateField`` raises on
    every value of a ``TimeField`` column and drops the time of day of a ``DateTimeField``
    column's, and ``forms.DateTimeField`` can store an earlier day in a ``DateField`` column
    (``_TEMPORAL_COLUMN_FORM_CLASSES``).

    A field passes when its nearest built-in temporal class is one that table pairs with the
    column, or when its class overrides ``to_python`` or ``clean`` to read the value itself. So do
    a form field of no temporal class (a ``CharField`` reads the value's text) and a column of no
    paired class (a ``DurationField``, whose input scalar a ``SCALAR_MAP`` entry decides).
    """
    paired = introspection.mro_entry(_TEMPORAL_COLUMN_FORM_CLASSES, type(column))
    reader_entry = introspection.mro_entry(
        dict.fromkeys(_TEMPORAL_FORM_CLASSES),
        type(field),
    )
    reader = reader_entry[0] if reader_entry is not None else None
    if (
        paired is None
        or reader is None
        or reader in paired[1]
        or introspection.overrides(type(field), reader, "to_python", "clean")
    ):
        return
    readers = " or ".join(klass.__name__ for klass in paired[1])
    shifting = _TEMPORAL_ZONE_SHIFTS.get(paired[0])
    if reader is shifting:
        failure = "shifts the"
        why = (
            "reads the date as midnight in the current time zone, so a current zone ahead of the "
            "default stores an earlier day"
        )
    else:
        failure = "cannot read the"
        why = "reads only the kind it parses"
    raise ConfigurationError(
        f"Form {form_class.__name__} field {name!r} ({introspection.kind(field)}) {failure} "
        f"value of the {introspection.kind(column)} column {column.model.__name__}.{column.name}: "
        f"the input carries the column's value and {introspection.name(reader)} {why}. Declare a "
        f"{readers}, a CharField, or a subclass that reads the value by overriding to_python "
        "or clean; an update binds every declared field, including those Meta.fields / "
        "Meta.exclude leave out of its input.",
    )


def form_binds_class_fields(form_class: FormClass) -> bool:
    """Return whether constructing ``form_class`` binds a copy of each class-level field.

    Django's ``BaseForm.__init__`` deep-copies ``base_fields`` into ``form.fields`` and
    then calls ``order_fields``; ``BaseModelForm.__init__`` adds only its
    ``limit_choices_to`` filter, a queryset over the same model. A form that resolves
    ``__init__`` and ``order_fields`` to Django's own therefore binds every field over the
    queryset model its class declares; an override of either may rebuild a field.
    """
    construction_base = (
        forms.BaseModelForm if issubclass(form_class, forms.BaseModelForm) else forms.BaseForm
    )
    return not (
        introspection.overrides(form_class, construction_base, "__init__")
        or introspection.overrides(form_class, forms.BaseForm, "order_fields")
    )


def require_class_choice_models(
    form_class: FormClass,
    form_fields: Mapping[str, forms.Field] | None = None,
    *,
    required_only: bool = False,
) -> None:
    """Refuse a class-level model-choice field over a model its relation column never names.

    The request refuses a bound model-choice field over a model that is neither its column's
    related model nor a subclass of it (``forms/resolvers.py::_assert_bound_choice_agreement``).
    Where the bound field is certain to be the class-level one, such a field would fail every
    request that binds it, so it is a ``ConfigurationError`` at schema build. The caller decides
    that it is certain (``form_binds_class_fields``, and a mutation that keeps the default
    ``get_form``).

    ``form_fields`` is the set the operation binds: every declared field for an update, whose bound
    form validates them all, and the input's own fields for a create. A create passes
    ``required_only``: it may omit an optional field and then never binds it, so such a field fails
    only the create that sends it, at request time.

    A class-level field with no queryset is left to the form, and a model-choice field over a
    column that is no relation to ``require_column_kind_agreement``.
    """
    class_fields = get_form_fields(form_class)
    for name, field in _form_field_basis(form_class, form_fields).items():
        class_field = class_fields.get(name)
        column = _model_column_for(form_class, name)
        if (
            not is_instance(field, _MODEL_CHOICE_FIELD)
            or not is_instance(class_field, _MODEL_CHOICE_FIELD)
            or column is None
            or (required_only and not form_field_required(field, column=column))
        ):
            continue
        target = relation_target_model(form_class, name, field)
        queryset = class_field.queryset
        if target is None or queryset is None or issubclass(queryset.model, target):
            continue
        raise ConfigurationError(
            f"Form {form_class.__name__} field {name!r} looks its choice up among "
            f"{queryset.model.__name__} rows, but the input decodes {name!r} ids against "
            f"{introspection.name(target)}, the model its column relates to, so every write that binds "
            f"{name!r} would be refused. Declare the field's queryset over {introspection.name(target)} "
            "or a subclass of it, or assign it in the form's __init__ or the mutation's "
            "get_form.",
        )


def require_readable_choice_keys(
    form_class: FormClass,
    form_fields: Mapping[str, forms.Field] | None = None,
) -> None:
    """Refuse a model-choice field whose ``to_field_name`` is not a unique column of its target.

    The decode binds the value ``to_field_name`` reads off the one row it admitted, and the bound
    form looks that value up again, so the key must name that row alone: unset, ``""``, ``"pk"``,
    or a concrete field of the target, by name or attname, that is unique on its own
    (``_names_one_row``). Any other is a ``ConfigurationError``: a single field's lookup would
    raise ``MultipleObjectsReturned`` or resolve another row, and a multiple field would link every
    row sharing the key, one the target's visibility query hides included.

    ``form_fields`` is the set the operation binds: every declared field for an update, whose bound
    form validates them all, and the input's own fields for a create. A field whose target model is
    unknown at build (no model column and no class-level queryset) is not checked here; the
    relation annotation refuses one the input carries.
    """
    for name, field in _form_field_basis(form_class, form_fields).items():
        if not is_instance(field, _MODEL_CHOICE_FIELD):
            continue
        key = read_attr(field, "to_field_name", None)
        if not is_str(key) or not key or key == "pk":
            continue
        model = relation_target_model(form_class, name, field)
        if model is None:
            continue
        target = choice_key_field(model, key)
        if target is None or not is_stored_column(target) or not _names_one_row(model, target):
            raise ConfigurationError(
                f"DjangoFormMutation for {form_class.__name__}: field {name!r} sets "
                f"to_field_name={key!r}, which is not a unique concrete field of "
                f"{model.__name__}. A relation id names its row by primary key and the "
                "form looks up the key read off that row, so to_field_name must be "
                f"'pk' or a concrete field of {model.__name__} that is unique on its own "
                "(unique=True, a one-field unique_together, or a UniqueConstraint over it "
                "alone with no condition).",
            )


def _form_admits_choice_value(
    field: forms.ChoiceField,
    value: object,
    *,
    writes_list: bool,
) -> bool:
    """Return whether a form choice field admits ``value``, the way its own ``validate`` decides.

    The field's own ``to_python`` then ``validate`` judge the value; a ``MultipleChoiceField``
    judges the one-element list ``[value]``, so each listed value is judged as an element. The
    field's validators and a ``TypedChoiceField`` coerce stay out (they run in ``clean``): the
    narrowing reads the field's choices, not consumer checks that may query or depend on the
    request. Any exception other than ``ValidationError`` the field raises propagates to the
    schema build.
    """
    try:
        field.validate(field.to_python([value] if writes_list else value))
    except ValidationError:
        return False
    return True


def _input_shape_disagrees(field: forms.Field, column: ConcreteField) -> bool:
    """Return whether ``field`` reads its value in another shape than ``column`` stores it.

    The form itself then turns its value into the stored one (a ``clean_<field>``), and the input
    types the field as the form field reads it. Two directions:

    - A ``MultipleChoiceField``, which cleans to a list, over a scalar column that stores one
      value: neither an ``ArrayField`` nor a ``JSONField``, and listing no choices. Over a column
      listing choices the field is refused instead (``_form_choice_narrowing``).
    - A built-in form field that reads a single value (``converter.form_field_reads_one_value``)
      over an ``ArrayField``. A field reading a list reads the column's own, and a bare
      ``forms.Field`` or a consumer field no registered class covers is typed by the column, as
      nothing states what it reads.
    """
    if array_element_field(column) is not None:
        return form_field_reads_one_value(field)
    return (
        isinstance(field, forms.MultipleChoiceField)
        and model_column_write_kind(column) == SCALAR
        and not isinstance(column, models.JSONField)
        and not column.choices
    )


def _reads_one_value_of_held_json(field: forms.Field, column: ConcreteField) -> bool:
    """Return whether ``field`` reads one value of its own kind over a column holding JSON as given.

    The column (``types/converters.py::holds_values_as_given``: a ``JSONField``) stores what the
    field cleans as given, so a ``CharField`` handed a decoded JSON object would store its Python
    text (``"{'a': 1}"``) as a JSON string, and a ``BooleanField`` its truthiness. Such a field is
    therefore typed by the form field, and reads what the client sends as an HTML form posts it.

    A field reading a list or any JSON value, and a bare ``forms.Field`` or a consumer field no
    registered class covers, keep the column's ``JSON``. A ``JSONField`` listing choices does not
    qualify: a field over it keeps the column's read enum, narrowed as any choice column's is.
    """
    return (
        form_field_reads_one_value(field) and holds_values_as_given(column) and not column.choices
    )


def _input_typing_column(field: forms.Field, column: ConcreteField | None) -> ConcreteField | None:
    """Return the column ``field``'s input is typed by, or ``None`` to type it by the form field.

    The backing ``column`` itself, unless the field reads its value in another shape
    (``_input_shape_disagrees``) or reads one value over a column holding JSON as given
    (``_reads_one_value_of_held_json``): then ``converter.convert_form_field`` types the field. One
    such field answers an element column: a single-value ``ChoiceField`` over an ``ArrayField``
    whose ``base_field`` lists choices carries one element, so the ``base_field`` types it,
    narrowed by the form's choices (``_form_choice_narrowing``).
    """
    if column is None:
        return None
    if _reads_one_value_of_held_json(field, column):
        return None
    if not _input_shape_disagrees(field, column):
        return column
    element = array_element_field(column)
    if (
        element is not None
        and element.choices
        and isinstance(field, forms.ChoiceField)
        and not is_instance(field, _MODEL_CHOICE_FIELD)
    ):
        return element
    return None


def _advise_shape_disagreement(
    form_class: FormClass,
    form_fields: Mapping[str, forms.Field] | None,
    *,
    is_update: bool,
) -> None:
    """Log one warning per field the build binds whose input shape disagrees with its column.

    The build cannot see the value a bound form's ``clean_<field>`` returns, so it advises instead
    of refusing. An update's warning also names the initial: an omitted field cleans the form's
    initial (``forms/resolvers.py::_disable_omitted``), which a ``ModelForm`` reads off the row in
    the column's shape, so the form must present it in the field's.
    """
    for name, field in _form_field_basis(form_class, form_fields).items():
        column = _model_column_for(form_class, name)
        if column is None or not _input_shape_disagrees(field, column):
            continue
        column_label = f"{column.model.__name__}.{column.name}"
        if array_element_field(column) is None:
            column_words = f"single-value column {column_label}, which lists no choices"
            value_words, write_hint, initial_hint = "a list", "joined", "split into"
            failure = "fails validation"
        else:
            column_words = f"list column {column_label}"
            value_words = "a single value"
            write_hint, initial_hint = "wrapped into a list", "picked from the stored list into"
            failure = "fails validation or writes a value made from the stored list"
        message = (
            "Form %s field %r is a %s over the %s: its input is %s, which the form "
            "must turn into the column's value (e.g. %s in clean_%s)."
        )
        args: tuple[object, ...] = (
            form_class.__name__,
            name,
            introspection.kind(field),
            column_words,
            value_words,
            write_hint,
            name,
        )
        if is_update:
            message += (
                " An update omitting the field cleans the field's initial value, so the form "
                "must present the stored value as %s (e.g. %s self.initial[%r] in __init__), "
                "or that update %s."
            )
            args += (
                value_words,
                initial_hint,
                name,
                failure,
            )
        logger.warning(message, *args)


def _form_choice_narrowing(
    name: str,
    field: forms.Field,
    column: ConcreteField,
    form_class: FormClass,
) -> tuple[list[tuple[object, object]], bool] | None:
    """Return the column choices a form choice field narrows its input to, or ``None``.

    ``None`` publishes the column's own type. That is the answer for a field that admits every
    value the column lists, for a column without choices, for a relation or file column (even one
    declaring choices), for a field that is no ``ChoiceField``, and for a ``ModelChoiceField``,
    whose choices are rows read at request time. Otherwise the answer is ``(pairs, writes_list)``:
    the column's ``(value, label)`` pairs the field admits, in column order
    (``types/converters.py::choice_column_pairs``), and whether the field writes a list. Members
    and values are the column's, so a narrowed enum decodes to the raw value the column stores.

    Only static choices narrow, because the published type is built once, at schema build. Callable
    choices and an empty set (choices assigned in ``__init__``) answer ``None``, and the bound form
    still refuses a value outside its request-time choices.

    Two fields are a ``ConfigurationError``: a ``MultipleChoiceField`` over a single-value choice
    column, where no list is a value the column lists (over an ``ArrayField`` it narrows the
    ``base_field``'s choices), and a field admitting no non-empty value the column lists, whose
    input could carry at most the empty value.
    """
    if not isinstance(field, forms.ChoiceField) or isinstance(field, _MODEL_CHOICE_FIELD):
        return None
    element = array_element_field(column)
    choice_column = element or column
    if not choice_column.choices:
        return None
    if model_column_write_kind(column) != SCALAR:
        # A relation or file column declaring choices keeps its own kind and its id or
        # ``Upload`` type: the published type must match the kind the decode routes the value by.
        return None
    writes_list = isinstance(field, forms.MultipleChoiceField)
    if writes_list and element is None:
        raise ConfigurationError(
            f"Form {form_class.__name__} field {name!r} is a "
            f"{introspection.kind(field)} over the single-value choice column "
            f"{column.model.__name__}.{column.name}: it writes a list, which is not one of the "
            "column's choices. Declare a ChoiceField to write one value, or store many values in "
            "an ArrayField column whose base_field declares the choices.",
        )
    choices: object = field.choices
    if isinstance(choices, CallableChoiceIterator) or not list_of(choices):
        return None
    listed = choice_column_pairs(choice_column)
    admitted = [
        (value, label)
        for value, label in listed
        if _form_admits_choice_value(field, value, writes_list=writes_list)
    ]
    if len(admitted) == len(listed):
        return None
    if all(isinstance(value, str) and value == "" for value, _label in admitted):
        raise ConfigurationError(
            f"Form {form_class.__name__} field {name!r} admits none of the "
            "non-empty values the choice column "
            f"{choice_column.model.__name__}.{choice_column.name} lists, so no non-empty value "
            "its input could carry passes the form. Declare choices the column lists, or drop "
            "the field via Meta.fields / Meta.exclude.",
        )
    return admitted, writes_list


def _choice_narrowing_identity(
    name: str,
    field: forms.Field,
    column: ConcreteField | None,
    form_class: FormClass,
    *,
    emitted: bool,
) -> object:
    """Project the column values a choice field narrows its input to, for the shape identity.

    ``None`` when the field publishes its typing column's type (``_input_typing_column``) or
    is typed by the form field; otherwise ``(writes_list, values)``.
    A refusal for an emitted field escapes before cache lookup. A refusal for an
    excluded field projects ``None`` because its choices never reach the input.
    """
    typed_column = _input_typing_column(field, column)
    if typed_column is None:
        return None
    try:
        narrowing = _form_choice_narrowing(name, field, typed_column, form_class)
    except ConfigurationError:
        if emitted:
            raise
        return None
    if narrowing is None:
        return None
    pairs, writes_list = narrowing
    return writes_list, tuple(value for value, _label in pairs)


def _field_triple_and_spec(
    name: str,
    field: forms.Field,
    column: ConcreteField | None,
    type_name: str,
    form_class: FormClass,
) -> tuple[str, object, InputFieldSpec, bool]:
    """Resolve one form field to its ``(python_attr, base_annotation, InputFieldSpec, required)``.

    ``_input_typing_column`` decides which side types the field. A column types it through
    ``model_column_input_attr`` and ``model_column_write_annotation``, or through the narrowed enum
    (``_form_choice_narrowing``); without one ``convert_form_field`` does, and the relation id or
    ``Upload`` annotation is supplied here. Requiredness reads the backing column whichever side
    types the field (``converter.form_field_required``). The annotation is returned before the
    caller widens it for an optional field.

    ``InputFieldSpec.target_name`` is the form field's declared name, and ``related_model`` the
    model that types a relation's id. ``binds_json_text`` marks a declared ``forms.JSONField``
    whose scalar input is not ``String``: the resolver presents its value as JSON text when the
    bound field reads that (``forms/resolvers.py::_bind_provided_presentations``).
    """
    related_model: type[models.Model] | None = None
    field_required = form_field_required(field, column=column)
    typed_column = _input_typing_column(field, column)
    narrowing = (
        None
        if typed_column is None
        else _form_choice_narrowing(name, field, typed_column, form_class)
    )
    if narrowing is not None:
        pairs, writes_list = narrowing
        python_attr, kind = name, SCALAR
        # ``<InputTypeName><FieldName>Enum`` over the admitted pairs; a list-writing field
        # publishes ``list[<enum>]`` with a non-null element.
        enum_cls = build_enum_from_choices(
            pairs,
            choice_enum_name(type_name, name),
            source_label=f"Form {form_class.__name__} field {name!r}",
        )
        annotation = GenericAlias(list, (enum_cls,)) if writes_list else enum_cls
    elif typed_column is not None:
        python_attr = model_column_input_attr(typed_column)
        annotation = model_column_write_annotation(
            typed_column,
            type_name,
            primary_of=registry.get,
        )
        kind = model_column_write_kind(typed_column)
        if kind in (RELATION_SINGLE, RELATION_MULTI):
            # The decode resolves ids against the SAME model the id type derived
            # from (the backing column's related model), not the form field's
            # (possibly ``None``) ``queryset.model``.
            related_model = typed_column.related_model
    else:
        conversion = convert_form_field(field)
        if conversion.kind == FILE:
            python_attr, annotation, kind = name, Upload, FILE
        elif conversion.kind in (RELATION_SINGLE, RELATION_MULTI):
            # ``convert_form_field`` answers a relation kind only for a
            # ``ModelChoiceField`` (the multi variant subclasses it). With no backing
            # column its related model is its ``queryset.model``, under the model-backed
            # path's ``<name>_id`` / ``list[<id>]`` naming and id-type rule; a queryset
            # assigned in ``__init__`` is ``None`` in the ``base_fields`` read here.
            relation_field = require_instance(field, _MODEL_CHOICE_FIELD)
            many = conversion.kind == RELATION_MULTI
            python_attr, annotation, related_model = annotate_queryset_relation(
                relation_field.queryset,
                many=many,
                python_attr=name if many else f"{name}_id",
                primary_of=registry.get,
                missing=lambda: ConfigurationError(
                    f"Form {form_class.__name__!r} field {name!r} is a "
                    f"{introspection.kind(field)} whose queryset is None at class definition. "
                    "Schema-time input generation reads base_fields WITHOUT instantiating the "
                    "form, so a queryset assigned in __init__ is not visible and the relation "
                    "id type cannot be resolved. Declare the field with a concrete queryset "
                    "(e.g. ModelChoiceField(queryset=Model.objects.all())), or drop it from "
                    "the generated input via Meta.fields / Meta.exclude.",
                ),
            )
            kind = conversion.kind
        else:
            python_attr, annotation, kind = name, conversion.annotation, conversion.kind

    spec = InputFieldSpec(
        input_attr=python_attr,
        graphql_name=predicted_input_field_name(python_attr),
        target_name=name,
        kind=kind,
        related_model=related_model,
        key_attname=None if related_model is None else non_pk_relation_key_attname(column),
        # The resolver checks the actual bound reader and current value after construction.
        binds_json_text=kind == SCALAR
        and annotation is not str
        and isinstance(field, forms.JSONField),
    )
    return python_attr, annotation, spec, field_required


def build_form_input_class(
    form_class: FormClass,
    *,
    operation_kind: str,
    fields: object = None,
    exclude: object = None,
    form_fields: Mapping[str, forms.Field] | None = None,
) -> tuple[type[object], list[InputFieldSpec]]:
    """Build ONE ``@strawberry.input`` class from a form's declared fields.

    Create and plain-form inputs take each field's requiredness from
    ``converter.form_field_required``. A partial input makes model-backed fields optional and
    leaves a column-less one as it is, so a required ``confirm`` stays required on update
    (spec-038 Decision 7).

    The kind check (``require_column_kind_agreement``) and the shape warning
    (``_advise_shape_disagreement``) cover the fields the operation binds: every declared field for
    an update, the input's own for a create. Relation keys are the caller's check, run for every
    declaration rather than every build (``forms/sets.py::_cached_build_form_input``).
    """
    effective = resolve_effective_form_fields(
        form_class,
        fields=fields,
        exclude=exclude,
        form_fields=form_fields,
        operation_kind=operation_kind,
    )
    # An update validates every declared field; a create binds only its own.
    bound_fields = form_fields if operation_kind == PARTIAL else effective
    require_column_kind_agreement(form_class, bound_fields)
    _advise_shape_disagreement(form_class, bound_fields, is_update=operation_kind == PARTIAL)
    type_name = form_input_type_name(
        form_class,
        operation_kind,
        tuple(effective),
        form_fields=form_fields,
    )
    is_partial = operation_kind == PARTIAL

    triples: list[tuple[str, object, dict[str, object]]] = []
    field_specs: list[InputFieldSpec] = []
    for name, field in effective.items():
        column = _model_column_for(form_class, name)
        python_attr, annotation, spec, field_required = _field_triple_and_spec(
            name,
            field,
            column,
            type_name,
            form_class,
        )
        field_specs.append(spec)

        required = False if (is_partial and column is not None) else field_required
        annotation, field_kwargs = optional_input_field(annotation, widen=not required)
        triples.append((python_attr, annotation, field_kwargs))

    # A relation ``foo`` remaps to input attr ``foo_id``, so a literal ``foo_id`` field
    # beside it would be silently dropped by ``build_strawberry_input_class``.
    sources = write_input_sources(
        f"Form {form_class.__name__!r}",
        "form",
        {spec.input_attr: spec.target_name for spec in field_specs},
    )
    raise_first_input_field_collision(
        field_specs,
        sources=sources,
        name_of=lambda spec: spec.target_name,
    )
    input_cls = build_strawberry_input_class(type_name, triples, sources=sources)
    return input_cls, field_specs


def guard_required_fields(
    form_class: FormClass,
    effective_field_names: Collection[str],
    form_fields: Mapping[str, forms.Field] | None = None,
    *,
    partial: bool = False,
) -> None:
    """Raise if a narrowing drops a required form field a bound form cannot validate without.

    The ``ConfigurationError`` names each such field. A create or a plain form checks every
    declared name ``converter.form_field_required`` makes required, the rule the build
    publishes. The check never calls ``convert_form_field``, so it cannot raise on an
    unsupported field the narrowing drops. A ``partial`` (update) checks only the column-less ones:
    an omitted model-backed field is cleaned from the located row
    (``forms/resolvers.py::_disable_omitted``), while a declarative extra such as
    ``confirm = forms.CharField(required=True)`` has no stored value, so the bound form would fail
    its required validation on EVERY request while the schema still finalizes cleanly.

    It runs per mutation DECLARATION, not per built shape: the build cache's key leaves out the
    waiver, so a waiving mutation (one overriding ``get_form_kwargs`` / ``get_form``) that builds a
    narrowed shape FIRST must not suppress the guard for a later one
    (``forms/sets.py::_cached_build_form_input``).
    """
    dropped = sorted(
        name
        for name, field in _form_field_basis(form_class, form_fields).items()
        if name not in effective_field_names
        and form_field_required(field, column=(column := _model_column_for(form_class, name)))
        and (column is None or not partial)
    )
    if dropped:
        flavor, column_less, row = (
            (
                "DjangoModelFormMutation update",
                "column-less ",
                "the row holds no value for them, so ",
            )
            if partial
            else ("DjangoFormMutation create", "", "")
        )
        raise ConfigurationError(
            f"{flavor} input for {form_class.__name__} drops required {column_less}form "
            f"field(s) {dropped!r} via Meta.fields / Meta.exclude; {row}a bound form can "
            "never validate without them. Keep them in the input, or override get_form_kwargs "
            "/ get_form to supply them (which waives this guard).",
        )

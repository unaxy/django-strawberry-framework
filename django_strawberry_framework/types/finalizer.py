"""``finalize_django_types()`` - the once-only finalization gate for collected ``DjangoType`` classes.

``finalize_django_types()`` is the once-only build gate for the package's
``DjangoType`` registry. It runs four phases against every type collected
since the last ``registry.clear()`` and is the only place ``strawberry.type``
decoration touches a consumer-facing class:

- Phase 1 (failure-atomic): walk every unfinalized definition's
  ``field_map`` for relations still annotated ``PendingRelationAnnotation``
  and classify each as ``unresolved`` (no DjangoType registered for the
  target model) or ``resolved`` (target registered; rewrite the
  synthesized annotation via ``resolved_relation_annotation``).
  Any unresolved targets raise ``ConfigurationError`` BEFORE any class
  object is mutated, leaving every class intact for a re-call; the
  primary-ambiguity audit runs at the top of Phase 1.
- Phase 2: ``_attach_generated_resolvers`` installs the framework's auto
  relation and file-column resolvers across every not-yet-finalized type.
- Phase 2.5: ``apply_interfaces`` injects ``Meta.interfaces`` entries into
  ``cls.__bases__``; types that resolve to ``relay.Node`` (either via
  ``Meta.interfaces`` or direct inheritance) are gated against composite
  primary keys and receive the three ``resolve_*`` defaults Strawberry's Relay
  interface expects. ``_synthesize_relation_connections`` then attaches the
  ``<field>_connection`` siblings for eligible many-side relations per
  ``Meta.relation_shapes`` (spec-032 Decision 6). Phase 2.5 binds write declarations
  and then binds filtersets and ordersets (each family binds every owner,
  decorated or not, audits expanded sets, checks orphans, publishes inputs).
- Phase 3: ``strawberry.type(cls, name=..., description=...)`` decorates
  each type, refuses one publishing a field only the ``Meta`` of a type it
  extends generates, puts the root refetch route ahead of its ``is_type_of``
  (``route_is_type_of``) and sets ``definition.finalized = True``.

A successful call marks the registry finalized, and a subsequent call is a no-op.
After repairing a Phase 2, 2.5, or 3 failure in place, call
``finalize_django_types()`` again. The retry re-enters the stages and skips types
that completed decoration. Their sidecar sets are the exception: the retry clears
every set's binding first, so it binds, expands and publishes the sets of every type.
A retry keeps the relation targets Phase 1 bound: a type declared between the calls does
not become the target of a relation already bound. The retry is refused when a failed
decoration had already converted a type's class. Both cases need ``registry.clear()`` and
fresh classes.
"""

from __future__ import annotations

from dataclasses import MISSING, dataclass
from functools import partial
from typing import TYPE_CHECKING, Generic, TypeVar

import strawberry
from django.apps import apps
from django.db import models
from strawberry import relay
from strawberry.types.base import get_object_definition
from strawberry.types.field import StrawberryField
from strawberry.types.private import is_private
from strawberry.types.union import StrawberryUnion
from strawberry.utils.typing import is_classvar
from typing_extensions import Format, get_annotations

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.keyset import validate_cursor_field_columns
from django_strawberry_framework.optimizer import logger
from django_strawberry_framework.registry import iter_subsystem_clears, registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    class_namespace,
    is_class,
    is_dict,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.imports import loaded_attr
from django_strawberry_framework.utils.permissions import set_bound_definition
from django_strawberry_framework.utils.relations import (
    instance_accessor,
    is_model_class,
    root_key_column,
)
from django_strawberry_framework.utils.typing import object_result

from .base import (
    DEFAULT_RELATION_SHAPE,
    _validated_globalid_setting,
    annotates_node_id,
    has_guards,
    inherited_field,
    resolves_itself,
)
from .converters import resolved_relation_annotation
from .definition import DjangoTypeDefinition, _off_pk_id_attr, published_leaf
from .relations import PendingRelationAnnotation
from .relay import (
    MODEL_LABEL_STRATEGIES,
    _check_composite_pk_for_relay_node,
    _node_fields_declared,
    _node_id_slot,
    apply_interfaces,
    implements_relay_node,
    install_globalid_typename_resolver,
    install_relay_node_resolvers,
    route_is_type_of,
)
from .resolvers import _attach_generated_resolvers, _await_under_async_extensions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from django_strawberry_framework.filters.sets import FilterSet
    from django_strawberry_framework.orders.sets import OrderSet
    from django_strawberry_framework.utils.inputs import GeneratedInputArgumentsFactory

    from .base import DjangoType

# The sidecar family one phase-2.5 binding pass runs over: every hook in one
# ``_SidecarBindingSpec`` takes the same family's set classes.
_SetT = TypeVar("_SetT", bound="type[FilterSet | OrderSet]")


def _format_unresolved_targets_error(
    unresolved: list[tuple[type[models.Model], str, type[models.Model]]],
) -> str:
    """Return the canonical unresolved relation target error message.

    Each entry is ``(source_model, field_name, related_model)``.

    Sibling convention: ``_audit_primary_ambiguity`` below owns the canonical
    primary-ambiguity error string; ``types/base.py::_refuse_unknown_fields``
    owns the other consumer-surface ``Meta.fields`` / ``Meta.exclude`` /
    ``Meta.optimizer_hints`` error strings. If consumer-surface ``Meta.*`` keys
    are renamed or supplemented, update the formatters together.
    """
    lines = [
        f"  - {source_model.__name__}.{introspection.text(field_name)} -> "
        f"{related_model.__name__} (no registered DjangoType)"
        for source_model, field_name, related_model in unresolved
    ]
    body = "\n".join(lines)
    return (
        "Cannot finalize Django types: the following relation targets are unresolved.\n"
        f"{body}\n\n"
        "Declare a DjangoType for each unresolved target model, or exclude these "
        "relation fields via Meta.exclude / Meta.fields."
    )


def _audit_primary_ambiguity(multi_type_models: tuple[type[models.Model], ...]) -> None:
    """Reject models with multiple registered DjangoTypes and no declared primary.

    Walks the pre-materialized multi-type-model list (computed once a call in
    ``finalize_django_types`` from
    ``registry.py::TypeRegistry.models_with_multiple_types`` and shared with the
    two Phase-2.5 model-label checks); for each model whose
    ``registry.primary_for(...)`` is ``None``, collects the offending registered
    types via ``registry.types_for(model)``. Offenders are sorted by
    ``model.__name__``, and each model's types are listed in registration order.
    If the offender list is non-empty, raises ``ConfigurationError``
    with the canonical message, whose fix sentence (``Declare Meta.primary =
    True...``) is the actionable guidance the audit's tests pin
    (spec-018-meta_primary-0_0_6.md #"with the fix sentence").

    Runs at the top of Phase 1, at most once a call and never after the first
    that succeeds (the pre-resolution placement keeps Phase 1 failure-atomic);
    the multi-type-model tuple is materialized once a call in
    ``finalize_django_types`` and passed to all three checks.
    """
    offenders: list[tuple[type[models.Model], tuple[type[DjangoType], ...]]] = [
        (model, registry.types_for(model))
        for model in multi_type_models
        if registry.primary_for(model) is None
    ]
    if not offenders:
        return
    offenders.sort(key=lambda entry: entry[0].__name__)
    body = "\n".join(
        f"  {model.__name__}: {', '.join(t.__name__ for t in types)}" for model, types in offenders
    )
    raise ConfigurationError(
        "Models with multiple registered DjangoType subclasses and no primary:\n"
        f"{body}\n\n"
        "Declare Meta.primary = True on exactly one of the registered "
        "DjangoType subclasses.",
    )


def _field_surface_names(type_cls: type[object], *, pending_bases: bool = True) -> frozenset[str]:
    """Return the Python names of the settled pre-decoration field surface.

    Finalization changes the surface before ``strawberry.type`` freezes it
    (Relay pk suppression, connection list removal, interface injection), so
    model selection metadata cannot answer which fields are actually present.

    Build the surface from the same sources Strawberry will collect: inherited
    decorated-base fields, the surface of a registered base this finalize has
    not decorated yet (Phase 3 decorates it first; ``pending_bases=False``
    leaves those out), current non-``ClassVar``
    annotations, and assigned ``StrawberryField`` objects. Only Python names
    are read here: the GraphQL name a field publishes is the executing schema's
    ``NameConverter``'s answer, and no schema exists at finalization, so a
    wire-name collision is refused at schema build
    (``schema.py::_refuse_field_name_collisions``).
    """
    names: set[str] = set()
    for base in type_cls.__mro__[1:]:
        # Own-namespace only: an undecorated base inheriting a decorated
        # interface would otherwise read as decorated with the interface's
        # definition (inherited ``__strawberry_definition__`` attribute).
        definition = (
            get_object_definition(base)
            if "__strawberry_definition__" in class_namespace(base)
            else None
        )
        if definition is not None:
            names.update(field.python_name for field in definition.fields)
        elif pending_bases and registry.get_definition(base) is not None:
            names.update(_field_surface_names(base))
    annotations: Mapping[str, object] = get_annotations(type_cls, format=Format.FORWARDREF)
    names.update(
        name for name, annotation in annotations.items() if not is_classvar(type_cls, annotation)
    )
    names.update(
        name
        for name, value in class_namespace(type_cls).items()
        if isinstance(value, StrawberryField)
    )
    return frozenset(names)


def _audit_field_surface(type_cls: type[DjangoType], definition: DjangoTypeDefinition) -> None:
    """Reject an empty GraphQL field surface on ``type_cls``.

    ``Meta.fields = ()`` (or a ``Meta.exclude`` that removes every column) with
    no consumer-authored field leaves a type with zero GraphQL fields, which
    Strawberry reports late as ``Type <X> must define one or more fields`` with
    no DjangoType context. ``_field_surface_names`` owns the settled
    pre-decoration surface: inherited interface fields, current annotations, and
    consumer-assigned ``StrawberryField``s.
    """
    if not _field_surface_names(type_cls):
        raise ConfigurationError(
            f"{definition.graphql_type_name}: DjangoType over "
            f"{definition.model.__name__} has no GraphQL fields. Meta.fields is empty "
            "(or Meta.exclude removes every column) and no field is consumer-authored; "
            "declare at least one field.",
        )


def _audit_interface_guards(type_cls: type[DjangoType], definition: DjangoTypeDefinition) -> None:
    """Reject a generated field over an interface field that has permissions or extensions.

    The generated annotation or resolver replaces the interface's field, and a
    relation's generated connection sits beside it: before strawberry-graphql
    0.342 the type publishes the value without the interface's guard and says
    nothing, and later releases raise or keep the guard by the field's kind.
    ``permission_classes`` are read as the extension Strawberry adds for them. A
    field the consumer authored on the type is Strawberry's own override.
    """
    generated = {field.name for field in definition.selected_fields}
    generated -= definition.consumer_authored_fields
    for base in type_cls.__mro__[1:]:
        base_definition = get_object_definition(base)
        for field in () if base_definition is None else base_definition.fields:
            if field.python_name in generated and field.extensions:
                raise ConfigurationError(
                    f"{type_cls.__name__}: Meta.fields selects {field.python_name!r}, which "
                    f"{base.__name__} declares with permission classes or extensions the "
                    "generated field would not run. Leave the name out of Meta.fields to publish "
                    "the interface's field, or assign it on the type with strawberry.field(...) "
                    "and the permission_classes / extensions it should have.",
                )


def _audit_base_class_fields(type_cls: type[DjangoType], definition: DjangoTypeDefinition) -> None:
    """Reject a generated field that drops the field a Python base class assigns to its name.

    Only the type's own class body overrides, so the generated field is the one published over
    a field assigned on a plain mixin, a ``Meta``-less ``DjangoType`` or a concrete parent type
    this call has still to decorate (``_audit_interface_guards`` reads the decorated ones). A
    relation or file column replaces it with a generated resolver, and any column replaces what
    a concrete parent publishes, whose decoration comes first: each raises when the base's
    field has permission classes or extensions, whatever the Strawberry version copies. Where
    no concrete parent publishes the column, ``dataclasses`` reads the base's field for the
    generated annotation: one with a default is published, guards included, and one without
    fails there with an ``AttributeError``, so it raises here.
    """
    for field in definition.selected_fields:
        name = field.name
        inherited = inherited_field(type_cls, name)
        if inherited is None or name in (
            definition.consumer_assigned_relation_fields | definition.relation_options.keys()
            if field.is_relation
            else definition.consumer_authored_fields
        ):
            continue
        base, declared = inherited
        replaced = field.is_relation or name in class_namespace(type_cls)
        if not replaced:
            if name not in type_cls.__annotations__:
                # A Relay type's suppressed primary-key column: nothing is generated.
                continue
            parents = type_cls.__mro__[1:]
            replaced = any(
                registry.get_definition(parent) is not None
                and (parent is base or name in parent.__annotations__)
                for parent in parents[: parents.index(base) + 1]
            )
        if has_guards(declared) if replaced else read_attr(declared, "default") is MISSING:
            raise ConfigurationError(
                f"{type_cls.__name__}: Meta.fields selects {name!r}, which {base.__name__} "
                "declares with strawberry.field(...). The generated field would not run that "
                "field's resolver, permission classes or extensions. Leave the name out of "
                "Meta.fields, or assign the field on the type itself with strawberry.field(...) "
                "and the permission_classes / extensions it should have.",
            )


def _audit_inherited_fields(own: DjangoTypeDefinition, published: list[StrawberryField]) -> None:
    """Reject a field a parent type generated from its model and ``own``'s type does not generate.

    Strawberry publishes on a type every field of the decorated types it extends, so a name the
    type's own ``Meta`` leaves out, a relation's other form or the key column a Relay type drops
    would be published on the parent's ``Meta`` alone, and nothing written on the type takes it
    away. ``StrawberryField.origin`` is the class whose declaration is published. A field the
    parent's class body, an interface or a ``Meta``-less base declares is there to be inherited;
    the base's is the very object the parent's column publishes.

    A name ``Meta.fields`` selects that the type itself marks ``strawberry.Private`` or
    ``ClassVar`` is refused too, a field written by hand included: Strawberry drops the type's
    declaration, never the inherited field. ``relay.NodeID`` is no such mark, though Strawberry
    drops it alike.
    """
    inherited: list[str] = []
    marked: list[str] = []
    unnamed: list[str] = []
    selectable = {field.name for field in own.model._meta.get_fields()}
    annotations: Mapping[str, object] = get_annotations(own.origin, format=Format.FORWARDREF)
    for field in published:
        mark = annotations.get(field.python_name)
        if (
            field.python_name in own.consumer_authored_fields
            and (is_private(mark) or is_classvar(own.origin, mark))
            and not annotates_node_id(own.origin, field.python_name)
        ):
            declared_by = require(read_attr(field, "origin"), is_class)
            marked.append(f"{declared_by.__name__}.{field.python_name}")
            continue
        parent = read_attr(read_attr(field, "origin"), "__django_strawberry_definition__", None)
        if not isinstance(parent, DjangoTypeDefinition) or parent is own:
            continue
        generated = {*parent.field_map, *parent.relation_connections}
        generated -= parent.consumer_authored_fields
        base = inherited_field(parent.origin, field.python_name)
        if field.python_name not in generated or (base is not None and base[1] is field):
            continue
        if field.python_name not in own.consumer_authored_fields:
            inherited.append(f"{parent.origin.__name__}.{field.python_name}")
            # What ``Meta.fields`` selects to generate the field, unless ``own`` cannot.
            selected = parent.relation_connections.get(field.python_name)
            if (selected or field.python_name) not in selectable or (
                selected in own.consumer_authored_fields
            ):
                unnamed.append(field.python_name)
    name = own.origin.__name__
    if marked:
        raise ConfigurationError(
            f"{name} marks strawberry.Private or ClassVar fields that a type it extends "
            f"publishes: {', '.join(sorted(marked))}. Strawberry would publish them on {name} "
            "all the same. Remove the annotation, or move what the types share to a Meta-less "
            "DjangoType base and extend that.",
        )
    if inherited:
        remedy = (
            f"Meta.fields on {name} cannot generate {', '.join(sorted(unnamed))}: move"
            if unnamed
            else f"Name each in Meta.fields on {name}, with that type's Meta.interfaces and "
            "Meta.relation_shapes form, or move"
        )
        raise ConfigurationError(
            f"{name} would publish fields that only the Meta of a type it extends generates: "
            f"{', '.join(sorted(inherited))}. {remedy} what the types share to a Meta-less "
            "DjangoType base and extend that.",
        )


def _audit_unselected_relations(
    own: DjangoTypeDefinition,
    published: list[StrawberryField],
) -> None:
    """Reject a relation of ``own``'s model that is published with nothing but the attribute read.

    A selected relation has the generated resolver, which runs the target type's ``get_queryset``
    and which the optimizer plans. A name ``Meta.fields`` leaves out that the type annotates, or
    takes from an interface or a base, has none: Strawberry reads the row's attribute, so a row
    the hook hides is served. An inherited field with permission classes or extensions stays, as
    ``_audit_interface_guards`` and ``_audit_base_class_fields`` tell the consumer to leave it
    out: its guard is the consumer's own answer. A quoted ``strawberry.Private`` is still among
    the fields here; Strawberry drops it when it builds the schema.
    """
    relations = {
        instance_accessor(field): field.name
        for field in own.model._meta.get_fields()
        if field.is_relation
    }
    # A reverse key's query name reads nothing off a row, unless the model has its own answer.
    relations.update(
        {
            name: name
            for name, meta in own.field_map.items()
            if meta.is_relation and not hasattr(own.model, name)
        },
    )
    unread = sorted(
        field.python_name
        for field in published
        if field.python_name in relations
        and not resolves_itself(field)
        and (read_attr(field, "origin") is own.origin or not has_guards(field))
        and not is_private(field.type)
    )
    listed = [name for name in unread if relations[name] == name and name in own.field_map]
    if listed:
        raise ConfigurationError(
            f"{own.origin.__name__} publishes the list form of {', '.join(listed)}, which only a "
            "base or an interface declares: a Relay type generates a connection in its place. "
            'Set Meta.relation_shapes to "both" or "list" for each.',
        )
    if unread:
        renamed = ", ".join(
            f"{name} as {relations[name]}" for name in unread if relations[name] != name
        )
        declared = f", declaring {renamed}" if renamed else ""
        raise ConfigurationError(
            f"{own.origin.__name__} publishes relations of {own.model.__name__} that Meta.fields "
            f"leaves out and no resolver answers: {', '.join(unread)}. Their rows would skip the "
            f"target type's get_queryset and the optimizer. Name each in Meta.fields{declared}, "
            "or give the field a resolver.",
        )


def _audit_annotated_relations(own: DjangoTypeDefinition) -> None:
    """Reject a relation whose rows its annotation publishes past a type's own hook.

    The resolver and the optimizer scope a relation with one type's ``get_queryset``
    (``DjangoTypeDefinition.published_relation_target``). A member of a union or an interface, or
    a type over a multi-table parent or child, can answer a row another type's hook scoped, so a
    row its own hook hides would be served. A ``GenericForeignKey``, whose rows have no one model, is
    asked row by row (``types/resolvers.py::_row_published_as``).
    """
    published = get_object_definition(own.origin, strict=True)
    for name in sorted(own.consumer_annotated_relation_fields):
        relation, field = own.field_map[name], published.get_field(name)
        model = relation.related_model
        if model is None or field is None or relation.consumer_assigned:
            continue
        asked = own.published_relation_target(name)
        leaf = published_leaf(field.type)
        members = _published_members(leaf)
        listed = members if isinstance(leaf, StrawberryUnion) else []
        skipped = {
            member.origin.__name__
            for member in members
            if member is not asked
            and member.has_custom_get_queryset
            and _answers_a_row(member, model, asked, listed)
        }
        if skipped:
            raise ConfigurationError(
                f"{own.origin.__name__}.{name} would publish rows of "
                f"{model.__name__} past the get_queryset of {', '.join(sorted(skipped))}: a "
                f"relation is scoped by the hook of one type over {model.__name__}. Annotate one "
                f"DjangoType over {model.__name__}, or give the field a resolver that calls each "
                "hook itself.",
            )


def _published_members(leaf: object) -> list[DjangoTypeDefinition]:
    """Return the ``DjangoType``s a field's leaf type publishes; none of another type."""
    if isinstance(leaf, StrawberryUnion):
        return [each for named in leaf.types for each in _published_members(published_leaf(named))]
    definition = get_object_definition(leaf)
    if is_class(leaf) and definition is not None and definition.is_interface:
        return [each for origin, each in registry.iter_definitions() if issubclass(origin, leaf)]
    member = registry.get_definition(leaf)
    return [] if member is None else [member]


def _answers_a_row(
    member: DjangoTypeDefinition,
    model: type[models.Model],
    asked: DjangoTypeDefinition | None,
    listed: list[DjangoTypeDefinition],
) -> bool:
    """Return whether a row of a relation to ``model`` can be published as ``member``.

    A row ``asked``'s hook scoped is read as ``model``'s own instance. With no hook to run, the
    relation can hold the instance it was reached back from, of any installed model below the
    concrete one, as Django's own descriptors accept. Among the ``listed`` members of a union the
    one over the nearest model answers (``types/relay.py::_nearer_type_accepts``); an
    interface's depend on the schema, so none is listed. A consumer's own ``is_type_of`` can
    take any row of the table, or turn one away.
    """

    def judges_itself(each: DjangoTypeDefinition) -> bool:
        return read_attr(each.origin.is_type_of, "__module__") != route_is_type_of.__module__

    concrete = require(model._meta.concrete_model, is_model_class)
    if judges_itself(member) and member.model._meta.concrete_model is concrete:
        return True
    held = [model]
    if asked is None or not asked.has_custom_get_queryset:
        held += [each for each in apps.get_models() if issubclass(each, concrete)]
    nearest = {each.model for each in listed if not judges_itself(each)}
    return any(
        issubclass(row, member.model)
        and (
            judges_itself(member)
            or nearest.isdisjoint(row.__mro__[: row.__mro__.index(member.model)])
        )
        for row in held
    )


def _model_label_emitters(model: type[models.Model]) -> list[type[DjangoType]]:
    """Return ``model``'s types whose recorded strategy emits model-label IDs, as registered."""
    return [
        type_cls
        for type_cls in registry.types_for(model)
        if _definition_or_raise(type_cls).effective_globalid_strategy in MODEL_LABEL_STRATEGIES
    ]


def _model_label_id_slot(type_cls: type[DjangoType]) -> tuple[str, object]:
    """Return the id attribute of ``type_cls`` and its column, the name again where it has none.

    One column has several spellings: a relation's name and ``attname``, and on a multi-table
    child each ancestor's ``id`` or parent link (``root_key_column``). Read past the memo: after
    a refusal the ``NodeID`` may change before the rerun.
    """
    id_attr, field = _node_id_slot.__wrapped__(type_cls)
    return id_attr, root_key_column(field) if isinstance(field, models.Field) else id_attr


def _audit_model_label_routing(multi_type_models: tuple[type[models.Model], ...]) -> None:
    """Reject multi-type models whose primary cannot decode emitted model-label IDs.

    The model-label-routing invariant (spec-031 Decision 8): for any multi-type
    model, if any registered type's effective strategy emits model-label IDs
    (``model`` / ``type+model``), the model's primary's effective strategy must
    also accept model-label decode (``model`` / ``type+model``). A model-label ID
    routes through ``registry.get(model)`` (the primary), so a primary that
    cannot decode it would reject IDs a secondary emitted. Each emitter's ids must
    also carry the column the primary's do (``_model_label_id_slot``): the primary
    looks the value up in its own column, where another column's value names another row.

    Iterates the pre-materialized multi-type-model list shared with the
    Phase-1 audit: single-type models trivially satisfy the invariant, and
    multi-type models already have a primary (Phase 1), so ``primary_for`` is
    safe. Offenders sorted by ``model.__name__``, each named with its first
    emitting type in registration order; sharing the tuple keeps
    ``models_with_multiple_types()`` invoked only once a call.

    Runs in Phase 2.5 AFTER every Relay type's ``effective_globalid_strategy`` is
    recorded and BEFORE Phase 3, so a raise sets no type's ``finalized`` flag.
    A re-run skips each type whose strategy is recorded (the re-entrancy guard
    in ``install_globalid_typename_resolver``) and audits again.
    """
    offenders: list[tuple[type[models.Model], type[DjangoType], str | None]] = []
    for model in multi_type_models:
        emitters = _model_label_emitters(model)
        if not emitters:
            continue
        # ``_audit_primary_ambiguity`` already rejected every multi-type model
        # without a declared primary; a ``None`` primary has no definition either.
        primary = _definition_or_raise(registry.primary_for(model))
        primary_strategy = primary.effective_globalid_strategy
        if primary_strategy not in MODEL_LABEL_STRATEGIES:
            offenders.append((model, emitters[0], primary_strategy))
            continue
        read_as, column = _model_label_id_slot(primary.origin)
        for emitter in emitters:
            carried, emitted_column = _model_label_id_slot(emitter)
            if emitted_column != column:
                raise ConfigurationError(
                    f"{emitter.__name__} emits model-label GlobalIDs carrying {carried!r}, but "
                    f"{model.__name__}'s primary type {primary.origin.__name__} decodes them as "
                    f"{read_as!r}, so an id could name another row. Set "
                    f'globalid_strategy = "type" on {emitter.__name__}.Meta, or declare the same '
                    "relay.NodeID on both types.",
                )
    if not offenders:
        return
    offenders.sort(key=lambda entry: entry[0].__name__)
    body = "\n".join(
        f"  {model.__name__}: {emitter.__name__} emits model-label GlobalIDs but the "
        f"primary's strategy is {primary_strategy!r}"
        for model, emitter, primary_strategy in offenders
    )
    # A recorded string strategy can be re-declared to a model-label-decodable one; a
    # ``None`` primary is not Relay-Node-shaped, so ``Meta.globalid_strategy`` (refused on a
    # non-Relay type) is no fix for it. Both fixes offer the ``type`` strategy for the emitter.
    fixes: list[str] = []
    if any(strategy is not None for _model, _emitter, strategy in offenders):
        fixes.append(
            "Set the primary's Meta.globalid_strategy to 'model' or 'type+model' so the "
            "model-label IDs route correctly, or move the emitting type(s) to the 'type' "
            "strategy so their IDs stay type-scoped.",
        )
    if any(strategy is None for _model, _emitter, strategy in offenders):
        fixes.append(
            "A primary whose strategy is None is not Relay-Node-shaped, so it cannot "
            "declare Meta.globalid_strategy; make the primary Relay-Node-shaped (or "
            "re-declare Meta.primary on a Relay-Node-shaped type), or move the emitting "
            "type(s) to the 'type' strategy so their IDs stay type-scoped.",
        )
    raise ConfigurationError(
        "Models whose registered DjangoTypes emit model-label GlobalIDs but whose "
        "primary cannot decode them:\n"
        f"{body}\n\n"
        f"{' '.join(fixes)}",
    )


def _definition_or_raise(type_cls: object) -> DjangoTypeDefinition:
    """Return the definition ``DjangoType.__init_subclass__`` registered with ``type_cls``."""
    return require_instance(registry.get_definition(type_cls), DjangoTypeDefinition)


def _warn_model_label_secondary_collapse(
    multi_type_models: tuple[type[models.Model], ...],
) -> None:
    """Warn when a secondary type's model-label GlobalIDs collapse onto the primary.

    A model-label payload decodes through the primary, so a non-primary type
    emitting model-label IDs refetches AS the primary, its identity and
    ``get_queryset`` scope collapsing into the primary's. Legal by design
    (spec-031 Decision 8), but the likeliest accidental config under the
    ``model`` default; the ``type`` strategy keeps identities disjoint.

    The hard-error sibling ``_audit_model_label_routing`` has already rejected
    the inverse. This pass runs right after it over the same tuple and only
    warns, pointing at the per-type ``type`` opt-out.
    """
    for model in multi_type_models:
        primary = registry.primary_for(model)
        secondaries = [
            emitter for emitter in _model_label_emitters(model) if emitter is not primary
        ]
        if not secondaries:
            continue
        secondary_names = ", ".join(sorted(type_cls.__name__ for type_cls in secondaries))
        logger.warning(
            "GlobalID identity collapse on model %s: %s emit model-anchored GlobalIDs "
            "that decode to the primary type %s, so node(id:)/nodes(ids:) refetch them as %s "
            "and their distinct identity / get_queryset scope is lost. Set "
            'Meta.globalid_strategy = "type" on the secondary type(s) for disjoint identity '
            "scopes (spec-031 Decision 8).",
            model._meta.label_lower,
            secondary_names,
            introspection.name(primary),
            introspection.name(primary),
        )


# Re-entrancy marker stamped on every synthesized relation-connection field
# object at attach time. A partial-finalize rerun (the module's documented
# recovery contract) re-enters ``_synthesize_relation_connections``; the
# marker lets the rerun recognize its own prior attachment instead of
# misreading it as a name collision.
_SYNTHESIZED_RELATION_CONNECTION_MARKER = "_dst_synthesized_relation_connection"
_MISSING_CLASS_MEMBER = object()


def _suppress_relation_list_form(type_cls: type[DjangoType], name: str) -> None:
    """Remove a relation's generated list annotation + Phase-2 resolver (tolerant).

    The ``shape == "connection"`` path drops the generated ``list[T]`` form so
    the SDL carries only the connection sibling. Removals are tolerant of
    already-absent entries: a partial-finalize rerun (the module's recovery
    contract) may re-enter synthesis with the field already suppressed, and
    must not ``KeyError`` / ``AttributeError`` on the second pass.
    """
    _ = type_cls.__annotations__.pop(name, None)
    if name in class_namespace(type_cls):
        delattr(type_cls, name)


def _register_relation_connection_teardown(
    type_cls: type[DjangoType],
    definition: DjangoTypeDefinition,
    *,
    generated: str,
    field_obj: StrawberryField,
    relation_name: str,
    shape: str,
    list_annotation: object,
    list_resolver: object,
) -> None:
    """Register the exact inverse of one synthesized relation connection.

    ``strawberry.type`` replaces an assigned ``StrawberryField`` class
    attribute with its wrapped resolver function. The teardown therefore
    recognizes exactly those two framework-owned identities and leaves any
    later same-named consumer replacement untouched.

    A ``"connection"`` shape also suppresses the generated list annotation
    and resolver. Those values are restored only when their slots remain
    absent, and no other annotation is written, so registry teardown cannot
    overwrite consumer changes made after finalization. This is class hygiene
    for the test-only fresh-registry lifecycle, not a general unfinalizer for
    Strawberry-decorated classes.
    """
    # The synthesized connection field is always built around a resolver.
    generated_resolver = read_attr(read_attr(field_obj, "base_resolver"), "wrapped_func")

    def teardown() -> None:
        current = class_namespace(type_cls).get(generated, _MISSING_CLASS_MEMBER)
        if current is field_obj or current is generated_resolver:
            delattr(type_cls, generated)

        _ = definition.relation_connections.pop(generated, None)
        # The class's own annotations dict as it stands now, read through the
        # descriptor: Phase 3 (``strawberry.type``) can replace the dict the
        # synthesis read, and Python 3.14 (PEP 649) keeps it outside the class
        # ``__dict__``. ``inspect.get_annotations`` returns a copy instead.
        annotations = require(type_cls.__annotations__, is_dict)
        _ = annotations.pop(generated, None)

        if shape != "connection":
            return
        _ = annotations.setdefault(relation_name, list_annotation)
        if (
            relation_name not in class_namespace(type_cls)
            and list_resolver is not _MISSING_CLASS_MEMBER
        ):
            setattr(type_cls, relation_name, list_resolver)

    registry.register_type_teardown(teardown)


def _unfinalized_definitions() -> Iterator[tuple[type[DjangoType], DjangoTypeDefinition]]:
    """Yield each registered ``(type, definition)`` that ``strawberry.type`` has not decorated."""
    for type_cls, definition in registry.iter_definitions():
        if not definition.finalized:
            yield type_cls, definition


def _synthesize_relation_connections() -> None:
    """Synthesize ``<field>_connection`` siblings for eligible many-side relations.

    The Phase-2.5 relation-as-Connection step (spec-032 Decisions 6/7): for
    every not-yet-finalized Relay-Node-shaped type, each selected many-side
    relation (reverse FK, forward / reverse M2M, ``GenericRelation`` -
    ``FieldMeta.is_many_side``,
    the same classifier the generated list resolvers key on) whose target type
    is also Relay-Node-shaped gets a ``<field>_connection`` sibling (rendered
    ``<field>Connection`` by Strawberry's camel-casing) per the resolved shape
    from ``definition.relation_shapes`` (absent keys default to
    ``DEFAULT_RELATION_SHAPE``):

    - ``"connection"`` (default, spec-047 Decision 5) - add the sibling; remove
      the generated list annotation and the Phase-2 list resolver before Phase 3
      freezes the annotation set, so the SDL never carries the list form.
    - ``"both"`` - keep the generated ``list[T]`` field AND add the connection
      sibling. An explicit opt-in: a list sibling beside a
      connection is a bypass of the connection's page cap, so it is a shape a
      schema author asks for rather than one they receive.
    - ``"list"`` - synthesize nothing.

    The synthesized field reuses the spec-030 machinery wholesale:
    ``_connection_type_for`` (per-target connection class + ``totalCount``
    opt-in), ``_build_relation_connection_resolver`` (the relation-manager-
    seeded pipeline) and ``_connection_arguments`` (the target's ``filter:`` /
    ``order_by:`` arguments).

    A non-Node target degrades silently to list-only under the implicit
    default (existing valid schemas keep building) but raises
    ``ConfigurationError`` on an explicit ``"connection"`` / ``"both"``
    request (Decision 6's fail-loud-on-explicit split). Consumer-authored
    relations are skipped under the implicit default - an explicit key
    already raised at type creation (Decision 7).

    A relation that gets a connection may not carry ``OptimizerHint.prefetch(...)``:
    the window reads no prefetch hint, and leaving the hint out would serve the rows it
    filters away (spec-033 Decision 6).

    Collision guard: the generated name is checked against every existing
    Python field name and any plain attribute the class has or inherits
    (attaching it would overwrite that attribute), and against a field with
    permission classes or extensions a Python base class assigns, whose guards
    the connection would not run. A base's field without them is replaced. The
    GraphQL name it publishes is the executing schema's ``NameConverter``'s
    answer, which does not exist at finalization time, so a wire-name collision
    with another field is refused per schema at ``DjangoSchema`` build
    (``schema.py::_refuse_field_name_collisions``).

    Strictness (spec-033 Decision 8): the synthesized resolver consults the
    optimizer sentinels before its per-parent fallback pipeline
    (``connection.py::_build_relation_connection_resolver``).
    """
    # Function-local plain imports: cycle-safe cross-module reads (the
    # ``_node_fields_declared`` precedent in ``finalize_django_types``). A
    # contract step must never be silently skipped, so deliberately no
    # try/except here.
    from django_strawberry_framework.connection import (  # noqa: PLC0415 - import cycle
        _build_relation_connection_resolver,
        _connection_arguments,
        _connection_type_for,
    )

    for type_cls, definition in _unfinalized_definitions():
        if not implements_relay_node(type_cls):
            continue
        shapes = definition.relation_shapes
        for field in definition.selected_fields:
            name = field.name
            if not definition.field_map[name].is_many_side:
                continue
            if name in definition.consumer_authored_fields:
                # Implicit-default skip only (the shipped override contract
                # outranks the upgrade); an explicit relation_shapes key
                # naming a consumer-authored relation already raised at type
                # creation (Decision 7).
                continue
            # A many-side relation always names its related model class.
            related_model = require(field.related_model, is_model_class)
            target_type = registry.get(related_model)
            if target_type is None or not implements_relay_node(target_type):
                if shapes.get(name) in ("connection", "both"):
                    target_label = (
                        target_type.__name__ if target_type is not None else related_model.__name__
                    )
                    raise ConfigurationError(
                        f"{type_cls.__name__}.Meta.relation_shapes["
                        f"{name!r}] explicitly "
                        f"requests a connection, but the relation's target type "
                        f"{target_label} is not Relay-Node-shaped. Add `relay.Node` to the "
                        f"target's `Meta.interfaces`, or narrow the entry to "
                        f'relation_shapes = {{"{name}": "list"}} / drop it.',
                    )
                # The implicit default degrades silently to list-only
                # (Decision 6): a connection of non-Node types has no Relay
                # identity, and existing valid schemas must keep building.
                continue
            shape = shapes.get(name, DEFAULT_RELATION_SHAPE)
            if shape == "list":
                continue
            hint = definition.optimizer_hints.get(name)
            if hint is not None and hint.prefetch_obj is not None:
                raise ConfigurationError(
                    f"OptimizerHint.prefetch(obj) on {type_cls.__name__}.{name}: the relation "
                    f"publishes the connection {name}_connection, which reads no prefetch hint. "
                    f'Publish the list alone with relation_shapes = {{"{name}": "list"}}, or '
                    "drop the hint.",
                )
            # ONE definition read for the whole synthesized field, taken from
            # the REGISTRY rather than from the target class: the connection
            # class this field publishes, the sidecar arguments it
            # publishes, and the model its pipeline seeds and seals against all
            # come from that one object, and the target class is never asked.
            target_definition = _definition_or_raise(target_type)
            generated = f"{name}_connection"
            attached = class_namespace(type_cls).get(generated)
            if read_attr(attached, _SYNTHESIZED_RELATION_CONNECTION_MARKER, False):
                # Attached by a prior partial finalize. A rerun's Phase 2
                # re-attaches the generated list resolver for this relation, so
                # for a ``"connection"`` shape the list form must be removed
                # AGAIN here - without this the rerun would skip on the marker
                # and leave a reattached, now-unannotated ``items`` resolver
                # that breaks Phase 3. Then skip rather
                # than misread our own field as a collision.
                if shape == "connection":
                    _suppress_relation_list_form(type_cls, name)
                # Re-record the walker-readable slot on rerun: a fresh
                # partial-finalize pass may have lost the definition slot, so
                # the early-``continue`` must not skip the write the
                # first-attach branch performs below (spec-033 Decision 3,
                # re-entrancy path). ``registry.clear()`` removes this field
                # through its registered identity-safe teardown instead.
                definition.relation_connections[generated] = name
                continue
            inherited = inherited_field(type_cls, generated)
            owner = (
                f" on {inherited[0].__name__}"
                if inherited is not None and has_guards(inherited[1])
                else ""
            )
            # The nearest base that stores the name decides: its unguarded field (a parent
            # type's generated connection included) or its ``None`` gives way.
            stored = any(generated in class_namespace(base) for base in type_cls.__mro__[1:])
            if (
                owner
                or generated in class_namespace(type_cls)
                or (inherited is None and read_attr(type_cls, generated, None) is not None)
                or generated in _field_surface_names(type_cls, pending_bases=not stored)
            ):
                raise ConfigurationError(
                    f"{type_cls.__name__}: the synthesized relation connection "
                    f"{generated!r} collides with the existing field of that "
                    f"name{owner}. Rename the colliding attribute, "
                    f'or opt out with relation_shapes = {{"{name}": "list"}}.',
                )
            # Phase 1 annotated every selected relation the consumer left alone.
            list_annotation = type_cls.__annotations__[name]
            list_resolver = class_namespace(type_cls).get(name, _MISSING_CLASS_MEMBER)
            # Strawberry types the resolver-form ``relay.connection`` ``-> Any``; it builds the
            # connection's ``StrawberryField``.
            connection_field = object_result(
                relay.connection,
                _connection_type_for(target_definition),
                # The resolver reads rows off the instance, so it gets the
                # ACCESSOR (``get_accessor_name()``); ``name`` (the related
                # query name) stays the GraphQL vocabulary for the generated
                # field name and the collision guard. The two diverge for a
                # reverse relation without ``related_name``.
                resolver=_build_relation_connection_resolver(
                    instance_accessor(field),
                    # The relation FIELD NAME (``name``) - the key the walker
                    # builds the window ``to_attr`` ``_dst_<field>_connection``
                    # from (Decision 4) and the resolver's fast-path probe
                    # (Decision 5). It DIVERGES from the accessor for a reverse
                    # relation without ``related_name`` (field ``book`` vs
                    # accessor ``book_set``), so the resolver needs both: the
                    # accessor to read rows, the field name to probe the window.
                    name,
                    # The DECLARING type - the ``parent_type`` the walker keyed
                    # the planned connection's ``resolver_key`` under
                    # (spec-033 Decision 8): the iterated ``type_cls``, not
                    # ``registry.get(model)``, since the walker plans a secondary
                    # type's connection under that type (spec-033 Decision 3).
                    type_cls,
                    # The target's ONE definition, resolved above - the
                    # resolver never re-reads it off the class.
                    target_definition,
                ),
            )
            field_obj = require_instance(connection_field, StrawberryField)
            field_obj.arguments = _connection_arguments(target_definition)
            setattr(field_obj, _SYNTHESIZED_RELATION_CONNECTION_MARKER, True)
            setattr(type_cls, generated, field_obj)
            _register_relation_connection_teardown(
                type_cls,
                definition,
                generated=generated,
                field_obj=field_obj,
                relation_name=name,
                shape=shape,
                list_annotation=list_annotation,
                list_resolver=list_resolver,
            )
            # Record the walker-readable synthesis mapping on the declaring
            # definition (spec-033 Decision 3). This runs exactly when a sibling
            # is attached, so suppressed shapes ("list" / non-Node /
            # consumer-authored, which ``continue`` above before reaching here)
            # correctly record nothing. The walker reads this slot to recognize
            # and window-plan the nested connection (see ``types/definition.py``).
            definition.relation_connections[generated] = name
            if shape == "connection":
                # Remove the generated list form before Phase 3 freezes the
                # annotation set (spec-032 Edge cases): the Phase-1 resolved
                # relation annotation and the Phase-2 list resolver.
                _suppress_relation_list_form(type_cls, name)


def finalize_django_types() -> None:
    """Resolve pending relations, attach resolvers, and finalize collected types.

    Phase 1 is failure-atomic: the primary-ambiguity audit and the
    unresolved-target detection both complete before any class object is
    mutated. If ``_audit_primary_ambiguity`` or the unresolved-target check
    raises ``ConfigurationError``, every collected class is left intact, its
    pending sentinels included, for a re-call.

    Phase 2 attaches generated resolvers; Phase 2.5 applies interfaces and
    Relay defaults, synthesizes relation connections, binds writes and
    sidecars, and audits the field surface; Phase 3 decorates each remaining
    type. After repairing a Phase 2, 2.5, or 3 failure in place, call again:
    decorated types are skipped, but their sidecar sets are re-bound, expanded
    and published (the pre-bind reset cleared every binding first). The
    registry is marked finalized only after every type completes decoration;
    use ``registry.clear()`` and fresh classes when the declaration cannot be
    repaired in place, or when the repair is a new type for a relation Phase 1
    already bound (the relation keeps its first target). A type whose failed
    decoration had already converted its class is refused with that remedy. A
    call on a finalized registry is a no-op.
    """
    if registry.is_finalized():
        return

    # Strawberry's decoration first runs ``dataclasses.dataclass``, which deletes the class's
    # resolver-backed fields, and restores them only when it succeeds: decorating the class
    # again would publish it without those fields or their resolvers.
    for type_cls, _definition in _unfinalized_definitions():
        if "__dataclass_fields__" in vars(type_cls):
            raise ConfigurationError(
                f"An earlier finalize_django_types() call failed while decorating "
                f"{type_cls.__name__}, after converting its class, so it cannot be decorated "
                "again. Fix the declaration, then call registry.clear() and declare the types "
                "again.",
            )

    # Materialize the multi-type-model walk ONCE per finalize. The Phase-1
    # ambiguity audit and the two Phase-2.5 model-label checks consume this same
    # tuple, so ``registry.models_with_multiple_types()`` - a one-shot lazy
    # generator (registry.py) - is invoked once a call rather than
    # once per check. This is a pure read; computing it before
    # ``_audit_primary_ambiguity`` does not disturb Phase 1's failure-atomic
    # contract.
    multi_type_models = tuple(registry.models_with_multiple_types())

    # Read and validate ``RELAY_GLOBALID_STRATEGY`` ONCE a call, before the Relay
    # loop, rather than once per defaulted type; the first valid value is the
    # snapshot a retry keeps (spec-031 GlobalID setting snapshot). Computed
    # UNCONDITIONALLY: an explicitly configured invalid value
    # must raise even with zero Relay types, or with every Relay type overriding
    # via Meta.globalid_strategy / a resolve_typename override - cases where the
    # resolver would otherwise never read the setting. It may raise before any
    # class is mutated, and recording it writes the registry alone, so it does not
    # disturb Phase 1's failure-atomic contract. The cache boundary is the registry
    # lifecycle:
    # ``registry.clear()`` resets the snapshot, so ``override_settings`` +
    # ``registry.clear()`` + rebuild flips the strategy.
    current_globalid_setting = _validated_globalid_setting()
    if registry._globalid_setting_snapshot is ...:
        registry._globalid_setting_snapshot = current_globalid_setting

    _audit_primary_ambiguity(multi_type_models)

    # A relation is pending while its annotation is the sentinel ``_build_annotations``
    # installed; the rewrite below ends that, so a rerun never resolves it twice.
    unresolved: list[tuple[type[models.Model], str, type[models.Model]]] = []
    resolved: list[tuple[type[DjangoType], str, object]] = []
    for type_cls, definition in _unfinalized_definitions():
        for name, field_meta in definition.field_map.items():
            related_model = field_meta.related_model
            if related_model is None or (
                type_cls.__annotations__.get(name) is not PendingRelationAnnotation
            ):
                continue
            target_type = registry.get(related_model)
            if target_type is None:
                unresolved.append((definition.model, name, related_model))
            else:
                annotation = resolved_relation_annotation(field_meta, target_type)
                resolved.append((type_cls, name, annotation))

    if unresolved:
        raise ConfigurationError(_format_unresolved_targets_error(unresolved))

    for type_cls, name, annotation in resolved:
        type_cls.__annotations__[name] = annotation

    # Phase 2 runs BEFORE Phase 2.5; interface base injection cannot
    # supersede framework resolvers attached here. No Strawberry interface
    # currently exposes a same-named ``resolve_<field>`` default for an
    # auto-mapped Django relation, so this is a latent ordering risk, not a
    # live bug. If a future Strawberry interface introduces such a default,
    # swap the loop ordering and pin the consumer-interface-wins behavior in
    # tests.
    # File/image columns get their generated parent resolver in the SAME call;
    # they are scalar object wrappers and do not interact with relay.Node defaults.
    for type_cls, definition in _unfinalized_definitions():
        _attach_generated_resolvers(type_cls, definition)

    for type_cls, definition in _unfinalized_definitions():
        # ``apply_interfaces`` is the only step that depends on a non-empty
        # ``Meta.interfaces`` tuple. The Relay-node gate and resolver injection
        # are keyed off the resolved MRO (``implements_relay_node``) so they
        # also catch consumers who wrote ``class Foo(DjangoType, relay.Node)``
        # directly without ``Meta.interfaces``.
        if definition.interfaces:
            apply_interfaces(type_cls, definition)
        if implements_relay_node(type_cls):
            _check_composite_pk_for_relay_node(type_cls)
            install_relay_node_resolvers(type_cls)
            install_globalid_typename_resolver(
                type_cls,
                definition,
                registry._globalid_setting_snapshot,
            )
        # Keyset-cursor column contract (the spec-030 ``## Keyset cursors``
        # finalization half): every ``Meta.cursor_field`` entry must be a
        # local concrete non-nullable column and the terminal entry a
        # unique total-order anchor. Runs in this Phase-2.5 window so a
        # violation raises before Phase 3 flips ``finalized`` (pure
        # validation - idempotent under the partial-finalize rerun).
        validate_cursor_field_columns(type_cls.__name__, definition.model, definition.cursor_field)

    # No-Node-types check (spec-032 Decision 8): a declared ``DjangoNodeField()``
    # / ``DjangoNodesField()`` on a registry with NO Relay-Node-shaped types is
    # a schema-shape error and must fail at build time, not on first traffic.
    # The check lives at finalization (not field construction) because the
    # factories run at class-body time, typically before any DjangoType
    # imports - only the finalizer sees the settled registry.
    if _node_fields_declared and not any(
        implements_relay_node(type_cls) for type_cls, _ in registry.iter_definitions()
    ):
        raise ConfigurationError("node lookup configured but no Node types registered.")

    # Relation-as-Connection synthesis (spec-032 Decision 6): after
    # ``install_globalid_typename_resolver``, before Phase 3 freezes the
    # annotation set - and before ``filterset_binder`` / ``orderset_binder``,
    # so the sidecar registrations made by ``_connection_arguments`` are
    # orphan-validated and materialized in the same finalize.
    _synthesize_relation_connections()

    # Runs after the Relay loop has recorded EVERY type's
    # ``effective_globalid_strategy`` (so it reads complete data) and before
    # Phase 3 flips ``finalized`` - after a raise here a rerun visits every type
    # this call did and audits again (spec-031 Decision 8/10).
    # Reuses the multi-type-model tuple materialized at the top of this finalize.
    _audit_model_label_routing(multi_type_models)
    # Legal-but-silent sibling of the audit above: a non-primary type that also
    # emits model-label IDs collapses its identity onto the primary at decode
    # time. Warn (do not raise) and point at the ``type`` opt-out.
    _warn_model_label_secondary_collapse(multi_type_models)

    # Bind model-backed writes in Phase 2.5 before Strawberry decorates the types
    # (spec-036 Decision 12). Model inputs publish in ``mutations.inputs``. ModelForm
    # and plain-form inputs publish in ``forms.inputs``. Serializer inputs publish in
    # ``rest_framework.inputs``. The model-backed and plain-form payloads publish in
    # ``mutations.inputs``.
    #
    # Run the registered generated-state resets once before the bind sequence. The
    # phase filter selects the emit ledgers and per-pass state, including the
    # model, form and serializer shape-build caches the write binds read. The binders
    # share namespace ledgers across the sequence, so the reset precedes them all.
    # A retry replaces the parked module globals as it republishes generated types.
    # Declaration registries survive the reset.
    from django_strawberry_framework.mutations.sets import bind_mutations  # noqa: PLC0415 - import cycle

    for clear in iter_subsystem_clears(before_bind=True):
        clear()
    # Bind auth declarations in the pinned phase-2.5 slot (spec-040 Decision 9):
    # AFTER the pre-bind emit-ledger reset above (the auth DECLARATION ledger is
    # not a pre-bind row, so the reset never touches it) and BEFORE
    # ``bind_mutations()`` - ``bind_auth_mutations()`` validates the user model's
    # primary ``DjangoType`` for the login / register / current_user arms with the
    # auth-specific message before the register rider could fall through to
    # ``_resolve_primary_type``'s generic mutation error (spec-040 Decision 8). It
    # also materializes ``LoginPayload`` / ``LogoutPayload`` and the
    # ``CurrentUserAlias`` lazy return target before ``strawberry.Schema(...)``
    # resolves them - surface-keyed, each artifact only when its surface was
    # declared (an empty auth ledger makes the call a no-op). Guarded via the
    # already-loaded-only ``loaded_attr`` (the opt-in-preserving lookup
    # owned by ``utils/imports.py``), never a plain local import, so a consumer
    # who never imported the auth subsystem never pays its import (the opt-in
    # contract): a declared auth surface implies the module is already loaded,
    # so the guard can only skip a genuinely auth-free process.
    # The attribute is the package's own
    # ``django_strawberry_framework/auth/mutations.py::bind_auth_mutations``, read by
    # name so an unloaded auth subsystem stays unimported.
    bind_auth = loaded_attr("django_strawberry_framework.auth.mutations", "bind_auth_mutations")
    if bind_auth is not None:
        _ = require(bind_auth, callable)()
    bind_mutations()
    # Bind plain ``DjangoFormMutation`` declarations (spec-038 Decision
    # 6 / Decision 13) in the SAME phase-2.5 window. The model-less plain-form
    # ledger is disjoint from the ``DjangoMutation`` ledger ``bind_mutations()``
    # drains; the ``DjangoModelFormMutation`` flavor is a ``DjangoMutation``
    # subclass and already bound via ``bind_mutations()`` above, so this drains
    # ONLY the plain-form registry, materializing each plain form's form-derived
    # input + its pinned ``{ ok errors }`` payload before ``strawberry.Schema(...)``
    # resolves them. Function-local import (cycle-safe, mirroring the
    # ``bind_mutations`` idiom); the bind only matters when the consumer imported
    # the form-mutations subsystem.
    from django_strawberry_framework.forms.sets import bind_form_mutations  # noqa: PLC0415 - import cycle

    bind_form_mutations()
    # Each sidecar family a consumer imported binds itself, filters before orders
    # (spec-028 Decision 6), read by name as the auth bind above is.
    for family in ("filters", "orders"):
        bind_family = loaded_attr(f"django_strawberry_framework.{family}", "_bind_sidecar_family")
        if bind_family is not None:
            _ = require(bind_family, callable)()

    # Audit the settled field surface before any Phase 3 decoration. Strawberry would
    # otherwise report an empty type later without attributing it to the DjangoType.
    for type_cls, definition in _unfinalized_definitions():
        _audit_field_surface(type_cls, definition)
        _audit_interface_guards(type_cls, definition)
        _audit_base_class_fields(type_cls, definition)

    for type_cls, definition in _unfinalized_definitions():
        # A lazy ``Meta.description`` renders here, once, in the active language;
        # GraphQL schema descriptions are plain strings.
        description = None if definition.description is None else str(definition.description)
        _ = strawberry.type(type_cls, name=definition.name, description=description)
        published = get_object_definition(type_cls, strict=True)
        _audit_inherited_fields(definition, published.fields)
        _audit_unselected_relations(definition, published.fields)
        route_is_type_of(type_cls, published)
        for field in published.fields:
            if field.python_name in definition.relation_options:
                _await_under_async_extensions(field)
        definition.finalized = True

    # An annotation can name a type decorated after the one it is on.
    for _type_cls, definition in registry.iter_definitions():
        _audit_annotated_relations(definition)
    registry.mark_finalized()


def _bind_set_owner_common(
    set_cls: _SetT,
    definition: DjangoTypeDefinition,
    *,
    get_model: Callable[[_SetT], object],
    format_model_mismatch: Callable[[_SetT, DjangoTypeDefinition, object], str],
    before_second_owner_check: Callable[[_SetT, DjangoTypeDefinition, DjangoTypeDefinition], None],
) -> None:
    """Bind ``set_cls._owner_definition`` with the shared first-bind and idempotency checks.

    The phase-2.5 owner-binding skeleton shared by FilterSet and OrderSet.
    Family-specific behaviour enters through hooks:

    - ``get_model`` reads the set's ``Meta.model`` (FilterSet exposes it via
      ``_meta``, OrderSet via the raw ``Meta``).
    - ``format_model_mismatch`` produces the family-named first-bind error from the
      set, the owner and the set's ``Meta.model``.
    - ``before_second_owner_check`` checks the family's owner-dependent axes
      (``_check_set_owner_axes``, bound per family).

    First binding stores ``definition`` after rejecting a ``Meta.model``
    unrelated to the owner's (``definition.model`` must BE the set's model or
    derive from it; a set with no ``Meta.model`` passes here: the order family
    resolves a related-only set against the queryset's model, spec-028, and the
    filter family refuses one before binding, ``_bind_filterset_owner``;
    otherwise the set's lookups would run against a queryset of the wrong
    model, and the mismatch surfaces here at finalize rather than as
    an opaque query-time ``FieldError``). A NON-CLASS ``Meta.model`` (the
    order side reads the raw ``Meta`` with no metaclass validation, so the
    Django lazy-ref string idiom reaches here) raises the same family
    mismatch error instead of leaking ``issubclass()``'s raw ``TypeError``.
    Re-binding the same ``(set_cls, definition)`` pair is a no-op. The binding
    read is the class's own slot (``utils/permissions.py::set_bound_definition``,
    the read every owner-dependent axis composes), never one inherited from a
    base set, so a subclass binds its own owner independently of its base and an
    unwired subclass answers for no owner. A second, distinct owner runs the
    family's axis check and, when it passes, leaves the first binding stored.

    Scope note: ``_check_set_owner_axes`` checks every owner-dependent axis
    (table, own-PK Relay identity for filters, ``get_queryset`` visibility); a
    declared relation's target type is owner-independent, so it is not one.
    """
    set_model = get_model(set_cls)
    if set_model is not None and not (
        is_class(set_model) and issubclass(definition.model, set_model)
    ):
        # A non-class ``set_model`` (e.g. the Django lazy-ref string idiom on
        # the order side, which reads the RAW ``Meta.model`` with no
        # metaclass validation) must raise the family model-mismatch error
        # rather than leak ``issubclass()``'s raw ``TypeError``.
        raise ConfigurationError(format_model_mismatch(set_cls, definition, set_model))
    # The class's OWN binding: a subclass is a separate set wired to its own
    # owner (the multi-owner refusal's remedy), so a base's owner is never its
    # previous one.
    previous = set_bound_definition(set_cls)
    if previous is None:
        set_cls._owner_definition = definition
        return
    if previous is definition:
        return
    before_second_owner_check(set_cls, previous, definition)


def _bind_filterset_owner(
    filterset_cls: type[FilterSet],
    definition: DjangoTypeDefinition,
) -> None:
    """Bind ``filterset_cls._owner_definition`` to its first owner.

    A filterset declaring no ``Meta.model`` is refused before any binding: the owner's model must BE the
    filterset's ``Meta.model`` or derive from it (spec-027 Decision 4), and every
    build-time reading of a filter (its input type, the form-versus-column and
    lookup-class refusals, the relation hops its visibility walks) resolves on that
    model, so a model-less set would publish an input no request could apply.
    Re-binding the same ``(filterset_cls, definition)`` pair is a no-op; a
    second, distinct owner is accepted only when ``_check_set_owner_axes``
    passes. Owners that diverge on an owner-dependent axis declare a
    ``FilterSet`` subclass per owner.
    """
    if filterset_cls._meta.model is None:
        model = definition.model.__name__
        raise ConfigurationError(
            f"FilterSet {filterset_cls.__qualname__} is declared as the filterset_class "
            f"of {definition.origin.__qualname__} (model {model}), but declares no Meta.model. "
            "A filterset's filters are typed, validated and applied against its Meta.model, "
            f"so a filterset a DjangoType serves must declare one: set Meta.model = {model} "
            f"(with Meta.fields = [] to publish only its declared filters) on "
            f"{filterset_cls.__qualname__}, or on a subclass declared as the filterset_class.",
        )
    _bind_set_owner_common(
        filterset_cls,
        definition,
        get_model=lambda cls: cls._meta.model,
        format_model_mismatch=partial(
            _format_owner_set_model_mismatch_error,
            family="FilterSet",
            meta_key="filterset_class",
            article="A",
            dash=" - ",
            purpose="lookups",
        ),
        before_second_owner_check=partial(
            _check_set_owner_axes,
            family="FilterSet",
            related="RelatedFilter",
            pk_axis=True,
        ),
    )


def _own_pk_identity(definition: DjangoTypeDefinition) -> dict[str, object]:
    """Return what decides the ids a filterset's own primary key decodes under ``definition``.

    A non-Relay owner's key is a plain scalar, whatever its name; a Relay owner's is a
    GlobalID read by its type name, its strategy and the attribute its id carries.
    """
    if not implements_relay_node(definition.origin):
        return {"relay_node": False}
    return {
        "relay_node": True,
        "type_name": definition.graphql_type_name,
        "globalid_strategy": definition.effective_globalid_strategy,
        "node_id": _off_pk_id_attr(definition.origin, definition.model._meta.pk.name) or "pk",
    }


def _check_set_owner_axes(
    set_cls: type[FilterSet | OrderSet],
    previous: DjangoTypeDefinition,
    new: DjangoTypeDefinition,
    *,
    family: str,
    related: str,
    pk_axis: bool,
) -> None:
    """Reject a shared set whose two owners diverge on any owner-dependent axis.

    The ``before_second_owner_check`` of ``_bind_filterset_owner`` (``pk_axis=True``)
    and ``_bind_orderset_owner``. Only the first binding's ``_owner_definition`` is
    stored, yet the set reads it at query time, so a second owner must answer every
    owner-dependent axis as the first does (spec-027-filters-0_0_8.md #"Multi-owner reuse").
    Checked in order, so a pair failing two axes reports the first: the table, own-PK Relay
    identity (filter family only), then ``get_queryset`` visibility; each refusal names
    both owners. ``family`` / ``related`` name the set family and its related
    declaration in the messages.
    """
    # Table: a path re-entering the set's table reads the type the set is bound to
    # (``utils/querysets.py::relation_target_type``), and re-entry is by the owner
    # model's ``_meta.concrete_model``. A model and its proxies share a table, so an
    # identity-hook pair stays interchangeable; a multi-table-inheritance parent owner
    # answers re-entry into the parent table with itself, the child owner with the
    # parent's primary type, so the stored first binding would decide the rows. Refused
    # whether or not the set declares a re-entering path.
    if previous.model._meta.concrete_model is not new.model._meta.concrete_model:
        noun = family.lower()
        raise ConfigurationError(
            f"{family} {set_cls.__qualname__} cannot bind to multiple owners "
            f"over different tables: {previous.origin.__qualname__} "
            f"(model {previous.model.__name__}) and "
            f"{new.origin.__qualname__} "
            f"(model {new.model.__name__}). A path re-entering this {noun}'s "
            "table reads the type it is bound to, but only the first binding is stored, "
            "and a multi-table-inheritance parent and child are different tables - so "
            "the second owner would read re-entered rows through the first owner's "
            "visibility. Owners over one model or its proxies share a table and may "
            f"share a {noun}. Declare separate {family} subclasses per owner.",
        )
    # Own-PK Relay identity: a filterset's own primary key resolves to a ``GlobalID``
    # read by ``_own_pk_identity``. The owners' models are not in it: each owner's label
    # is accepted (``filters/base.py::_slot_names_target``). Not an order axis:
    # ``ORDER BY id`` uses the column, not the GraphQL ID type (spec-028 Decision 6).
    if pk_axis:
        identities = [_own_pk_identity(owner) for owner in (previous, new)]
        if identities[0] != identities[1]:
            first, second = (
                f"{owner.origin.__qualname__} "
                f"({', '.join(f'{key}={value!r}' for key, value in identity.items())})"
                for owner, identity in zip((previous, new), identities, strict=True)
            )
            raise ConfigurationError(
                f"FilterSet {set_cls.__qualname__} cannot bind to multiple owners with "
                f"diverging own-primary-key Relay identity: {first} vs {second}. The "
                "filterset's own `id` filter resolves to a GlobalID typed to its owner, so "
                "owners diverging on Relay-node-ness, GraphQL type name, GlobalID strategy "
                "or NodeID attribute cannot share one FilterSet. Declare "
                "separate FilterSet subclasses for the diverging owners.",
            )
    # Visibility: both families read it from the bound owner
    # (``utils/permissions.py::set_bound_type``: a ``RelatedFilter`` / ``RelatedOrder``
    # target's branch or term, and a path re-entering the set's table), so
    # owner-dependent visibility pins to whichever owner finalized first. Function
    # identity is not visibility equivalence: a ``get_queryset`` two owners inherit
    # from one base still runs with each owner's own ``cls``, so only the framework's
    # identity default is provably owner-independent, and any override fails CLOSED.
    if previous.has_custom_get_queryset or new.has_custom_get_queryset:
        raise ConfigurationError(
            f"{family} {set_cls.__qualname__} cannot bind to multiple owners when "
            f"either scopes get_queryset visibility: "
            f"{previous.origin.__qualname__} and/or "
            f"{new.origin.__qualname__} defines a custom get_queryset. "
            f"When this {family.lower()} is used as a {related} target, or a path re-enters "
            "its table, its related-row visibility is scoped through the bound owner's "
            "get_queryset, but only the first binding is stored - so it would scope by "
            "whichever owner finalized first, a registration-order-dependent "
            "row-visibility leak. A shared custom get_queryset is NOT safe either: it "
            "still runs with each owner's own cls, so a cls-parameterized hook can "
            f"diverge per owner. Declare separate {family} subclasses per owner.",
        )


def _format_owner_set_model_mismatch_error(
    set_cls: type[FilterSet | OrderSet],
    owner: DjangoTypeDefinition,
    set_model: object,
    *,
    family: str,
    meta_key: str,
    article: str,
    dash: str,
    purpose: str,
) -> str:
    """Return the first-bind owner/set model-mismatch message for either family.

    The branch-free template both FilterSet and OrderSet first-bind guards
    share. Family words (noun, sidecar key, article, dash around the
    "or a base" clause, lookup purpose) are the ONLY divergence, so the
    sentence is spelled once and each family's ``_bind_*_owner`` passes its words
    through ``functools.partial``; ``_bind_set_owner_common`` passes the set's
    non-``None`` ``Meta.model``. The message names all four entities (owner type,
    owner model, set class, set model, spec-028 Decision 6), and each family's
    text is pinned byte for byte (spec-055 Decision 7).
    """
    # Class values render through the class-name renderer; a non-class
    # ``Meta.model`` (the string lazy-ref idiom on the raw-Meta order side,
    # or any other non-class value) renders through ``repr`` so the
    # message names the declared VALUE, not the value's type name.
    set_model_name = set_model.__name__ if is_class(set_model) else repr(set_model)
    noun = family.lower()
    return (
        f"{family} {set_cls.__qualname__} is declared as the {meta_key} "
        f"of {owner.origin.__qualname__} "
        f"(model {owner.model.__name__}), but its own "
        f"Meta.model is {set_model_name}. {article} {noun}'s Meta.model must be its "
        f"owner's model{dash}or a base the owner derives from{dash}so the "
        f"{noun}'s {purpose} resolve against the owner's queryset. Key "
        f"{set_cls.__qualname__} on "
        f"{owner.model.__name__}, or attach it to a "
        f"{set_model_name} type."
    )


def _class_label(cls: type[object]) -> str:
    """Return ``module.qualname`` of ``cls``, the name an orphan listing sorts and prints by."""
    return f"{cls.__module__}.{cls.__qualname__}"


def _format_orphan_sets_error(
    orphans: Sequence[type[FilterSet | OrderSet]],
    *,
    family: str,
    helper: str,
    meta_key: str,
) -> str:
    """Return the canonical orphan helper-reference error message.

    When more than one orphan is present, the message uses the multi-orphan
    lead-in mirroring ``_format_unresolved_targets_error``'s shape; the
    single-orphan branch uses the spec-pinned actionable message
    (spec-027-filters-0_0_8.md #"Bind the owner." on the filter side, spec-028's on the
    order side).
    The family words (``family`` noun, ``helper`` spellings, ``meta_key``
    sidecar key) are the ONLY divergence between the two families, so the
    branch / lead-in logic is spelled once and each ``_SidecarBindingSpec``
    passes its words via ``functools.partial``.
    """
    if len(orphans) == 1:
        cls = orphans[0]
        return (
            f"{family} '{cls.__name__}' is referenced via {helper} but "
            f"never assigned to a DjangoType via Meta.{meta_key}. Add "
            f"'{meta_key} = {cls.__name__}' to the relevant DjangoType's Meta."
        )
    lines = [f"  - {_class_label(cls)}" for cls in orphans]
    body = "\n".join(lines)
    return (
        f"{family}s referenced via {helper} but not wired to any "
        f"DjangoType:\n{body}\n\n"
        f"Add '{meta_key} = <Name>' to the relevant DjangoType's Meta for each."
    )


def _bind_orderset_owner(orderset_cls: type[OrderSet], definition: DjangoTypeDefinition) -> None:
    """Bind ``orderset_cls._owner_definition`` to its first owner.

    Re-binding the same ``(orderset_cls, definition)`` pair is a no-op; a
    second, distinct owner is accepted only when ``_check_set_owner_axes``
    passes. Owners that diverge on an owner-dependent axis declare an
    ``OrderSet`` subclass per owner.
    """
    _bind_set_owner_common(
        orderset_cls,
        definition,
        get_model=lambda cls: read_attr(read_attr(cls, "Meta", None), "model", None),
        format_model_mismatch=partial(
            _format_owner_set_model_mismatch_error,
            family="OrderSet",
            meta_key="orderset_class",
            article="An",
            dash=" -- ",
            purpose="order_by(...) lookups",
        ),
        before_second_owner_check=partial(
            _check_set_owner_axes,
            family="OrderSet",
            related="RelatedOrder",
            pk_axis=False,
        ),
    )


@dataclass(frozen=True)
class _SidecarBindingSpec(Generic[_SetT]):
    """Per-family configuration for the shared phase-2.5 binding driver.

    The ordered subpass skeleton (``_bind_sidecar_sets``) is shared
    by FilterSet and OrderSet; this carries the family
    differences. ``expand`` runs Layer-4 expansion for one set;
    ``post_expand_audit`` runs the family's audits of every expanded set
    (``_audit_filterset_subpass_2_5``, ``_audit_related_order_targets``).
    """

    read_set: Callable[[DjangoTypeDefinition], _SetT | None]
    expand_label_noun: str
    related_noun: str
    bind_owner: Callable[[_SetT, DjangoTypeDefinition], None]
    helper_ledger: set[_SetT]
    factory_cls: Callable[
        [_SetT],
        GeneratedInputArgumentsFactory[FilterSet] | GeneratedInputArgumentsFactory[OrderSet],
    ]
    materialize: Callable[[str, type[object]], None]
    format_orphans: Callable[[list[_SetT]], str]
    expand: Callable[[_SetT], None]
    post_expand_audit: Callable[[list[_SetT]], None]


def _bind_sidecar_sets(spec: _SidecarBindingSpec[_SetT]) -> None:
    """Run the ordered phase-2.5 subpasses for one sidecar family.

    Shared by ``filterset_binder`` / ``orderset_binder``.
    Finish each subpass across every owner's sets before starting the next.
    Cross-set references then resolve against bound owners regardless of
    registration order.

    1. Bind every owner (``spec.bind_owner``) before any expansion runs, the ones an
       earlier failed pass already decorated included: the pre-bind reset cleared
       every set's binding, and an unbound set answers for the model's primary type.
    2. Expand the bound sets and resolve every related target they reach.
       An ``ImportError`` raised during expansion is wrapped in ``ConfigurationError``
       naming that wired set. The original exception remains available as
       ``__cause__``. All other expansion exceptions propagate unchanged.
    2.5. ``spec.post_expand_audit`` -- the family's audits of every expanded
       set (``_audit_filterset_subpass_2_5``, ``_audit_related_order_targets``).
    3. Orphan validation: compare helper references with the bound sets. A missing
       owner raises via ``spec.format_orphans`` before any input classes are
       materialized.
    4. Materialize every built input class as a module global.
    """
    # Subpass 1: bind every owner before any expansion runs.
    wired: list[_SetT] = []
    for _type_cls, definition in registry.iter_definitions():
        set_cls = spec.read_set(definition)
        if set_cls is None:
            continue
        spec.bind_owner(set_cls, definition)
        wired.append(set_cls)

    # Subpass 2: expand the bound sets; cross-references now resolve.
    for set_cls in wired:
        # PERF203 (try/except in a loop) is intentional: the per-iteration try
        # attributes the failure to this specific set_cls.
        try:
            spec.expand(set_cls)
        except ImportError as exc:  # noqa: PERF203 - attributes the failure to this set
            raise ConfigurationError(
                f"Cannot finalize Django types: {spec.expand_label_noun} "
                f"{set_cls.__qualname__} references an unresolved "
                f"{spec.related_noun} target. {introspection.text(exc)}",
            ) from exc

    # Subpass 2.5: the family's audits of every expanded set.
    spec.post_expand_audit(wired)

    # Subpass 3: orphan validation against the helper-tracked set. Runs BEFORE
    # materialization so a failure here doesn't leave half-materialized input
    # classes in the inputs-module namespace.
    orphans: list[_SetT] = sorted(spec.helper_ledger - set(wired), key=_class_label)
    if orphans:
        raise ConfigurationError(spec.format_orphans(orphans))

    # Subpass 4: materialize every built input class as a module global.
    for set_cls in wired:
        factory = spec.factory_cls(set_cls)
        # Touch ``.arguments`` to drive ``_ensure_built`` (idempotent through
        # the factory's class-level cache); the cache is shared across
        # instances so dependent input classes built by one factory are visible
        # to a sibling factory's materialize loop.
        _ = factory.arguments
        for name, input_cls in factory.input_object_types.items():
            spec.materialize(name, input_cls)

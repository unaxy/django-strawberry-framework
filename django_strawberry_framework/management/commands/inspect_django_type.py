"""manage.py inspect_django_type - print a DjangoType's per-field GraphQL resolution table.

Each selected Django field has a row with the field name and class, the resolved
GraphQL type, nullability, and the converter label.

Generated scalar types and nullability come from the synthesized annotation,
including configured scalar nullability overrides. The shared
``types/converters.py::scalar_route`` supplies scalar converter labels. Generated
file and image labels name the Python output class selected by
``convert_field_output``. The GraphQL type column uses the schema's naming
configuration.

A generated relation uses its resolved annotation for the type and relation
metadata for nullability. A connection-only relation uses the recorded sibling's
finalized Strawberry field. A consumer annotation or ``strawberry.field`` override
uses its finalized Strawberry field type. The command raises ``CommandError``
when Strawberry still reports ``UNRESOLVED``. A private consumer field normally
leaves a placeholder row. A non-relation Relay primary key uses the interface's
ID when the generated field is suppressed or Strawberry publishes no field for
a consumer override. A published consumer override uses its own field type.

A dotted positional type is resolved through Django's object importer. A bare
name requires a unique registered match on the schema-applied SDL name or
Python class name. The optional ``--schema module[:symbol]`` imports the specified
module first and defaults to the ``schema`` symbol. In a cold process, point it
at the project schema module whose import registers and finalizes the selected
type. The schema supplies its naming configuration and scalar registry. Without
the option, the selected type must already be finalized and the command uses
the package's naming and scalars.
"""

import typing
from collections.abc import Callable
from functools import partial

from django.core.management.base import BaseCommand, CommandError, CommandParser
from strawberry.relay import GlobalID
from strawberry.scalars import is_scalar
from strawberry.schema.name_converter import NameConverter
from strawberry.schema.schema_converter import GraphQLCoreConverter
from strawberry.types.base import (
    StrawberryList,
    StrawberryOptional,
    StrawberryType,
    get_object_definition,
)
from strawberry.types.field import UNRESOLVED
from strawberry.types.lazy_type import LazyType
from strawberry.types.object_type import StrawberryObjectDefinition
from strawberry.utils.typing import is_union
from typing_extensions import TypeIs, override

from django_strawberry_framework.management.commands._imports import (
    import_module_symbol_or_command_error,
    import_string_or_command_error,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.scalars import strawberry_config
from django_strawberry_framework.types.base import DjangoType, _is_suppressed_relay_pk
from django_strawberry_framework.types.converters import (
    ArrayRoute,
    HStoreRoute,
    _field_output_type_for,
    generated_output_field,
    scalar_route,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    class_namespace,
    is_class,
    is_concrete_field,
    is_str,
    optional_instance,
    read_attr,
    require,
)
from django_strawberry_framework.utils.relations import is_single_column_foreign_key

if typing.TYPE_CHECKING:
    from graphql import GraphQLScalarType

    from django_strawberry_framework.optimizer.field_meta import FieldMeta
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

_RELAY_PK_CONVERTER = "relay.Node id"
_NOT_A_FIELD_ROW = ("-", "-", "(not a GraphQL field)")
_NO_CONSUMER_FIELDS: frozenset[str] = frozenset()


class _NotPublished:
    """Type of ``_NOT_PUBLISHED``: no finalized Strawberry field carries the name."""


#: ``_strawberry_field_type``'s answer for a name Strawberry published no field for.
_NOT_PUBLISHED = _NotPublished()
_ScalarNamer = Callable[[object], str]

#: ``GraphQLCoreConverter.from_scalar``: Strawberry annotates its parameter ``type``, yet
#: it converts every leaf ``is_scalar`` accepts, ``NewType`` scalars included.
_from_scalar: "Callable[..., GraphQLScalarType]" = GraphQLCoreConverter.from_scalar

# Map relation cardinality tokens to the converter column's labels.
# Unmapped kinds use the token itself.
_RELATION_KIND_LABELS: dict[str, str] = {
    "many": "M2M",
    "forward_single": "forward FK",
    "reverse_many_to_one": "reverse FK",
    "reverse_one_to_one": "reverse O2O",
    "generic": "generic relation",
    "reverse_generic": "reverse generic relation",
}
_UNFINALIZED_HINT = (
    "finalize_django_types() has not run - pass "
    "--schema <your project schema dotted path> so all types register and finalize"
)


class Command(BaseCommand):
    """Print the per-field GraphQL resolution table for a finalized DjangoType."""

    help: str = "Inspect a DjangoType's resolved per-field GraphQL types"

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        """Register the positional ``type`` argument and the optional ``--schema`` flag."""
        _ = parser.add_argument(
            "type",
            type=str,
            help="DjangoType name or fully-dotted object path",
        )
        _ = parser.add_argument(
            "--schema",
            type=str,
            help=(
                "Import the project schema first to register and finalize types and use its "
                "naming configuration; required for bare names in a cold process"
            ),
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Import the schema (if given), resolve the type, and print its field table."""
        # argparse hands ``--schema`` over as a string, or ``None`` when it was not given.
        schema = options.get("schema")
        schema_object = None
        if schema is not None:
            schema_object = import_module_symbol_or_command_error(
                require(schema, is_str),
                default_symbol_name="schema",
            )

        converter = _scalar_converter(schema_object)
        name_converter = converter.config.name_converter
        scalar_namer = partial(_scalar_name, converter=converter)

        type_name = str(options["type"])
        target = self._resolve_type(type_name, name_converter)
        if not (is_class(target) and issubclass(target, DjangoType)):
            raise CommandError(f"{type_name} is not a DjangoType subclass")

        definition = registry.get_definition(target)
        if definition is None:
            raise CommandError(
                f"{introspection.name(target)} is not a registered DjangoType "
                "(a Meta-less abstract base never registers a definition)",
            )
        if definition.finalized is False:
            raise CommandError(_UNFINALIZED_HINT)

        self._print_table(definition, scalar_namer, name_converter)

    def _resolve_type(self, arg: str, name_converter: NameConverter) -> object:
        """Resolve the ``type`` argument by shape - dotted path vs bare registered name."""
        if "." in arg:
            return import_string_or_command_error(arg)
        return self._resolve_bare_name(arg, name_converter)

    @staticmethod
    def _resolve_bare_name(name: str, name_converter: NameConverter) -> type[DjangoType]:
        """Resolve a bare type name via a unique SDL / Meta.name / Python name match.

        Matches the converter-applied SDL name (``_sdl_type_name`` - honors both a
        custom schema ``NameConverter`` and ``Meta.name``) and ``type_cls.__name__``,
        so an operator can paste either the SDL type name they see in the schema or
        the Python class name. ``registry.iter_definitions`` visits each type once,
        so a single type matching on several surfaces still appends once; distinct
        types that collide on either surface raise the ambiguity ``CommandError``.
        """
        matches: list[type[DjangoType]] = []
        for type_cls, definition in registry.iter_definitions():
            surfaces = (_sdl_type_name(type_cls, definition, name_converter), type_cls.__name__)
            if name in surfaces:
                matches.append(type_cls)
        if not matches:
            raise CommandError(
                f"{name} is not a registered DjangoType. Import the project schema first "
                "(pass --schema <your project schema dotted path>) or use a fully-dotted path.",
            )
        if len(matches) > 1:
            labels = {
                type_cls: f"{type_cls.__module__}.{type_cls.__qualname__}" for type_cls in matches
            }
            candidates = "\n".join(
                f"  - {labels[type_cls]} (model {_model_name(registry.model_for_type(type_cls))})"
                for type_cls in sorted(matches, key=labels.__getitem__)
            )
            raise CommandError(
                f"{name} is ambiguous - {len(matches)} registered types share this name.\n"
                f"Pass one of these fully-dotted object paths to disambiguate:\n{candidates}",
            )
        return matches[0]

    def _print_table(
        self,
        definition: "DjangoTypeDefinition",
        scalar_namer: _ScalarNamer,
        name_converter: NameConverter,
    ) -> None:
        """Print the header and one row per selected field, in selection order."""
        model = definition.model
        # Title the authoritative SDL name the schema emits - the converter-applied
        # name (custom ``NameConverter`` + ``Meta.name``), not the Python class
        # ``__name__`` - so it matches the schema surface the operator inspects.
        sdl_name = _sdl_type_name(definition.origin, definition, name_converter)
        title = f"{sdl_name}  (model: {model.__module__}.{model.__qualname__})"
        self.stdout.write(title)
        header = (
            f"  {'field':<20} {'django field type':<20} "
            f"{'graphql type':<32} {'nullable':<10} converter"
        )
        self.stdout.write(header)
        self.stdout.write(f"  {'-' * 20} {'-' * 20} {'-' * 32} {'-' * 10} {'-' * 20}")
        for field in definition.selected_fields:
            graphql_type, nullable, converter = self._resolve_row(definition, field, scalar_namer)
            django_field_type = type(field).__name__
            self.stdout.write(
                f"  {field.name:<20} {django_field_type:<20} "
                f"{graphql_type:<32} {nullable:<10} {converter}",
            )

    def _resolve_row(
        self,
        definition: "DjangoTypeDefinition",
        field: "ModelField",
        scalar_namer: _ScalarNamer,
    ) -> tuple[str, str, str]:
        """Return ``(graphql_type, nullable, converter)`` for one selected field.

        Dispatch is most-specific first:

        1. A Relay-Node-suppressed NON-relation pk wins over the scalar branch -
           its ``id`` (a ``relay.GlobalID``) is interface-supplied, so it is absent from
           ``origin.__annotations__`` and must not be read there. A RELATION pk
           (``OneToOneField(primary_key=True)``, an MTI parent link) is NOT
           suppressed: ``_build_annotations`` routes every relation field
           through its relation branch before the pk-suppression check, so a
           relation pk keeps its auto-synthesized annotation, finalize resolves
           it, and the schema exposes the resolved relation type - never the
           interface's ``id`` row. Falling through to ``_relation_row`` is
           safe: the annotation is present, so no ``KeyError``.
        2. A consumer-authored field (``definition.consumer_authored_fields``)
           is next: ``_build_annotations`` deliberately skips auto-synthesis for
           it (the four-corner override contract in ``types/base.py``), so
           neither the relation auto-converter nor a ``SCALAR_MAP`` row produced
           it - the consumer's annotation / ``strawberry.field`` did. When
           Strawberry published no field for it (a ``relay.NodeID[...]``,
           ``strawberry.Private[...]`` or ``ClassVar[...]`` annotation) and it is
           the non-relation pk of a Relay-Node-shaped type, the schema's ``id``
           is the interface's, so the row is the ``relay.Node id`` row of step 1;
           a published consumer pk annotation (``isbn_13: str``) keeps its
           consumer row.
        3. Only then do the auto-synthesized relation / scalar branches apply.
        """
        field_meta = definition.field_map[field.name]
        # Suppressed-first dispatch is safe for a consumer-authored pk: the
        # owner answers the consumer-override case, so it reads False here
        # and the row falls through to the consumer branch below.
        if _is_suppressed_relay_pk(
            definition.origin,
            definition.interfaces,
            definition.model,
            field,
            definition.consumer_authored_fields,
        ):
            return self._relay_pk_row(scalar_namer)
        if field.name in definition.consumer_authored_fields:
            field_type = _strawberry_field_type(definition, field.name)
            # Asked without the consumer exemption: whether this is the non-relation
            # pk of a Relay-Node-shaped type, whose ``id`` the interface publishes.
            if field_type is _NOT_PUBLISHED and _is_suppressed_relay_pk(
                definition.origin,
                definition.interfaces,
                definition.model,
                field,
                _NO_CONSUMER_FIELDS,
            ):
                return self._relay_pk_row(scalar_namer)
            return self._consumer_authored_row(definition, field, field_type, scalar_namer)
        if field_meta.is_relation:
            return self._relation_row(definition, field, field_meta, scalar_namer)
        # Not a relation, so a concrete column: reverse ``ForeignObjectRel``s are relations.
        return self._scalar_row(definition, require(field, is_concrete_field), scalar_namer)

    @staticmethod
    def _relay_pk_row(scalar_namer: _ScalarNamer) -> tuple[str, str, str]:
        """Build the row for a pk whose ``id`` the ``relay.Node`` interface publishes."""
        return f"{scalar_namer(GlobalID)}!", "no", _RELAY_PK_CONVERTER

    @staticmethod
    def _relation_row(
        definition: "DjangoTypeDefinition",
        field: "ModelField",
        field_meta: "FieldMeta",
        scalar_namer: _ScalarNamer,
    ) -> tuple[str, str, str]:
        """Build the row for a generated relation.

        Use the resolved annotation for the type and use ``FieldMeta`` for the
        relation kind and the nullability cell. When the connection synthesizer
        removes a connection-only relation's list annotation, use the finalized
        Strawberry field for the sibling recorded in
        ``definition.relation_connections``. The row retains the original Django
        field name and labels it connection-only.
        """
        kind = field_meta.relation_kind
        label = _RELATION_KIND_LABELS.get(kind, kind)
        if field.name not in definition.origin.__annotations__:
            connections = definition.relation_connections or {}
            generated = next((gen for gen, rel in connections.items() if rel == field.name), None)
            if generated is not None:
                # The synthesizer attached the sibling it recorded, so a name with no
                # published field raises ``TypeError``.
                field_type = require(_strawberry_field_type(definition, generated), _is_published)
                graphql_type = _render_strawberry_type(field_type, scalar_namer)
                converter = f"relation: {label} (connection-only)"
                return graphql_type, _consumer_nullable(field_type), converter
        annotation: object = definition.origin.__annotations__[field.name]
        graphql_type = _render_annotation(annotation, scalar_namer)
        if kind == "forward_single" and not is_single_column_foreign_key(field):
            # A forward ``ForeignObject`` that is not a ``ForeignKey`` joins on
            # its link's carrier columns, not on a column of its own.
            label = "forward ForeignObject"
        converter = f"relation: {label}"
        nullable = "no (list)" if field_meta.is_many_side else _yes_no(value=field_meta.nullable)
        return graphql_type, nullable, converter

    @staticmethod
    def _scalar_row(
        definition: "DjangoTypeDefinition",
        field: "ConcreteField",
        scalar_namer: _ScalarNamer,
    ) -> tuple[str, str, str]:
        """Build the row for a scalar field, reading nullability from the annotation."""
        annotation: object = definition.origin.__annotations__[field.name]
        graphql_type = _render_annotation(annotation, scalar_namer)
        nullable = _yes_no(value=_annotation_is_optional(annotation))
        # Name the Python output class from the resolved annotation. The schema's
        # name converter can give that class a different GraphQL name.
        if _field_output_type_for(field) is not None:
            output_name = _render_annotation(annotation, introspection.name).rstrip("!")
            return graphql_type, nullable, f"convert_field_output -> {output_name}"
        return graphql_type, nullable, _scalar_route_label(field)

    @staticmethod
    def _consumer_authored_row(
        definition: "DjangoTypeDefinition",
        field: "ModelField",
        field_type: object,
        scalar_namer: _ScalarNamer,
    ) -> tuple[str, str, str]:
        """Build the row from a consumer-authored Strawberry field.

        The finalized Strawberry field type is the authoritative read for a plain
        annotation and a ``strawberry.field`` override. A forward reference
        ``finalize_django_types()`` left unresolved reads as ``UNRESOLVED`` (only
        schema construction resolves it) and raises ``CommandError``. A private
        field has no published field and renders ``-`` for type and nullability and
        ``(not a GraphQL field)`` as its label.
        """
        if field_type is _NOT_PUBLISHED:
            return _NOT_A_FIELD_ROW
        if field_type is UNRESOLVED:
            raise CommandError(
                f"{introspection.name(definition.origin)}.{field.name} is a consumer-authored field whose "
                "annotation is an unresolved Strawberry forward reference; "
                "finalize_django_types() does not force forward-reference resolution. Pass "
                "--schema <your project schema dotted path> so the schema is constructed (which "
                "resolves the reference), or make the referenced type importable at the "
                "annotation's module scope, then re-run.",
            )
        graphql_type = _render_strawberry_type(field_type, scalar_namer)
        nullable = _consumer_nullable(field_type)
        converter = _consumer_converter_label(definition, field.name)
        return graphql_type, nullable, converter


def _strawberry_field_type(definition: "DjangoTypeDefinition", python_name: str) -> object:
    """Return the finalized Strawberry field type for ``python_name``, else ``_NOT_PUBLISHED``.

    Reads the finalized ``origin.__strawberry_definition__.fields`` record
    and returns the ``.type`` of the field named ``python_name``. A consumer
    annotation Strawberry treats as private (``relay.NodeID[...]``,
    ``strawberry.Private[...]``, ``ClassVar[...]``) leaves no field under its
    name, so the answer is ``_NOT_PUBLISHED`` rather than a guessed type.
    """
    # ``handle`` refused an unfinalized type, and finalization is what attaches
    # ``origin.__strawberry_definition__``; ``strict`` raises ``TypeError`` without it.
    field = get_object_definition(definition.origin, strict=True).get_field(python_name)
    return field.type if field is not None else _NOT_PUBLISHED


def _is_published(field_type: object) -> TypeIs[object]:
    """Return whether ``field_type`` is a published field's type, not ``_NOT_PUBLISHED``."""
    return field_type is not _NOT_PUBLISHED


def _yes_no(*, value: bool) -> str:
    """Render a boolean as the ``yes`` / ``no`` nullability-column token."""
    return "yes" if value else "no"


def _annotation_is_optional(annotation: object) -> bool:
    """Return whether ``annotation`` is a ``T | None`` union."""
    if is_union(annotation):
        return type(None) in typing.get_args(annotation)
    return False


def _scalar_route_label(field: "ConcreteField") -> str:
    """Name the ``convert_scalar`` arm that converted ``field``, from ``scalar_route``.

    ``choice enum`` for a choice column, else the ``SCALAR_MAP`` row that fired: the
    matched MRO ancestor (spec-029 Decision 4), so a consumer subclass of a supported field
    reports the ancestor row (``TextField``), not its own class. An ``ArrayField``
    reads ``ArrayField -> list[<element label>]``, the element labelled by this same
    rule, and an ``HStoreField`` reads ``HStoreField -> JSON``. A ``GeneratedField`` reads
    ``GeneratedField -> <label of the column it computes>``.
    """
    generated = generated_output_field(field)
    if generated is not None:
        return f"GeneratedField -> {_scalar_route_label(generated)}"
    route = scalar_route(field)
    if isinstance(route, ArrayRoute):
        return f"ArrayField -> list[{_scalar_route_label(route.element)}]"
    if isinstance(route, HStoreRoute):
        return "HStoreField -> JSON"
    return "choice enum" if route.choices else f"SCALAR_MAP[{introspection.name(route.key)}]"


def _render_strawberry_type(field_type: object, scalar_namer: _ScalarNamer) -> str:
    """Render a finalized Strawberry field type as a GraphQL-shaped string.

    A leaf renders as ``Name!`` through ``scalar_namer``; an optional wrapper drops
    the outer ``!``; a list renders as ``[<rendered element>]!``.
    """
    if isinstance(field_type, StrawberryOptional):
        return _render_strawberry_type(field_type.of_type, scalar_namer).rstrip("!")
    if isinstance(field_type, StrawberryList):
        return f"[{_render_strawberry_type(field_type.of_type, scalar_namer)}]!"
    return f"{scalar_namer(field_type)}!"


def _consumer_nullable(field_type: object) -> str:
    """Map a finalized Strawberry field type to the nullability-column token.

    A ``StrawberryOptional`` (including ``list[T] | None``, whose top wrapper is
    the optional) is nullable ``yes``; a non-optional ``StrawberryList`` is
    ``no (list)`` to match the relation-row convention; any other leaf is ``no``.
    """
    if isinstance(field_type, StrawberryOptional):
        return "yes"
    if isinstance(field_type, StrawberryList):
        return "no (list)"
    return "no"


def _consumer_converter_label(definition: "DjangoTypeDefinition", name: str) -> str:
    """Name the override row that produced a consumer-authored field.

    ``annotation`` vs ``strawberry.field`` distinguishes the two authoring styles
    and the ``(scalar)`` / ``(relation)`` suffix names the column kind - both
    facts come straight from the four-corner override sets recorded on the
    definition (see ``types/base.py::_consumer_assigned_fields``). This is the row
    that actually fired: NOT the relation auto-converter and NOT a ``SCALAR_MAP``
    entry, both of which ``_build_annotations`` skipped for this name.

    The two authoring styles are NOT mutually exclusive: the idiom
    ``name: str = strawberry.field(resolver=...)`` is recorded in BOTH the
    annotated and the assigned set (the annotation fixes the type, the
    ``strawberry.field`` supplies the resolver), so the overlap is labelled
    ``annotation + strawberry.field`` rather than hiding the assignment.
    """
    annotated = name in (
        definition.consumer_annotated_scalar_fields | definition.consumer_annotated_relation_fields
    )
    assigned = name in (
        definition.consumer_assigned_scalar_fields | definition.consumer_assigned_relation_fields
    )
    is_relation = name in (
        definition.consumer_annotated_relation_fields
        | definition.consumer_assigned_relation_fields
    )
    if annotated and assigned:
        source = "annotation + strawberry.field"
    elif annotated:
        source = "annotation"
    else:
        source = "strawberry.field"
    kind = "relation" if is_relation else "scalar"
    return f"consumer {source} ({kind})"


def _converter_type_name(name_converter: NameConverter, definition: StrawberryType) -> str:
    """Render ``definition``'s GraphQL name through ``name_converter.from_type``.

    Through the converter rather than its per-kind methods, so a consumer
    ``NameConverter`` overriding ``from_type`` still decides every name.
    """
    # basedpyright: Strawberry annotates ``NameConverter.from_type`` with the bare generic
    # ``StrawberryDirective``, so the bound method reads as partially Unknown
    return name_converter.from_type(definition)  # pyright: ignore[reportUnknownMemberType]


def _sdl_type_name(
    type_cls: type[DjangoType],
    definition: "DjangoTypeDefinition",
    name_converter: NameConverter,
) -> str:
    """Return the SDL type name Strawberry emits, applying the schema NameConverter.

    Runs ``name_converter.from_type`` over the finalized Strawberry object
    definition - the same metadata-driven rendering ``_scalar_name`` uses for
    scalar / relation rows - so a custom converter's renames (``ApiCategoryType``
    from a ``PrefixedNames`` converter) are honored, not just the static
    ``Meta.name``. With the default converter this equals
    ``definition.graphql_type_name`` (``from_object`` returns the definition's own
    name), so a ``Meta.name`` type still renders as ``PublicPatron``.

    A registered-but-unfinalized type has no ``__strawberry_definition__`` yet (it
    is attached at finalization), so fall back to the converter-independent
    ``graphql_type_name`` there rather than raising - the bare-name path resolves
    before the finalized check.
    """
    # A partially finalized subclass may inherit its parent's Strawberry
    # definition even though it has not received one of its own. Treat only
    # class-owned metadata as finalized; otherwise use this DjangoType
    # definition's own GraphQL name so bare-name resolution can still reach the
    # clean unfinalized-type diagnostic.
    # Only ``strawberry.type`` (``strawberry/types/object_type.py::_process_type``)
    # writes this class-dict key, and it writes a ``StrawberryObjectDefinition``.
    strawberry_definition = optional_instance(
        class_namespace(type_cls).get("__strawberry_definition__"),
        StrawberryObjectDefinition,
    )
    if strawberry_definition is None:
        return definition.graphql_type_name
    return _converter_type_name(name_converter, strawberry_definition)


def _model_name(model: object) -> str:
    """Return the registered model's class name for the ambiguity listing, or ``?`` if none."""
    return model.__name__ if is_class(model) else "?"


def _scalar_converter(schema: object) -> GraphQLCoreConverter:
    """Return a private Strawberry converter carrying the schema's scalar registry and config.

    With ``--schema`` it copies the schema's own ``schema_converter``: its config
    (name converter, ``relay_use_legacy_global_id``) and its merged scalar registry
    (Strawberry's ``DEFAULT_SCALAR_REGISTRY``, the ``GlobalID`` row, the config's
    ``scalar_map`` and the schema's ``scalar_overrides``). Without one it is the
    converter a ``strawberry_config()`` schema builds. A private copy, because
    ``from_scalar`` caches each scalar it converts on the converter.
    """
    live = optional_instance(read_attr(schema, "schema_converter", None), GraphQLCoreConverter)
    if live is None:
        config = strawberry_config()
        return GraphQLCoreConverter(
            config,
            scalar_overrides={},
            scalar_map=config.scalar_map,
            # ``from_scalar`` never builds an object type, so this never runs.
            get_fields=lambda definition: definition.fields,
        )
    return GraphQLCoreConverter(
        live.config,
        scalar_overrides=live.scalar_registry,
        scalar_map={},
        get_fields=live.get_fields,
    )


def _scalar_name(scalar: object, *, converter: GraphQLCoreConverter) -> str:
    """Return the GraphQL name for a resolved scalar or type.

    Resolve a lazy leaf through Strawberry before naming it. Strawberry's
    ``from_scalar`` returns the SDL name for a scalar, including the configured
    name of ``GlobalID``. The schema name converter renders Strawberry object,
    enum and union definitions. A leaf without Strawberry metadata uses its
    declared name when available, then its text representation.
    """
    if isinstance(scalar, LazyType):
        scalar = scalar.resolve_type()
    if is_scalar(scalar, converter.scalar_registry):
        return _from_scalar(converter, scalar).name
    strawberry_type: object = introspection.mro_attr(scalar, "__strawberry_definition__", scalar)
    if isinstance(strawberry_type, StrawberryType):
        return _converter_type_name(converter.config.name_converter, strawberry_type)
    if is_class(scalar):
        return introspection.name(scalar)
    declared = introspection.mro_attr(scalar, "__name__", None)
    return declared if type(declared) is str and declared else introspection.text(scalar)


def _render_annotation(annotation: object, scalar_namer: _ScalarNamer) -> str:
    """Render a resolved Python annotation as a GraphQL-shaped display string.

    A leaf renders as ``Name!``. An optional annotation removes the outer ``!``.
    A list adds ``!`` to the container and retains the element's rendered
    nullability. A multi-member union displays the member names joined by
    `` | ``.
    """
    if is_union(annotation):
        union_args: tuple[object, ...] = typing.get_args(annotation)
        args = [a for a in union_args if a is not type(None)]
        if len(args) == 1:
            return _render_annotation(args[0], scalar_namer).rstrip("!")
        return " | ".join(_render_annotation(a, scalar_namer).rstrip("!") for a in args)
    if typing.get_origin(annotation) is list:
        list_args: tuple[object, ...] = typing.get_args(annotation)
        (inner,) = list_args
        return f"[{_render_annotation(inner, scalar_namer)}]!"
    return f"{scalar_namer(annotation)}!"

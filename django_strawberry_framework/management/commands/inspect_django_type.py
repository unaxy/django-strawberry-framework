"""manage.py inspect_django_type - print a DjangoType's per-field GraphQL resolution table.

One row per selected Django field, in selection order: the field name and class, the GraphQL
type as the SDL prints it, its nullability, and a label naming what gave the field that type.

Type and nullability are read from the finalized Strawberry field that publishes the column,
so a ``Meta`` override or a consumer annotation shows as the schema publishes it, and
Strawberry's schema converter with graphql-core prints the type.

The ``type`` argument is a dotted object path (nested classes included), which is only
imported, or a bare name, which must match one registered type by its SDL name or its class
name. ``--schema module[:symbol]`` is imported first, which registers and finalizes the
project's types, and supplies the name converter and the scalars; without it the type must
already be finalized and the package's own naming and scalars apply.
"""

from typing import TYPE_CHECKING

from django.core.management.base import BaseCommand, CommandError, CommandParser
from strawberry import Schema
from strawberry.relay import GlobalID
from strawberry.schema.schema_converter import GraphQLCoreConverter
from strawberry.types.base import StrawberryList, StrawberryOptional, get_object_definition
from strawberry.types.field import UNRESOLVED
from strawberry.types.private import is_private
from typing_extensions import override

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
    call_method,
    class_namespace,
    is_class,
    is_concrete_field,
    is_str,
    optional_instance,
    require,
    require_instance,
)
from django_strawberry_framework.utils.relations import is_single_column_foreign_key
from django_strawberry_framework.utils.typing import peel_strawberry_containers

if TYPE_CHECKING:
    from strawberry.schema.name_converter import NameConverter

    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.relations import RelationKind
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

# One table line: field, django field type, graphql type, nullable, converter.
_ROW = "  {:<20} {:<20} {:<32} {:<10} {}"

# The relation kinds a type generates a field for; ``DjangoType`` refuses to generate a
# ``reverse_generic`` one.
_RELATION_KIND_LABELS: "dict[RelationKind, str]" = {
    "many": "M2M",
    "forward_single": "forward FK",
    "reverse_many_to_one": "reverse FK",
    "reverse_one_to_one": "reverse O2O",
    "generic": "generic relation",
}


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
                "naming configuration; required for bare names unless the process already imported it"
            ),
        )

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Import the schema (if given), resolve the type, and print its table row by row."""
        converter = _scalar_converter(optional_instance(options["schema"], str))
        names = converter.config.name_converter
        definition = _find_definition(require(options["type"], is_str), names)
        if not definition.finalized:
            raise CommandError(
                "finalize_django_types() has not run - pass --schema <your project schema "
                "dotted path> so all types register and finalize",
            )
        model = definition.model
        self.stdout.write(
            f"{_sdl_type_name(definition, names)}  (model: {model.__module__}.{model.__qualname__})",
        )
        self.stdout.write(
            _ROW.format("field", "django field type", "graphql type", "nullable", "converter"),
        )
        self.stdout.write(_ROW.format("-" * 20, "-" * 20, "-" * 32, "-" * 10, "-" * 20))
        for field in definition.selected_fields:
            cells = _published_cells(definition, field, converter)
            self.stdout.write(_ROW.format(field.name, type(field).__name__, *cells))


def _scalar_converter(selector: str | None) -> GraphQLCoreConverter:
    """Return a type converter with the ``--schema`` schema's config and scalars, else the package's.

    Never the schema's live converter: that one files every type it converts by name, so a
    type the schema does not publish would raise ``DuplicatedTypeName`` where it shares a
    published name.
    """
    if selector is None:
        config = strawberry_config()
        scalars = config.scalar_map
    else:
        schema = import_module_symbol_or_command_error(selector, default_symbol_name="schema")
        if not isinstance(schema, Schema):
            raise CommandError(f"--schema {selector!r} is not an instance of strawberry.Schema")
        config = schema.config
        # Already merged: Strawberry's defaults, the config's map and ``scalar_overrides``.
        scalars = schema.schema_converter.scalar_registry
    return GraphQLCoreConverter(
        config,
        scalar_overrides=scalars,
        scalar_map={},
        # Printing a converted object type never reads its fields, so this never runs.
        get_fields=lambda definition: definition.fields,
    )


def _find_definition(type_name: str, names: "NameConverter") -> "DjangoTypeDefinition":
    """Return the registered definition a dotted object path or a bare type name selects.

    A dotted path is never retried as a name, so an import error inside the consumer's module
    is reported as itself. A bare name two types share is refused: taking the first would
    depend on import order.
    """
    if "." in type_name:
        target = import_string_or_command_error(type_name)
        if not (is_class(target) and issubclass(target, DjangoType)):
            raise CommandError(f"{type_name} is not a DjangoType subclass")
        definition = registry.get_definition(target)
        if definition is None:
            raise CommandError(
                f"{target.__name__} is not a registered DjangoType "
                "(a Meta-less abstract base never registers a definition)",
            )
        return definition
    matches = [
        definition
        for type_cls, definition in registry.iter_definitions()
        if type_name in (type_cls.__name__, _sdl_type_name(definition, names))
    ]
    if not matches:
        raise CommandError(
            f"{type_name} is not a registered DjangoType. Import the project schema first "
            "(pass --schema <your project schema dotted path>) or use a fully-dotted path.",
        )
    if len(matches) > 1:
        candidates = "\n".join(
            sorted(
                f"  - {d.origin.__module__}.{d.origin.__qualname__} (model {d.model.__name__})"
                for d in matches
            ),
        )
        raise CommandError(
            f"{type_name} is ambiguous - {len(matches)} registered types share this name.\n"
            f"Pass one of these fully-dotted object paths to disambiguate:\n{candidates}",
        )
    return matches[0]


def _sdl_type_name(definition: "DjangoTypeDefinition", names: "NameConverter") -> str:
    """Return the name ``names`` publishes the type under, or an undecorated type's declared name.

    Finalization is what decorates a type. Before it a type can inherit its parent's Strawberry
    definition, so only its own counts, and its declared name is what lets a bare name reach
    the refusal that says to finalize.
    """
    published = class_namespace(definition.origin).get("__strawberry_definition__")
    if published is None:
        return definition.graphql_type_name
    # ``from_type``, not a per-kind method, so a converter overriding it decides this name too.
    return require_instance(call_method(names, "from_type", published), str)


def _published_cells(
    definition: "DjangoTypeDefinition",
    field: "ModelField",
    converter: GraphQLCoreConverter,
) -> tuple[str, str, str]:
    """Return the GraphQL type, nullability and converter cells of one selected field.

    The first of these the type has answers: the ``relay.Node`` interface's ``id`` for a
    suppressed key, the connection a connection-only relation is published as, the field of the
    column's own name.
    """
    published = get_object_definition(definition.origin, strict=True)
    own = published.get_field(field.name)
    if own is not None and is_private(own.type):
        # Strawberry sees a private annotation written as a string only once it evaluates it,
        # so the field stays on the type and the schema build drops it.
        own = None
    connections = definition.relation_connections or {}
    connection = next(
        (f for f in published.fields if connections.get(f.python_name) == field.name),
        None,
    )
    if _is_suppressed_relay_pk(
        definition.origin,
        definition.interfaces,
        definition.model,
        field,
        # A consumer annotation keeps the key its own row only when it publishes a field:
        # beside a private one (``relay.NodeID[...]``) the interface's ``id`` stands.
        frozenset() if own is None else definition.consumer_authored_fields,
    ):
        field_type, label = GlobalID, "relay.Node id"
    elif connection is not None and field.name not in definition.origin.__annotations__:
        # Connection-only: the type annotates no field of the relation's own name, so one it
        # publishes is an interface's or a parent type's.
        field_type = connection.type
        label = f"{_relation_label(definition, field)} (connection-only)"
    elif own is not None:
        field_type = own.type
        if field_type is UNRESOLVED:
            raise CommandError(
                f"{definition.origin.__name__}.{field.name} is a consumer-authored field whose "
                "annotation is an unresolved Strawberry forward reference; "
                "finalize_django_types() does not force forward-reference resolution. Pass "
                "--schema <your project schema dotted path> so the schema is constructed (which "
                "resolves the reference), or make the referenced type importable at the "
                "annotation's module scope, then re-run.",
            )
        label = _converter_label(definition, field, field_type)
    else:
        return "-", "-", "(not a GraphQL field)"
    if isinstance(field_type, StrawberryOptional):
        nullable = "yes"
    elif isinstance(field_type, StrawberryList):
        nullable = "no (list)"
    else:
        nullable = "no"
    return _graphql_type(converter, field_type), nullable, label


def _graphql_type(converter: GraphQLCoreConverter, field_type: object) -> str:
    """Print the SDL type reference (``[Book!]!``) the schema converter builds for a field type.

    A leaf the converter has no scalar for (a project ``extra_scalar_map`` entry inspected
    without ``--schema``) prints its declared name, else its text, inside the same wrappers.
    """
    try:
        return str(call_method(converter, "from_maybe_optional", field_type))
    except TypeError:
        if isinstance(field_type, StrawberryOptional):
            return _graphql_type(converter, field_type.of_type).removesuffix("!")
        if isinstance(field_type, StrawberryList):
            return f"[{_graphql_type(converter, field_type.of_type)}]!"
        if is_class(field_type):
            return f"{field_type.__name__}!"
        # Read statically: ``dict[str, int]`` answers ``__name__`` with its origin's.
        declared = introspection.mro_attr(field_type, "__name__")
        return f"{declared if is_str(declared) else field_type}!"


def _converter_label(
    definition: "DjangoTypeDefinition",
    field: "ModelField",
    field_type: object,
) -> str:
    """Name what gave a published field its type: the consumer, a relation, or a converter.

    A consumer's field names each way it was authored; ``name: str = strawberry.field(...)``
    is both.
    """
    name = field.name
    if name in definition.consumer_authored_fields:
        sources: list[str] = []
        if name in (
            definition.consumer_annotated_scalar_fields
            | definition.consumer_annotated_relation_fields
        ):
            sources.append("annotation")
        # A relation assigned a field with no resolver keeps its options in ``relation_options``.
        if name in definition.relation_options or name in (
            definition.consumer_assigned_scalar_fields
            | definition.consumer_assigned_relation_fields
        ):
            sources.append("strawberry.field")
        kind = "relation" if field.is_relation else "scalar"
        return f"consumer {' + '.join(sources)} ({kind})"
    if field.is_relation:
        return _relation_label(definition, field)
    # Every ``ForeignObjectRel`` is a relation, so what is left is a column.
    column = require(field, is_concrete_field)
    if _field_output_type_for(column) is not None:
        # The published class, since ``Meta.filesystem_path_fields`` swaps the map's.
        _depth, output = peel_strawberry_containers(field_type)
        return f"convert_field_output -> {introspection.name(output)}"
    return _scalar_route_label(column)


def _relation_label(definition: "DjangoTypeDefinition", field: "ModelField") -> str:
    """Name a generated relation by its kind; only a ``ForeignKey`` links through its own column."""
    kind = definition.field_map[field.name].relation_kind
    if kind == "forward_single" and not is_single_column_foreign_key(field):
        return "relation: forward ForeignObject"
    return f"relation: {_RELATION_KIND_LABELS[kind]}"


def _scalar_route_label(field: "ConcreteField") -> str:
    """Name the ``convert_scalar`` arm that converted ``field``, from ``scalar_route``.

    A ``SCALAR_MAP`` row is named by the matched MRO ancestor (spec-029 Decision 4), so a
    consumer subclass of ``TextField`` reads ``SCALAR_MAP[TextField]``.
    """
    generated = generated_output_field(field)
    if generated is not None:
        return f"GeneratedField -> {_scalar_route_label(generated)}"
    route = scalar_route(field)
    if isinstance(route, ArrayRoute):
        return f"ArrayField -> list[{_scalar_route_label(route.element)}]"
    if isinstance(route, HStoreRoute):
        return "HStoreField -> JSON"
    return "choice enum" if route.choices else f"SCALAR_MAP[{route.key.__name__}]"

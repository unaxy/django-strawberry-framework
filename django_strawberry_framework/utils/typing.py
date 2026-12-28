"""Async-callable detection and type-unwrapping helpers for Strawberry and GraphQL types.

Strawberry wraps a resolved field type in ``StrawberryContainer`` layers
(``StrawberryList`` / ``StrawberryOptional``); the bounded peel lives here so
the optimizer and schema factories do not grow parallel unwrap loops.
graphql-core's own wrapper stacks are peeled by its ``get_named_type``;
``unwrap_non_null`` is its ``get_nullable_type`` typed for the package's callers.

Also home to the partial-aware async predicate the public field factories
and the GlobalID-callable validator share:

- ``is_async_callable`` -- coroutine-callable (``async def`` / async ``__call__``).
  An ``async def`` that ``yield``s is intentionally False here; the field
  wrappers classify that shape by VALUE at resolve time (the shared
  async-only-iterable route), not by declared shape.
- ``is_marked_coroutine_function`` -- asgiref's detector, the one Django uses to
  decide whether to ``await`` a view or a middleware, so it also reads a sync
  callable marked by ``markcoroutinefunction``.

And to the brittle Strawberry-private ``_strawberry_schema`` / ``.config``
accessors (``strawberry_schema_from_info`` / ``schema_config_from_info``): the
optimizer middleware, nested planner, and connection window helpers all need
the same dig from plan-time graphql-core ``info`` and resolve-time Strawberry
``Info``.

And to the published-name readers (``published_argument`` /
``published_python_name``): a request-time reader learns the name the
executing schema published for a field, an argument or an input field from the
graphql-core maps Strawberry built, keyed by the published name and
back-referenced to the Strawberry definition, never by running the schema's
``NameConverter`` again.

``variable_names`` reads the variables a value AST references.
"""

import functools
import inspect
import operator
from typing import TYPE_CHECKING, Any, TypeGuard, TypeVar

from asgiref.sync import iscoroutinefunction
from django.db.models import Field
from django.db.models.options import Options
from graphql import GraphQLList, ListValueNode, ObjectValueNode, VariableNode
from strawberry.schema import Schema
from strawberry.schema.schema_converter import GraphQLCoreConverter
from strawberry.types.base import StrawberryContainer, StrawberryList
from typing_extensions import Never

from django_strawberry_framework.exceptions import ConfigurationError

from ._narrowing import class_namespace, optional_instance, read_attr

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Iterator, Mapping
    from typing import TypeAlias

    from django.db import models
    from graphql import (
        GraphQLArgument,
        GraphQLEnumType,
        GraphQLField,
        GraphQLFieldMap,
        GraphQLInputField,
        GraphQLInputFieldMap,
        GraphQLInputObjectType,
        GraphQLInterfaceType,
        GraphQLNamedType,
        GraphQLObjectType,
        GraphQLResolveInfo,
        GraphQLScalarType,
        GraphQLType,
        GraphQLUnionType,
        ValueNode,
    )
    from strawberry import Info
    from strawberry.schema.config import StrawberryConfig
    from strawberry.types.base import StrawberryType
    from typing_extensions import TypeIs

    # The package's shared type aliases (type-checking only, except the two the ``else:``
    # arm binds to their bare classes).
    #: A concrete or forward-relation model field. The getter type is covariant,
    #: so ``object`` covers every column's read type.
    # basedpyright: the contravariant setter type varies by field class. This
    # read-oriented alias leaves it unconstrained with ``Any``.
    ConcreteField: TypeAlias = models.Field[Any, object]  # pyright: ignore[reportExplicitAny]
    #: Every field ``Model._meta.get_field`` / ``get_fields`` returns: a
    #: ``ConcreteField`` or a reverse ``ForeignObjectRel`` (django-stubs' own
    #: ``_AnyField``).
    ModelField: TypeAlias = ConcreteField | models.ForeignObjectRel
    #: A forward ``ForeignKey`` / ``OneToOneField``, parametrized as ``ConcreteField``
    #: is: a cascadable edge, or a join's link column.
    # basedpyright: the stub's contravariant setter parameter, as for ``ConcreteField``
    ForeignKeyField: TypeAlias = models.ForeignKey[Any, object]  # pyright: ignore[reportExplicitAny]
    #: Both resolver ``info`` flavors: the resolve-time Strawberry ``Info`` and the
    #: plan-time graphql-core ``GraphQLResolveInfo``.
    EitherInfo: TypeAlias = Info[object, object] | GraphQLResolveInfo[object]
    #: Any model's ``Options``.
    _OptionsAny: TypeAlias = Options[models.Model]
    #: Any model field, its set and get types unread.
    _FieldAny: TypeAlias = Field[Never, object]

    #: What a ``GraphQLNonNull`` wraps: graphql-core's ``GraphQLNullableType``, with
    #: the list member it leaves bare parametrized by ``GraphQLList``'s own bound.
    _GraphQLNullableType: TypeAlias = (
        GraphQLScalarType
        | GraphQLObjectType
        | GraphQLInterfaceType
        | GraphQLUnionType
        | GraphQLEnumType
        | GraphQLInputObjectType
        | GraphQLList[GraphQLType]
    )

    def graphql_fields(_owner: GraphQLObjectType | GraphQLInterfaceType, /) -> GraphQLFieldMap:
        """Return an object or interface type's ``fields``, by name.

        graphql-core declares the property ``GraphQLFieldMap`` but builds it in its own
        ``cached_property``, which the checker reads as ``Any``.
        """
        ...

    def graphql_input_fields(_owner: GraphQLInputObjectType, /) -> GraphQLInputFieldMap:
        """Return an input object type's ``fields``, by name (as ``graphql_fields`` does)."""
        ...

else:
    graphql_fields = operator.attrgetter("fields")
    graphql_input_fields = operator.attrgetter("fields")
    # ``Options`` and ``Field`` have no ``__class_getitem__`` at runtime: each hint stays the class.
    _OptionsAny = Options
    _FieldAny = Field

__all__ = (
    "MAX_TYPE_WRAPPER_DEPTH",
    "call_forwarded",
    "definition_backref",
    "graphql_fields",
    "graphql_input_fields",
    "graphql_type_of",
    "is_async_callable",
    "is_graphql_list",
    "is_marked_coroutine_function",
    "object_result",
    "peel_strawberry_containers",
    "published_argument",
    "published_argument_wire_name",
    "published_python_name",
    "return_type_of",
    "schema_config_from_info",
    "strawberry_schema_from_info",
    "unwrap_non_null",
    "variable_names",
    "wrapped_resolver",
)

_T = TypeVar("_T")


def object_result(call: "Callable[..., object]", /, *args: object, **kwargs: object) -> object:
    """Return ``call(*args, **kwargs)`` as the ``object`` it is, whatever its stub declares.

    For an upstream method a stub types ``-> Any``, or a class whose constructor no stub
    describes: the result is narrowed like any other value the package did not build.
    """
    return call(*args, **kwargs)


def call_forwarded(
    method: "Callable[..., _T]",
    args: tuple[object, ...],
    kwargs: "Mapping[str, object]",
) -> _T:
    """Forward positional and keyword arguments to the installed callable.

    Variadic overrides, keyword mappings from consumer hooks such as ``get_form_kwargs``
    and ``get_serializer_kwargs``, and public passthrough APIs use the callable's
    runtime signature. A passthrough can add a package-owned argument before forwarding,
    as ``strawberry_config`` does with the merged scalar map. Use explicit arguments
    for calls with a known signature that the package constructs in full.
    """
    return method(*args, **kwargs)


def strawberry_schema_from_info(info: object) -> "Schema | None":
    """Return the Strawberry ``Schema`` behind either info flavor; ``None`` if it has none.

    Centralizes the brittle Strawberry-private ``_strawberry_schema`` contract for
    the resolver-info path. Caller treats ``None`` as "no schema available,
    nothing to look up." A ``_strawberry_schema`` other than a Strawberry
    ``Schema`` raises ``TypeError``: only Strawberry files that slot.
    """
    schema = read_attr(info, "schema", None)
    # A Strawberry ``Info`` already names the Strawberry ``Schema``.
    if isinstance(schema, Schema):
        return schema
    # A graphql-core ``GraphQLResolveInfo`` names the graphql-core schema, on which
    # Strawberry's ``Schema.__init__`` files itself as ``_strawberry_schema``.
    return optional_instance(read_attr(schema, "_strawberry_schema", None), Schema)


def schema_config_from_info(info: object) -> "StrawberryConfig | None":
    """Return StrawberryConfig from plan-time graphql-core or resolve-time Info.

    The config of the Strawberry ``Schema`` behind either info flavor
    (``strawberry_schema_from_info``): ``info.schema`` itself on a Strawberry
    ``Info``, ``info.schema._strawberry_schema`` on the optimizer middleware /
    nested planner's graphql-core info. Returns ``None`` when the info has no
    Strawberry schema; callers decide whether that means "engine default"
    (``None`` into ``SliceMetadata``) or a terminal numeric default
    (``resolve_relay_max_results``).
    """
    schema = strawberry_schema_from_info(info)
    return None if schema is None else schema.config


def variable_names(value_node: "ValueNode") -> "Iterator[str]":
    """Yield the name of every variable a value AST references, iteratively."""
    stack = [value_node]
    while stack:
        node = stack.pop()
        if isinstance(node, VariableNode):
            yield node.name.value
        elif isinstance(node, ListValueNode):
            stack.extend(node.values)
        elif isinstance(node, ObjectValueNode):
            stack.extend(field.value for field in node.fields)


def published_argument(
    info: "Info[object, object]",
    parameter_name: str,
) -> "tuple[str, GraphQLArgument] | None":
    """Return the ``(wire name, GraphQLArgument)`` the executing schema published for a parameter.

    The executing schema's ``GraphQLField.args`` map is keyed by published wire name.
    Strawberry stores the source argument under ``DEFINITION_BACKREF`` in each entry's
    ``extensions``. Input field maps carry equivalent source metadata. Read the map
    to recover the client's spelling without invoking the schema's ``NameConverter``.

    Match the back-reference by Python name. Strawberry's ``ConnectionExtension.apply``
    appends fresh pagination argument declarations when shared fields are reused in
    a schema build, so ``Info.get_argument_definition`` can return a different object
    from the one back-referenced by the executing schema's map.

    ``None`` when ``info`` carries no executable-schema metadata (a direct-call
    stub) or its field declares no ``parameter_name``, so the caller keeps the
    spelling it already has. A declared parameter the executable schema did not
    publish is a ``ConfigurationError``.
    """
    try:
        # A direct-call stub carries no argument-definition resolver.
        get_arg_def = info.get_argument_definition
    except AttributeError:
        return None
    if get_arg_def(parameter_name) is None:
        return None
    # A direct-call stub carries no graphql-core info either.
    raw_info: GraphQLResolveInfo[object] | None = getattr(info, "_raw_info", None)
    if raw_info is None:
        return None
    published_args = graphql_fields(raw_info.parent_type)[raw_info.field_name].args
    for wire_name, graphql_argument in published_args.items():
        if published_python_name(graphql_argument) == parameter_name:
            return wire_name, graphql_argument
    raise ConfigurationError(
        f"Argument {parameter_name!r} on {raw_info.field_name} has a definition but no "
        "published wire name in the executable schema.",
    )


def published_argument_wire_name(
    info: "Info[object, object]",
    parameter_name: str,
    default: str,
) -> str:
    """Return the wire name the executing schema published for a parameter, else ``default``.

    The name half of ``published_argument``, for a caller that keys an error to the
    argument a client sent. ``default`` answers where ``published_argument`` answers
    ``None`` (a direct-call stub, or a field that declares no ``parameter_name``): the
    spelling the default ``NameConverter`` would have published.
    """
    published = published_argument(info, parameter_name)
    return default if published is None else published[0]


def published_python_name(
    owner: "GraphQLField | GraphQLArgument | GraphQLInputField",
) -> str | None:
    """Return the Python name a published field, argument or input field was built from.

    ``GraphQLCoreConverter.from_field`` / ``from_argument`` / ``from_input_field``
    file the ``StrawberryField`` / ``StrawberryArgument`` under
    ``DEFINITION_BACKREF``, so the Python name survives whatever wire name the
    schema's converter gave it: the one key a request-time reader shares with
    the declaration (a write decode walks the input dataclass by attr; Relay
    declares ``edges`` / ``first`` by Python name). ``None`` for an entry
    Strawberry did not convert, such as graphql-core's introspection meta-fields.
    """
    python_name = read_attr(definition_backref(owner), "python_name", None)
    return python_name if isinstance(python_name, str) else None


def definition_backref(
    owner: "GraphQLField | GraphQLArgument | GraphQLInputField | GraphQLNamedType",
) -> object:
    """Return the Strawberry definition Strawberry filed on ``owner``, or ``None``."""
    extensions: Mapping[str, object] = owner.extensions
    return extensions.get(GraphQLCoreConverter.DEFINITION_BACKREF)


def wrapped_resolver(field: "GraphQLField | None") -> object:
    """Return the function a built field's Strawberry resolver wraps, or ``None``.

    The ``base_resolver.wrapped_func`` of the ``StrawberryField`` filed under
    ``DEFINITION_BACKREF``: the function a package field factory stamps with its
    marker. ``None`` for a missing field or one with no resolver.
    """
    backref = None if field is None else definition_backref(field)
    return read_attr(read_attr(backref, "base_resolver", None), "wrapped_func", None)


# Maximum wrapper layers for the callable and Strawberry container peels. A leaf
# at exactly this depth succeeds. Longer chains raise, and the cap terminates cycles.
MAX_TYPE_WRAPPER_DEPTH = 64


def _callable_inspection_target(value: object) -> object:
    """Unwrap ``partial`` / ``staticmethod`` layers for the async predicates.

    Lets ``is_async_callable`` see every supported wrapper shape without
    drift between them. ``partial`` flattens nested partials at
    construction (``partial(partial(f)).func is f``), but a staticmethod descriptor
    can contain a partial, so peel both wrapper kinds until the callable target is
    reached. This handles both ``partial(staticmethod_obj)`` and
    ``staticmethod(partial(callable_instance))``.

    A leaf at exactly ``MAX_TYPE_WRAPPER_DEPTH`` layers succeeds. A longer chain
    raises ``RuntimeError``. The same cap terminates cycles.
    """
    target = value
    for _ in range(MAX_TYPE_WRAPPER_DEPTH + 1):
        if not isinstance(target, (functools.partial, staticmethod)):
            return target
        target = target.func if isinstance(target, functools.partial) else target.__func__
    raise RuntimeError(
        f"_callable_inspection_target: callable wrapper stack exceeded "
        f"{MAX_TYPE_WRAPPER_DEPTH} layers; the wrapper chain is likely cyclic or corrupt.",
    )


def is_async_callable(
    value: object,
) -> TypeGuard["Callable[..., Coroutine[object, Never, object]]"]:
    """Return whether the callable or its effective call target is a coroutine function.

    Peel ``functools.partial`` and raw ``staticmethod`` wrappers before testing
    the target. ``inspect.iscoroutinefunction`` already handles a partial of a
    plain coroutine function. Peeling also exposes callable instances and raw
    static method descriptors referenced inside a class body.

    Inspect the ``__call__`` selected by the target's type MRO for callable
    instances and classes with an asynchronous metaclass call. Read the underlying
    function when the selected entry is a ``staticmethod`` or ``classmethod``.
    A raw ``classmethod`` passed as ``value`` is outside the callable contract.

    A synchronous callable can return a coroutine without being classified as
    async. Field wrappers handle async-generator functions by inspecting the
    iterable returned when the field resolves.
    """
    target = _callable_inspection_target(value)
    if inspect.iscoroutinefunction(target):
        return True
    # Python selects the special method on the target's type MRO. For a class
    # target that selects its metaclass's call method.
    call = next(
        (
            namespace["__call__"]
            for namespace in map(class_namespace, type(target).__mro__)
            if "__call__" in namespace
        ),
        None,
    )
    if issubclass(type(call), (staticmethod, classmethod)):
        call = read_attr(call, "__func__")
    return inspect.iscoroutinefunction(call)


# basedpyright: a guard replaces the caller's type, and awaiting the narrowed callable must still
# give the caller its own result type (a view's ``HttpResponseBase``); the coroutine's parameters
# stay ``Any`` as in typeshed's own guard, where ``object`` would refuse that result
def is_marked_coroutine_function(
    value: object,
) -> TypeGuard["Callable[..., Coroutine[Any, Any, Any]]"]:  # pyright: ignore[reportExplicitAny]
    """Return whether Django's own coroutine detector reads ``value`` as async.

    asgiref's ``iscoroutinefunction`` is ``inspect.iscoroutinefunction`` from
    Python 3.12 and the only detector that reads ``markcoroutinefunction`` below it,
    which is how Django decides whether to ``await`` a view or a middleware.
    """
    # basedpyright: asgiref binds ``inspect.iscoroutinefunction`` from 3.12 and asyncio's on 3.10
    # and 3.11, where the runtime does not deprecate it; typeshed marks asyncio's deprecated from
    # 3.11 and the checker types asgiref's name as asyncio's
    return iscoroutinefunction(value)  # pyright: ignore[reportDeprecated]


if TYPE_CHECKING:

    def is_graphql_list(_value: object, /) -> TypeIs[GraphQLList[GraphQLType]]:
        """Return whether the value is a graphql-core ``GraphQLList`` (its item read as ``GraphQLType``)."""
        ...

    def unwrap_non_null(_gql_type: _T, /) -> _T | _GraphQLNullableType:
        """Peel one ``GraphQLNonNull`` layer; leave a list wrapper in place.

        graphql-core's ``get_nullable_type``, typed for the package's callers: its
        overloads reject a bare ``GraphQLType`` and its return reads as partially
        Unknown. One peel is the whole peel, since ``GraphQLNonNull`` refuses to wrap
        another ``GraphQLNonNull``. The resource policy's list-vs-connection
        classification reads the ``GraphQLList`` this leaves in place.
        """
        ...

else:
    from graphql import get_nullable_type as unwrap_non_null

    # The class's own ``__instancecheck__``: one check per walked value with no extra frame.
    is_graphql_list = GraphQLList.__instancecheck__


def graphql_type_of(
    definition: "GraphQLField | GraphQLArgument | GraphQLInputField",
) -> "GraphQLType":
    """Return a field / argument / input field definition's ``type``.

    graphql-core spells ``GraphQLOutputType`` / ``GraphQLInputType`` with the bare
    generic ``GraphQLList``, so every ``definition.type`` read is partially Unknown
    to the checker; this reads it once as the ``GraphQLType`` it is.
    """
    # basedpyright: graphql-core's GraphQLOutputType / GraphQLInputType unions list the bare
    # generic GraphQLList, so the attribute reads as partially Unknown
    return definition.type  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def return_type_of(info: "GraphQLResolveInfo[object]") -> "GraphQLType":
    """Return ``info.return_type`` as the ``GraphQLType`` it is (see ``graphql_type_of``)."""
    # basedpyright: graphql-core's GraphQLOutputType union lists the bare generic GraphQLList,
    # so the attribute reads as partially Unknown
    return info.return_type  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def peel_strawberry_containers(
    strawberry_type: _T,
) -> "tuple[int, _T | StrawberryType | type[object]]":
    """Return the list depth and the unchanged resolved leaf of a Strawberry field type.

    Only ``StrawberryList`` increments the depth. ``StrawberryOptional`` and
    ``StrawberryMaybe`` peel without counting, so ``list[ID] | None`` peels to
    ``(1, ID)``. Checking ``StrawberryContainer`` protects concrete leaf classes
    that expose an unrelated ``of_type`` attribute.

    A chain past ``MAX_TYPE_WRAPPER_DEPTH`` layers, a cycle included, raises ``RuntimeError``.
    """
    peeled: _T | StrawberryType | type[object] = strawberry_type
    depth = 0
    for _ in range(MAX_TYPE_WRAPPER_DEPTH + 1):
        if not isinstance(peeled, StrawberryContainer):
            return depth, peeled
        if isinstance(peeled, StrawberryList):
            depth += 1
        peeled = peeled.of_type

    raise RuntimeError(
        f"peel_strawberry_containers: `of_type` container stack exceeded "
        f"{MAX_TYPE_WRAPPER_DEPTH} layers; the type chain is likely cyclic or corrupt.",
    )

"""``DjangoResourcePolicyExtension`` - the request-side enforcement of ``ResourcePolicy``.

Spec: ``docs/SPECS/spec-047-resource_policy-0_0_14.md``.

This module charges the bounds a document and its argument values are held to; the
row and page-size bounds and the deadline are enforced at the fields, through
``resource_policy.py``. ``DjangoSchema`` builds the extension for every operation, and the
consumer of a plain ``strawberry.Schema`` installs it.

Two charges, in the order a request meets them:

1. **The text scan** (``on_operation``, :func:`scan_document_text`). One lexer sweep over
   the raw document charges its tokens, names and structural nesting before the parse,
   because graphql-core's parser recurses (spec-047 Decision 3).
2. **The walk** (``on_parse``, :func:`charge_document`). One iterative walk over the parsed
   document charges its expanded shape and every value validation would convert, before
   anything is validated (spec-047 Decision 4).

The walk publishes its rejection, which a transport renders like a validation error. The
scan raises, because a published error does not stop a parse, and a streamed operation it
refuses ends with no error entry (spec-047 Decision 11).
"""

from __future__ import annotations

from collections import ChainMap
from typing import TYPE_CHECKING

import graphql
from django.core.files import File
from graphql import (
    DirectiveNode,
    FieldNode,
    FloatValueNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLInputObjectType,
    GraphQLList,
    InlineFragmentNode,
    IntValueNode,
    ListValueNode,
    Node,
    ObjectValueNode,
    OperationDefinitionNode,
    OperationType,
    Undefined,
    ValueNode,
    VariableNode,
    Visitor,
    get_named_type,
    is_composite_type,
    is_input_object_type,
    is_leaf_type,
    visit,
)
from graphql.error import GraphQLSyntaxError
from graphql.language.lexer import Lexer
from graphql.language.source import Source
from graphql.language.token_kind import TokenKind
from graphql.utilities import value_from_ast_untyped
from graphql.utilities.type_info import TypeInfo, TypeInfoVisitor
from strawberry.file_uploads import Upload
from strawberry.relay import Connection, GlobalID
from strawberry.scalars import ID
from strawberry.schema import Schema
from strawberry.types.scalar import ScalarWrapper
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.fields import MUTATION_CLASS_MARKER
from django_strawberry_framework.resource_policy import (
    DEFAULT_RESOURCE_POLICY,
    ResourceLimitExceeded,
    ResourcePolicy,
    admission_rejection,
    budget_resume_binding,
    policy_from_info,
    record_admission_rejection,
    resource_budget,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_class,
    is_list_or_tuple,
    is_mapping,
    is_real_instance,
    is_str,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.inputs import RELATION_MULTI
from django_strawberry_framework.utils.policies import carried_policy
from django_strawberry_framework.utils.typing import (
    definition_backref,
    graphql_input_fields,
    graphql_type_of,
    is_graphql_list,
    published_python_name,
    unwrap_non_null,
    variable_names,
    wrapped_resolver,
)

from .operation_state import OperationState, _OperationBoundExtension

#: graphql-core's ``value_from_ast_untyped``: typed ``Any``; it is the Python value a
#: literal (or the variable it names) spells.
_value_from_ast: Callable[..., object] = value_from_ast_untyped

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from graphql import (
        ArgumentNode,
        DocumentNode,
        ExecutableDefinitionNode,
        GraphQLArgument,
        GraphQLField,
        GraphQLNamedType,
        GraphQLSchema,
        GraphQLType,
        SelectionNode,
        VariableDefinitionNode,
    )

    from django_strawberry_framework.utils.inputs import InputFieldSpec

    #: One stack entry of ``_ValueBudget.charge``, which says what each part is.
    _ValueFrame = tuple[
        GraphQLType | None,
        object,
        int,
        InputFieldSpec | None,
        Mapping[str, InputFieldSpec] | None,
    ]

__all__ = ("DjangoResourcePolicyExtension",)


#: Structural delimiter families (opening tokens, closing tokens) that define
#: nesting levels. Counting all three bracket families - not just selection-set
#: braces - is deliberate: the scan runs before the parse, where the only thing
#: distinguishing an argument list from a selection set is the bracket itself,
#: and the parser recurses on every one of them.
_OPEN_TOKEN_KINDS = frozenset((TokenKind.BRACE_L, TokenKind.PAREN_L, TokenKind.BRACKET_L))
_CLOSE_TOKEN_KINDS = frozenset((TokenKind.BRACE_R, TokenKind.PAREN_R, TokenKind.BRACKET_R))


# The Relay names below are Python names, the ones Strawberry's declarations carry
# (``strawberry.relay``'s ``Connection`` / ``Edge`` and its connection arguments,
# ``relay.py::DjangoNodesField``). Each is read off a published entry through
# ``utils/typing.py::published_python_name``, so a schema whose ``NameConverter``
# publishes them under other wire names is classified the same way.

#: The argument that marks a Relay node-refetch id list (``nodes(ids: [ID!]!)``).
_NODE_IDS_ARGUMENT = "ids"

#: A connection's own list field, which ``_collection_rows`` exempts.
_CONNECTION_LIST_FIELD = "edges"

#: The connection arguments that name a page size (``_collection_rows``).
_PAGE_SIZE_ARGUMENTS = frozenset({"first", "last"})


def scan_document_text(policy: ResourcePolicy, query: str | None) -> None:
    """Charge a raw document's tokens, names and structural nesting, before it is parsed.

    The whole document is charged, the operations the request did not name included: the
    parse and validation read all of it, and no operation is identified until the parse
    has finished.

    Each token is charged as it is read, so a document that passes a bound before its
    first malformed token is refused on the bound. Otherwise the lexer's error is
    swallowed here and the parse reports it: raised from here, it would end a streamed
    operation with no error entry.

    ``depth`` is a running bracket balance, which is the nesting depth of a balanced
    document; the parse refuses any other that the scan admits.

    A query that is not text is not scanned. Both HTTP views refuse one before the
    extension runs; a WebSocket hands it over as it came.
    """
    if not isinstance(query, str):
        return
    lexer = Lexer(Source(query))
    tokens = 0
    depth = 0
    try:
        while (token := lexer.advance()).kind is not TokenKind.EOF:
            # The scan only reads ahead: unlinked, a token is freed as the next is read, and
            # only one a comment follows waits for the garbage collector.
            token.prev = None
            tokens += 1
            policy.check(
                "max_document_tokens",
                tokens,
                "the document carries more lexical tokens than the policy allows",
            )
            if token.kind is TokenKind.NAME:
                policy.check(
                    "max_name_bytes",
                    token.end - token.start,
                    "a name in the document is longer than the policy allows",
                )
            elif token.kind in _OPEN_TOKEN_KINDS:
                depth += 1
                policy.check(
                    "max_depth",
                    depth,
                    "the document nests deeper than the policy allows",
                )
            elif token.kind in _CLOSE_TOKEN_KINDS:
                depth -= 1
    except GraphQLSyntaxError:
        return


def _mutation_input_specs(field_def: GraphQLField | None) -> Mapping[str, InputFieldSpec] | None:
    """Return the bound mutation's per-input-field spec map, or ``None``.

    The write flavors stash the specs on their mutation class (``_input_field_specs``),
    which the field's resolver carries (``mutations/fields.py::MUTATION_CLASS_MARKER``). A
    spec says which input fields hold relations, whatever scalar their ids render as, and
    the request-time decode reads the same records (spec-047 Decision 4).

    ``None`` where there are none, as for every field that is no package-generated
    mutation; its lists are classified without them.

    The map is keyed by the input attr (``spec.input_attr``), and a wire field is traced to
    it through ``utils/typing.py::published_python_name``. A name would not do: the specs
    are recorded at bind, and a consumer field declared without ``name=`` is named later,
    by the executing schema's converter.
    """
    mutation_cls = getattr(wrapped_resolver(field_def), MUTATION_CLASS_MARKER, None)
    # The marker is stamped by ``mutations/fields.py::DjangoMutationField`` with a
    # package mutation class, which declares ``_input_field_specs`` (``mutations/sets.py``).
    specs: Sequence[InputFieldSpec] | None = getattr(mutation_cls, "_input_field_specs", None)
    if not specs:
        return None
    return {spec.input_attr: spec for spec in specs}


def _nested_specs_map(spec: InputFieldSpec | None) -> Mapping[str, InputFieldSpec] | None:
    """Return the field-spec map of a NESTED input's own fields, or ``None``.

    A serializer nested-serializer field records its nested rows' own reverse
    map on the enclosing field's spec (``InputFieldSpec.nested_specs``), so a
    relation list one level down - a nested ``altBranches`` raw-pk list - is
    classified by the same bind signal as a top-level one, keyed by attr as
    ``_mutation_input_specs`` is. ``None`` for every non-nested field, which is
    every field of every non-serializer flavor.
    """
    nested: tuple[InputFieldSpec, ...] | None = getattr(spec, "nested_specs", None)
    if not nested:
        return None
    return {nested_spec.input_attr: nested_spec for nested_spec in nested}


class _ValueBudget:
    """Running charges for one request's argument values.

    One instance per document walk, whatever operations the document holds. A container
    is charged in full at every reference to it (spec-047 Decision 4).
    """

    def __init__(self, policy: ResourcePolicy, graphql_schema: GraphQLSchema) -> None:
        self.policy: ResourcePolicy = policy
        self.upload_scalar: GraphQLNamedType | None = _bound_scalar(graphql_schema, Upload)
        self.id_scalars: tuple[GraphQLNamedType | None, ...] = (
            _bound_scalar(graphql_schema, ID),
            _bound_scalar(graphql_schema, GlobalID),
        )
        self.nodes: int = 0
        self.relation_ids_total: int = 0
        self.relation_ids_this_field: int = 0
        self.upload_count: int = 0
        self.upload_bytes: int = 0

    def begin_mutation_field(self) -> None:
        """Reset the per-mutation-field relation-id counter.

        Called as each top-level mutation field is entered, so
        ``max_relation_ids_per_mutation`` bounds one write and ``max_relation_ids_total``
        the request that batches several, and before each default charged at its
        definition, which belongs to no field.
        """
        self.relation_ids_this_field = 0

    def charge(
        self,
        input_type: GraphQLType | None,
        value: object,
        *,
        in_mutation: bool,
        node_ids: bool,
        variables: Mapping[str, object] | None = None,
        specs: Mapping[str, InputFieldSpec] | None = None,
    ) -> None:
        """Charge one argument's whole value tree against every value bound, iteratively.

        ``value`` is a literal AST or a Python value. A literal list or input object is
        walked member by member, so every field the request spelled is charged, a repeated
        name included: a name-keyed conversion would keep only the last. A variable
        reference resolves through ``variables`` as graphql-core's
        ``value_from_ast_untyped`` resolves it. ``variables`` is ``None`` where
        graphql-core coerces no variable, and a reference there is charged as ``None``.

        A null, and a variable with neither a value nor a default, is its own node and
        nothing more.

        ``node_ids`` says the value fills an argument Strawberry declared ``ids`` (Relay's
        node refetch), the one family no input type distinguishes. ``specs`` holds the
        bind specs of a generated mutation's input fields (``_mutation_input_specs``).

        A stack entry is one input node: its declared type, its value, the number of lists
        and input objects above it, the bind spec of the input field it fills, and the
        specs its own fields are looked up in. ``max_input_nodes`` bounds the entries the
        walk pops.
        """
        stack: list[_ValueFrame] = [
            (
                input_type,
                value,
                0,
                None,
                specs,
            ),
        ]
        while stack:
            node_type, node_value, depth, spec, spec_map = stack.pop()
            self.nodes += 1
            self.policy.check(
                "max_input_nodes",
                self.nodes,
                "the request's argument values carry more input nodes than the policy allows",
            )
            node_type = unwrap_non_null(node_type)
            if isinstance(node_value, VariableNode):
                node_value = None if variables is None else _value_from_ast(node_value, variables)
            if isinstance(node_value, ValueNode) and not isinstance(
                node_value,
                (ListValueNode, ObjectValueNode),
            ):
                # A number is charged unread: a literal is charged at every reference, and no
                # bound counts its digits.
                node_value = (
                    0
                    if isinstance(node_value, (IntValueNode, FloatValueNode))
                    else _value_from_ast(node_value)
                )
            if node_value is None or node_value is Undefined:
                continue
            # The common case first: a plain leaf needs none of the container tests below.
            if isinstance(node_value, (str, int, float)) and not is_graphql_list(node_type):
                self._charge_leaf(node_type, node_value)
                continue
            if is_graphql_list(node_type) and (
                isinstance(node_value, ObjectValueNode) or is_mapping(node_value)
            ):
                # graphql-core excludes mappings from its list iterables and coerces
                # either representation as one item. Replace this frame's value so
                # the current node is the synthetic list; its child then carries the
                # item's declared input-object type and this field's nested specs.
                node_value = [node_value]
            if (
                isinstance(node_value, (ListValueNode, ObjectValueNode))
                or is_list_or_tuple(node_value)
                or is_mapping(node_value)
            ):
                # An untyped container (inside a JSON-shaped scalar, or where its shape does
                # not match the declared type) belongs to no list family; its depth, width
                # and nodes are charged all the same.
                self._charge_container(
                    node_value,
                    stack,
                    node_type,
                    depth,
                    in_mutation=in_mutation,
                    node_ids=node_ids,
                    spec=spec,
                    spec_map=spec_map,
                )
                continue
            if is_graphql_list(node_type):
                # GraphQL coerces a bare value supplied for a list input into a
                # one-item list. That list is queued and charged as one, so the value
                # is counted here and again as the list's item.
                stack.append(
                    (
                        node_type,
                        [node_value],
                        depth,
                        spec,
                        spec_map,
                    ),
                )
                continue
            if is_real_instance(node_value, File):
                # Told by what it is: the scalar its position is typed as may not be
                # the one the schema binds ``Upload`` to.
                self._charge_file(node_value)
            else:
                self._charge_leaf(node_type, node_value)

    def _charge_container(
        self,
        value: ListValueNode
        | ObjectValueNode
        | list[object]
        | tuple[object, ...]
        | Mapping[object, object],
        stack: list[_ValueFrame],
        node_type: GraphQLType | None,
        depth: int,
        *,
        in_mutation: bool,
        node_ids: bool,
        spec: InputFieldSpec | None,
        spec_map: Mapping[str, InputFieldSpec] | None,
    ) -> None:
        """Charge a container's value depth, width and list family, and queue its members.

        The width of a literal is the number of members the request spelled, a repeated
        field name counted each time. A container under ``depth`` others is level
        ``depth + 1`` of its chain, whether or not it holds anything.
        """
        self.policy.check(
            "max_value_depth",
            depth + 1,
            "an argument value nests lists or input objects deeper than the policy allows",
        )
        if isinstance(value, ObjectValueNode) or is_mapping(value):
            entries: Iterable[tuple[object, object]]
            if isinstance(value, ObjectValueNode):
                fields = value.fields
                entries = ((field.name.value, field.value) for field in fields)
                width = len(fields)
            else:
                entries = value.items()
                width = len(value)
            self.policy.check(
                "max_container_width",
                width,
                "an input object carries more fields than the policy allows",
            )
            field_map = (
                graphql_input_fields(node_type)
                if isinstance(node_type, GraphQLInputObjectType)
                else None
            )
            for name, item in entries:
                # A key the request sent is text; ``is_str`` tells the type checker so.
                field_def = field_map.get(name) if field_map is not None and is_str(name) else None
                # Specs resolve only through a declared input field: a hostile
                # mapping parked under a scalar argument, or a key the input object
                # does not publish, is charged, never classified, and a child's own
                # spec map comes from ITS field spec's nested records
                # (``nested_specs``), never inherited.
                attr = None if field_def is None else published_python_name(field_def)
                field_spec = spec_map.get(attr) if attr is not None and spec_map else None
                field_type: GraphQLType | None = getattr(field_def, "type", None)
                stack.append(
                    (
                        field_type,
                        item,
                        depth + 1,
                        field_spec,
                        _nested_specs_map(field_spec),
                    ),
                )
            return
        members: Collection[object] = value.values if isinstance(value, ListValueNode) else value
        width = len(members)
        self.policy.check(
            "max_container_width",
            width,
            "a list argument is wider than the policy allows",
        )
        if is_graphql_list(node_type):
            list_type = node_type
            self._charge_list_family(
                list_type.of_type,
                width,
                in_mutation=in_mutation,
                node_ids=node_ids,
                spec=spec,
            )
            item_type: GraphQLType | None = list_type.of_type
        else:
            item_type = None
        # List items hang under the FIELD that declared the list, so each item
        # carries that field's spec map: a nested row's own fields classify from
        # the row's own specs. The item itself is not a field value, so its spec
        # is ``None`` and its family comes from the item type.
        item_specs_map = _nested_specs_map(spec)
        stack.extend(
            (
                item_type,
                item,
                depth + 1,
                None,
                item_specs_map,
            )
            for item in members
        )

    def _charge_list_family(
        self,
        item_type: GraphQLType | None,
        width: int,
        *,
        in_mutation: bool,
        node_ids: bool,
        spec: InputFieldSpec | None = None,
    ) -> None:
        """Charge a list against the input family its field places it in.

        The ladder and its order are spec-047 Decision 4's. A bind spec decides only when
        it records a relation; under any other spec, or none, the item type decides. A
        default charged at its definition gets ``node_ids`` from the arguments its variable
        fills (:meth:`_DocumentWalk.node_id_variables`).
        """
        named = get_named_type(item_type) if item_type is not None else None
        if isinstance(named, GraphQLInputObjectType):
            self.policy.check(
                "max_nested_rows",
                width,
                "a nested input-object list carries more rows than the policy allows",
            )
            return
        if in_mutation and spec is not None and spec.kind == RELATION_MULTI:
            self._charge_relation_ids(width)
            return
        if named is not None and named in self.id_scalars:
            if in_mutation:
                self._charge_relation_ids(width)
                return
            if node_ids:
                self.policy.check(
                    "max_node_ids",
                    width,
                    "a node-refetch id list is longer than the policy allows",
                )
                return
        self.policy.check(
            "max_membership_items",
            width,
            "a membership list carries more items than the policy allows",
        )

    def _charge_relation_ids(self, width: int) -> None:
        """Charge ``width`` relation ids against the per-field and aggregate bounds.

        One body for both classification signals (the bind spec's
        ``relation_multi`` kind and the ``ID``-scalar fallback) so the two
        counters cannot charge differently under the two spellings of the same
        write.
        """
        self.relation_ids_this_field += width
        self.relation_ids_total += width
        self.policy.check(
            "max_relation_ids_per_mutation",
            self.relation_ids_this_field,
            "one mutation field carries more relation ids than the policy allows",
        )
        self.policy.check(
            "max_relation_ids_total",
            self.relation_ids_total,
            "the request carries more relation ids in aggregate than the policy allows",
        )

    def _charge_leaf(self, node_type: GraphQLType | None, value: object) -> None:
        """Charge text for its UTF-8 bytes, and whatever fills an ``Upload`` position as a file.

        A number is not measured: a huge integer meets CPython's own conversion limit or
        none, and this policy promises neither (spec-047 Decision 13).
        """
        named = get_named_type(node_type) if node_type is not None else None
        if named is not None and named is self.upload_scalar:
            self._charge_file(value)
        elif isinstance(value, str):
            self.policy.check(
                "max_scalar_bytes",
                len(value.encode("utf-8", errors="surrogatepass")),
                "a scalar value is larger than the policy allows",
            )

    def _charge_file(self, value: object) -> None:
        """Charge one file against the count, per-file and aggregate bounds.

        A file's ``size`` must be an exact non-negative ``int``. Anything else is refused
        rather than charged as zero bytes, which would admit a file nobody measured; an
        ``int`` subclass would decide the totals with its own arithmetic (spec-047
        Decision 1).
        """
        self.upload_count += 1
        self.policy.check(
            "max_upload_count",
            self.upload_count,
            "the request carries more files than the policy allows",
        )
        size = getattr(value, "size", None)
        if type(size) is not int or size < 0:
            raise ResourceLimitExceeded(
                "max_upload_file_bytes",
                self.policy.max_upload_file_bytes,
                self.policy.max_upload_file_bytes + 1,
                "an uploaded file does not report a usable size, so its bytes cannot be bounded",
            )
        self.policy.check(
            "max_upload_file_bytes",
            size,
            "an uploaded file is larger than the policy allows",
        )
        self.upload_bytes += size
        self.policy.check(
            "max_upload_total_bytes",
            self.upload_bytes,
            "the request's uploads exceed the aggregate byte budget the policy allows",
        )


def _bound_scalar(graphql_schema: GraphQLSchema, python_type: object) -> GraphQLNamedType | None:
    """Return the scalar ``graphql_schema`` publishes for a Strawberry scalar type, or ``None``.

    The value budget identifies the file scalar (``Upload``) and the node-id
    scalars (``ID``, and ``GlobalID``, which ``relay_use_legacy_global_id``
    publishes under its own name) by the schema's own binding, never by name:
    the converter's scalar registry maps the Python type to the definition the
    schema builds it from, and ``scalar_overrides`` / ``StrawberryConfig.scalar_map``
    can rebind it to a definition published under another name. The published
    scalar is the definition's own prebuilt ``implementation``, or the type
    whose ``DEFINITION_BACKREF`` is that definition. ``None`` for a schema that
    does not publish the type.
    """
    # Strawberry's ``Schema.__init__`` files itself on the graphql-core schema it builds.
    schema = require_instance(read_attr(graphql_schema, "_strawberry_schema"), Schema)
    entry = schema.schema_converter.scalar_registry[python_type]
    # ``GraphQLCoreConverter.from_scalar`` unwraps a ``ScalarWrapper`` the same way.
    definition = entry._scalar_definition if isinstance(entry, ScalarWrapper) else entry
    if definition.implementation is not None:
        return definition.implementation
    published = graphql_schema.get_type(definition.name)
    if published is None:
        return None
    return published if definition_backref(published) is definition else None


def _declares_node_ids(argument_def: GraphQLArgument | None) -> bool:
    """Return whether ``argument_def`` is one Strawberry declared ``ids`` (Relay's node refetch)."""
    return argument_def is not None and published_python_name(argument_def) == _NODE_IDS_ARGUMENT


class _NodeIdArguments(Visitor):
    """One definition's variables under an ``ids`` argument, and the fragments it spreads.

    Typed by graphql-core's own ``TypeInfo``, the walk validation makes, so a
    fragment is read under its type condition whichever operation spreads it.
    """

    def __init__(self, type_info: TypeInfo) -> None:
        super().__init__()
        self.type_info: TypeInfo = type_info
        self.variables: set[str] = set()
        self.spreads: set[str] = set()

    @classmethod
    def scan(
        cls,
        graphql_schema: GraphQLSchema,
        definition: ExecutableDefinitionNode,
    ) -> _NodeIdArguments:
        """Visit ``definition`` alone (spreads are recorded, not followed)."""
        type_info = TypeInfo(graphql_schema)
        scan = cls(type_info)
        visit(definition, TypeInfoVisitor(type_info, scan))
        return scan

    def enter_argument(self, node: ArgumentNode, *_args: object) -> None:
        """Record the variables an argument declared ``ids`` references."""
        if _declares_node_ids(self.type_info.get_argument()):
            self.variables.update(variable_names(node.value))

    def enter_fragment_spread(self, node: FragmentSpreadNode, *_args: object) -> None:
        """Record a spread fragment's name for the caller to follow."""
        self.spreads.add(node.name.value)


def _collection_rows(
    policy: ResourcePolicy,
    parent_type: GraphQLNamedType | None,
    field_def: GraphQLField,
    node: FieldNode,
    variables: Mapping[str, object] | None,
    page_literals: dict[int, object],
) -> int | None:
    """Return the rows a field selection is charged for, or ``None`` when it is charged none.

    A connection's own ``edges`` list is charged none: the connection field above it
    already charged the page. A node refetch's list is bounded by ``max_node_ids``, so that is
    its charge (spec-047 Decision 8).
    """
    if published_python_name(field_def) == _CONNECTION_LIST_FIELD and _is_connection_type(
        parent_type,
    ):
        return None
    unwrapped = unwrap_non_null(graphql_type_of(field_def))
    if isinstance(unwrapped, GraphQLList):
        refetch = any(_declares_node_ids(argument_def) for argument_def in field_def.args.values())
        return policy.max_node_ids if refetch else policy.max_list_rows
    if not _is_connection_type(get_named_type(unwrapped)):
        return None
    # A ``first`` / ``last`` argument (by the Python name ``field_def`` publishes it under)
    # narrows the page ceiling when its value is an exact non-negative ``int``; any other
    # value narrows nothing (spec-047 Decision 1).
    for argument in node.arguments or ():
        argument_def = field_def.args.get(argument.name.value)
        if argument_def is None or published_python_name(argument_def) not in _PAGE_SIZE_ARGUMENTS:
            continue
        literal = argument.value
        if isinstance(literal, VariableNode):
            value = _value_from_ast(literal, variables)
        elif id(literal) in page_literals:
            value = page_literals[id(literal)]
        else:
            value = page_literals[id(literal)] = _value_from_ast(literal)
        if type(value) is int and value >= 0:
            return min(value, policy.max_page_size)
    return policy.max_page_size


def _is_connection_type(candidate: GraphQLNamedType | None) -> bool:
    """Return whether ``candidate`` was built from a ``strawberry.relay.Connection`` class.

    Told by the class, whatever name publishes it: a renamed connection stays inside the
    accounting, and an ordinary type that has an ``edges`` field, whose list the one
    exception ``_collection_rows`` grants would make free, stays out of it.
    """
    backref = None if candidate is None else definition_backref(candidate)
    origin = read_attr(backref, "origin", None)
    return is_class(origin) and issubclass(origin, Connection)


def _type_system_directives(definition: Node) -> Iterator[DirectiveNode]:
    """Yield every directive node inside a type-system definition, iteratively.

    Validation rejects a type-system definition in a request, and in the same pass parses
    each directive argument in it through the type the directive declares. Nothing else in
    such a definition is typed as an input, so nothing else in it is converted.
    """
    stack = [definition]
    while stack:
        node = stack.pop()
        if isinstance(node, DirectiveNode):
            yield node
            continue
        for key in node.keys:
            child: object = getattr(node, key, None)
            if isinstance(child, Node):
                stack.append(child)
            elif is_list_or_tuple(child):
                stack.extend(item for item in child if isinstance(item, Node))


class _DocumentWalk:
    """One request's walk over its document: its shape charges, value budget and expanded fragments.

    Each root - an operation, or a fragment definition no shape walk expanded - is
    walked under the variables and mutation-ness set for it. ``variables`` is
    ``None`` where graphql-core coerces no variable (every definition but the
    selected operations), and a reference there is charged as ``None``: one
    node, nothing below it. ``variables`` holds each default converted, which
    is what ``_collection_rows`` narrows a page by; ``references`` is the map a
    charged reference resolves through, the same supplied values with each
    default as its literal AST, so a default is charged as the request spelled
    it. ``read`` collects the variables a charged value
    referenced, and is kept only while a default is waiting to be told whether
    a use site charged it. ``spread_scans`` caches each fragment's
    ``_NodeIdArguments`` scan for :meth:`node_id_variables`. ``argumented``
    holds, per document node that carries directives, the ones among them that
    carry arguments, keyed by the node's ``id`` like ``unshaped``: the walk
    lives inside one ``charge_document`` call, whose document keeps every keyed
    node alive. ``page_literals`` holds the value of each page-size literal the
    same way, so a field visited many times converts it once. ``selections``,
    ``fragments_entered``, ``aliases`` and ``cost`` are the running document-shape
    charges.
    """

    def __init__(
        self,
        policy: ResourcePolicy,
        graphql_schema: GraphQLSchema,
        fragments: Mapping[str, FragmentDefinitionNode],
    ) -> None:
        self.policy: ResourcePolicy = policy
        self.graphql_schema: GraphQLSchema = graphql_schema
        self.fragments: Mapping[str, FragmentDefinitionNode] = fragments
        self.selections: int = 0
        self.fragments_entered: int = 0
        self.aliases: int = 0
        self.cost: int = 0
        self.values: _ValueBudget = _ValueBudget(policy, graphql_schema)
        self.expanded: set[str] = set()
        self.unshaped: set[int] = set()
        self.argumented: dict[int, tuple[DirectiveNode, ...]] = {}
        self.variables: Mapping[str, object] | None = None
        self.references: Mapping[str, object] | None = None
        self.read: set[str] | None = None
        self.spread_scans: dict[str, _NodeIdArguments] = {}
        self.in_mutation: bool = False
        self.page_literals: dict[int, object] = {}

    def charge_arguments(
        self,
        arguments: Iterable[ArgumentNode] | None,
        argument_defs: Mapping[str, GraphQLArgument] | None,
        specs: Mapping[str, InputFieldSpec] | None = None,
    ) -> None:
        """Charge each argument's value, typed where ``argument_defs`` declares it, else untyped."""
        for argument in arguments or ():
            argument_def = argument_defs.get(argument.name.value) if argument_defs else None
            node_ids = _declares_node_ids(argument_def)
            if self.read is not None:
                self.read.update(variable_names(argument.value))
            self.values.charge(
                None if argument_def is None else graphql_type_of(argument_def),
                argument.value,
                in_mutation=self.in_mutation,
                node_ids=node_ids,
                variables=self.references,
                specs=specs,
            )

    def charge_directive(self, directive: DirectiveNode) -> None:
        """Charge one directive's arguments, typed by the directive's definition where one exists."""
        directive_def = self.graphql_schema.get_directive(directive.name.value)
        self.charge_arguments(
            directive.arguments,
            None if directive_def is None else directive_def.args,
        )

    def charge_directives(
        self,
        owner: ExecutableDefinitionNode | SelectionNode | VariableDefinitionNode,
    ) -> None:
        """Charge the arguments of every directive ``owner`` carries, once per visit.

        A shape walk visits a node once per expansion of the fragment holding it. The first
        visit keeps the directives that carry arguments, and later visits read only those:
        a directive with no argument charges nothing, so reading it again would be work no
        bound counts (spec-047 Decision 4).
        """
        directives = owner.directives
        if not directives:
            return
        argumented = self.argumented.get(id(owner))
        if argumented is None:
            argumented = tuple(directive for directive in directives if directive.arguments)
            self.argumented[id(owner)] = argumented
        for directive in argumented:
            self.charge_directive(directive)

    def operation(
        self,
        operation: OperationDefinitionNode,
        supplied: dict[str, object],
        *,
        selected: bool,
    ) -> None:
        """Walk one operation, then charge each default no use site charged, at its definition."""
        graphql_schema = self.graphql_schema
        root = graphql_schema.get_root_type(operation.operation)
        definitions = operation.variable_definitions or ()
        defaulted: dict[str, VariableDefinitionNode] = {}
        self.variables = None
        self.references = None
        if selected:
            converted: dict[str, object] = {}
            spelled: dict[str, object] = {}
            for var_def in definitions:
                name = var_def.variable.name.value
                if (
                    name not in supplied
                    and name not in defaulted
                    and var_def.default_value is not None
                ):
                    converted[name] = _value_from_ast(var_def.default_value)
                    spelled[name] = var_def.default_value
                    defaulted[name] = var_def
            # Layered, never copied: every operation of the document reads the same
            # supplied values, so a copy would cost operations times variables.
            self.variables = ChainMap(converted, supplied) if defaulted else supplied
            self.references = ChainMap(spelled, supplied) if defaulted else supplied
        # The walk adds to this set through ``self.read``, armed only while a default
        # waits on its use sites.
        read: set[str] = set()
        self.read = read if defaulted else None
        self.in_mutation = operation.operation is OperationType.MUTATION
        for var_def in definitions:
            self.charge_directives(var_def)
        self.charge_directives(operation)
        self.walk(operation.selection_set.selections, root, shape=selected and root is not None)
        node_id_variables: set[str] | None = None
        for var_def in definitions:
            name = var_def.variable.name.value
            if var_def.default_value is None or (
                # A use site read this default, so it is charged already.
                defaulted.get(name) is var_def and name in read
            ):
                continue
            # basedpyright: graphql-core overloads ``type_from_ast`` on the bare generic
            # ``GraphQLList``, so the function reads as partially Unknown
            declared = graphql.type_from_ast(graphql_schema, var_def.type)  # pyright: ignore[reportUnknownMemberType]
            # graphql-core's ``is_input_type``, asked of the named type: a scalar, an enum or an
            # input object under any list / non-null wrapping.
            named = get_named_type(declared)
            # Only a list of node ids is told apart by the argument it fills, so the
            # operation is scanned for those arguments only when a default can hold one.
            if node_id_variables is None and (
                named is not None
                and (is_input_object_type(named) or named in self.values.id_scalars)
            ):
                node_id_variables = self.node_id_variables(operation)
            self.values.begin_mutation_field()
            self.values.charge(
                declared if is_leaf_type(named) or is_input_object_type(named) else None,
                var_def.default_value,
                in_mutation=self.in_mutation,
                node_ids=node_id_variables is not None and name in node_id_variables,
            )

    def node_id_variables(self, operation: OperationDefinitionNode) -> set[str]:
        """Return the variables ``operation`` passes to an argument declared ``ids``.

        Collected over the operation and every fragment it spreads, transitively,
        whether or not the request selected it: a default charged at its
        definition is classified by the argument it fills, never by the name the
        client gave the variable. Each fragment is scanned once per document.
        """
        scan = _NodeIdArguments.scan(self.graphql_schema, operation)
        variables = set(scan.variables)
        pending = list(scan.spreads)
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            fragment = self.fragments.get(name)
            if name in seen or fragment is None:
                continue
            seen.add(name)
            if name not in self.spread_scans:
                self.spread_scans[name] = _NodeIdArguments.scan(self.graphql_schema, fragment)
            variables |= self.spread_scans[name].variables
            pending.extend(self.spread_scans[name].spreads)
        return variables

    def fragment(self, fragment: FragmentDefinitionNode) -> None:
        """Walk a fragment definition no shape walk expanded, as a root of its own."""
        condition = self.graphql_schema.get_type(fragment.type_condition.name.value)
        self.variables = None
        self.references = None
        self.read = None
        self.in_mutation = condition is not None and condition is self.graphql_schema.mutation_type
        self.charge_directives(fragment)
        self.walk(fragment.selection_set.selections, condition, shape=False)

    def walk(
        self,
        selections: Sequence[SelectionNode],
        parent: GraphQLNamedType | None,
        *,
        shape: bool,
    ) -> None:
        """Walk one root's selections, charging values everywhere and shape where ``shape``."""
        graphql_schema = self.graphql_schema
        root = parent
        # (node, parent type, cost multiplier, fragment spread path, shape)
        stack: list[tuple[SelectionNode, GraphQLNamedType | None, int, frozenset[str], bool]] = [
            (
                selection,
                parent,
                1,
                frozenset(),  # no spread entered yet
                shape,
            )
            for selection in reversed(selections)
        ]
        while stack:
            node, parent, multiplier, path, shape = stack.pop()
            # A spread's own directives are charged before its fragment
            # resolves: validation converts them whether or not the fragment
            # exists or is already expanding on this path.
            self.charge_directives(node)
            if shape and not isinstance(node, FieldNode):
                # Entering a fragment is a step of the walk even when it selects no field,
                # so it is charged, on a count of its own (spec-047 Decision 4).
                self.fragments_entered += 1
                self.policy.check(
                    "max_selections",
                    self.fragments_entered,
                    "the document enters more fragments after fragment expansion than the policy allows",
                )
            if isinstance(node, FragmentSpreadNode):
                name = node.name.value
                fragment = self.fragments.get(name)
                # Only a shape walk expands: validation parses a fragment's
                # literals once, so a value-only reference charges the spread
                # and leaves the definition to be charged as a root of its own.
                if not shape or fragment is None or name in path:
                    continue
                self.expanded.add(name)
                self.charge_directives(fragment)
                condition = graphql_schema.get_type(fragment.type_condition.name.value)
                stack.extend(
                    (
                        selection,
                        condition or parent,
                        multiplier,
                        path | {name},
                        shape,
                    )
                    for selection in reversed(fragment.selection_set.selections)
                )
                continue
            if isinstance(node, InlineFragmentNode):
                condition = parent
                type_condition = node.type_condition
                if type_condition is not None:
                    condition = graphql_schema.get_type(type_condition.name.value) or parent
                stack.extend(
                    (
                        selection,
                        condition,
                        multiplier,
                        path,
                        shape,
                    )
                    for selection in reversed(node.selection_set.selections)
                )
                continue
            # graphql-core's selection grammar has three node kinds and both fragment
            # kinds continued above, so what remains is a field; any other node is a
            # hand-built document's defect, refused rather than charged as a field.
            node = require_instance(node, FieldNode)
            if shape:
                self.selections += 1
                self.policy.check(
                    "max_selections",
                    self.selections,
                    "the document selects more fields after fragment expansion than the policy allows",
                )
                if node.alias is not None:
                    self.aliases += 1
                    self.policy.check(
                        "max_aliases",
                        self.aliases,
                        "the document carries more aliases after fragment expansion than the policy allows",
                    )
            # graphql-core's static lookup, the one validation's ``TypeInfo`` makes. It
            # resolves the introspection meta-fields, so ``__schema`` opens a charged
            # subtree like any other field; ``None`` (a field the parent does not have, or
            # a parent with no fields) ends the shaped branch.
            field_def = (
                graphql_schema.get_field(parent, node.name.value)
                if is_composite_type(parent)
                else None
            )
            # A generated top-level mutation field carries its bind-time spec
            # map, which classifies the write input's fields for the whole
            # argument walk below; ``begin_mutation_field`` keeps the per-field
            # relation counter scoped to exactly this field.
            specs = None
            if self.in_mutation and parent is root:
                self.values.begin_mutation_field()
                specs = _mutation_input_specs(field_def)
            self.charge_arguments(
                node.arguments,
                None if field_def is None else field_def.args,
                specs,
            )
            child_multiplier = multiplier
            if shape and field_def is not None:
                rows = _collection_rows(
                    self.policy,
                    parent,
                    field_def,
                    node,
                    self.variables,
                    self.page_literals,
                )
                if rows is not None:
                    child_multiplier = multiplier * rows
                    self.cost += child_multiplier
                    self.policy.check(
                        "max_collection_cost",
                        self.cost,
                        "the document's collections would fetch more rows in aggregate than the "
                        "policy allows",
                    )
            if node.selection_set is None:
                continue
            # Below a field the parent does not have nothing is typed and no
            # shape is charged, but values still are: validation parses them,
            # once per field node however often its fragment expands, so the
            # walk enters that subtree once too.
            if field_def is None:
                if id(node) in self.unshaped:
                    continue
                self.unshaped.add(id(node))
            child_parent = (
                None if field_def is None else get_named_type(graphql_type_of(field_def))
            )
            stack.extend(
                (
                    selection,
                    child_parent,
                    child_multiplier,
                    path,
                    shape and field_def is not None,
                )
                for selection in reversed(node.selection_set.selections)
            )


def charge_document(
    policy: ResourcePolicy,
    graphql_schema: GraphQLSchema,
    document: DocumentNode,
    variables: Mapping[str, object],
    operation_name: str | None = None,
) -> None:
    """Charge one request's document shape and every value validation converts, iteratively.

    The operation named ``operation_name`` is the selected one, and with ``None`` every
    operation is. The extension passes Strawberry's own choice: the first operation's name
    when the request gives none, so ``None`` only when that operation is anonymous.

    A selected operation is charged for shape - expanded selections, aliases, collection
    cost - and for values. Only its walk expands fragments, at every spread, and it does
    not follow a spread that closes a cycle. The rest of what validation parses is charged
    for values alone, and once however often it is spread: the other operations, the
    subtree of a field the parent does not have, the fragments no selected operation
    expanded, and the directives of a type-system definition.

    Values are charged per reference, typed by the declared input type and untyped where
    nothing declares one. A variable resolves to its supplied value or its default in a
    selected operation; anywhere else graphql-core coerces none, and it is charged as
    ``None``. A default no use site charged is charged once at its definition.

    The walk runs before validation, so it meets what validation rejects, such as an
    unknown field or an undefined variable. None of that is an error here (spec-047
    Decision 4).
    """
    fragments = {
        definition.name.value: definition
        for definition in document.definitions
        if isinstance(definition, FragmentDefinitionNode)
    }
    walk = _DocumentWalk(policy, graphql_schema, fragments)
    supplied = dict(variables)
    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode):
            selected = operation_name is None or (
                definition.name is not None and definition.name.value == operation_name
            )
            walk.operation(definition, supplied, selected=selected)
        elif not isinstance(definition, FragmentDefinitionNode):
            walk.variables = None
            walk.references = None
            walk.read = None
            walk.in_mutation = False
            for directive in _type_system_directives(definition):
                walk.charge_directive(directive)
    # A duplicate name is not the definition a spread expands, so it is a root too.
    for definition in document.definitions:
        if isinstance(definition, FragmentDefinitionNode) and (
            fragments[definition.name.value] is not definition
            or definition.name.value not in walk.expanded
        ):
            walk.fragment(definition)


class DjangoResourcePolicyExtension(_OperationBoundExtension[OperationState]):
    """Enforce the schema's ``ResourcePolicy`` on every operation.

    ``schema.py::DjangoSchema`` builds one on every operation from the policy it
    was constructed with, so the bound is configured there, not installed::

        schema = DjangoSchema(
            query=Query,
            config=strawberry_config(),
            resource_policy=ResourcePolicy(max_depth=8),
        )

    **On a ``DjangoSchema`` this is not a consumer entry at all.** An entry that
    IS this class, or an exact instance of it, is read once as a declaration of
    the schema's bound and does not travel into the chain.

    A plain ``strawberry.Schema`` builds none of that, so a consumer on one adds
    the extension explicitly and may hand it its own policy::

        schema = strawberry.Schema(
            query=Query,
            config=strawberry_config(),
            extensions=[lambda: DjangoResourcePolicyExtension(policy=ResourcePolicy(max_depth=8))],
        )

    **The entry is a factory rather than an instance, and that is the supported
    spelling for a plain ``strawberry.Schema``.** Strawberry passes an instance
    entry through unchanged, so one object answers every operation, and only a
    ``DjangoSchema`` builds the runner that gives such an object per-operation
    state (``extensions/operation_state.py``). A factory that returns a new
    extension per call - or the bare class, when no override is needed - is
    operation-local on any schema, because the instance itself is.

    The policy is the schema's wherever the schema carries one: on a ``DjangoSchema``
    a subclass or factory entry enforces the schema's policy too, and its own
    ``policy=`` configures nothing. On a schema that carries none the explicit policy
    applies, else the package defaults. There is no configuration under which the
    extension is installed and enforces nothing.
    """

    def __init__(self, *, policy: ResourcePolicy | None = None) -> None:
        """Hold the policy this extension enforces; ``None`` defers to the schema's policy.

        A ``policy`` that is no ``ResourcePolicy`` is refused here, at construction.
        """
        super().__init__()
        if policy is not None:
            recognized = is_real_instance(policy, ResourcePolicy)
            if not recognized:
                raise ConfigurationError(
                    "DjangoResourcePolicyExtension(policy=...) takes a ResourcePolicy; "
                    f"got {introspection.describe(policy)}.",
                )
        self._explicit_policy: ResourcePolicy | None = policy

    def _resolved_policy(self) -> ResourcePolicy:
        """Return the schema's policy, else the explicit policy, else the package defaults.

        Consulted once per operation, by :meth:`on_operation`, which arms what
        it returns; every later charge in that operation reads the armed
        policy instead (:func:`resource_policy.policy_from_info`).
        """
        return carried_policy(
            read_attr(self._hook_context().schema, "resource_policy", None),
            policy_cls=ResourcePolicy,
            default=(
                self._explicit_policy
                if self._explicit_policy is not None
                else DEFAULT_RESOURCE_POLICY
            ),
        )

    @override
    def on_operation(self) -> Iterator[None]:
        """Arm this operation's policy and scan the document's text under it.

        The configuration is read here alone, and every later charge reads the policy
        armed here, so no two of them enforce different budgets in one operation.

        ``resource_budget`` arms the budget and publishes the context mirror, and on the
        way out gives an enclosing operation both of its own back. A ``DjangoSchema`` runs
        that teardown also when a later hook's setup fails; a plain ``strawberry.Schema``
        does not (spec-047 Decision 2).

        A streamed operation's later frames can run in tasks this hook never ran in, so the
        budget is registered for the runner to bind again around each of them
        (``operation_state.py::OperationState.rebind_on_resume``). A plain
        ``strawberry.Schema`` has no runner, so no resume takes its binding, even inside
        another operation's frame: its stream keeps upstream's behavior and its own scope
        ends its budget.
        """
        policy = self._resolved_policy()
        context = read_attr(self._hook_context(), "context")
        with resource_budget(context, policy) as scope:
            state = self._operation_state()
            scope.adopted = state is not None and state.rebind_on_resume(
                *budget_resume_binding(scope),
            )
            scan_document_text(scope.budget.policy, self._hook_context().query)
            yield

    @override
    def on_parse(self) -> Iterator[None]:
        """Charge the document's shape and every argument value, once it is parsed.

        Here rather than at validation, because validation already converts values: it
        parses every literal and variable default through the scalar it is typed as, a
        consumer's own included. Every parsing hook finishes before any validation hook
        begins, so no order of entries puts one, such as ``ValidationCache``'s, ahead of
        this charge (spec-047 Decision 4).

        A rejection is recorded and published, and the request's validation rules are
        emptied. Published, it is what a transport renders and what makes graphql-core's
        validation stand down. With no rules left, ``ValidationCache``, which validates the
        document itself, converts nothing either. Recorded, it survives an extension that
        assigns over the published error (:func:`resource_policy.admission_rejection`).
        """
        yield
        execution_context = self._hook_context()
        document = execution_context.graphql_document
        if document is None:
            return
        try:
            charge_document(
                policy_from_info(execution_context),
                execution_context.schema._schema,
                document,
                execution_context.variables or {},
                execution_context.operation_name,
            )
        except ResourceLimitExceeded as rejection:
            record_admission_rejection(rejection)
            execution_context.validation_rules = ()
            execution_context.pre_execution_errors = [rejection]

    @override
    def on_validate(self) -> Iterator[None]:
        """Restate a rejection an earlier validation hook's own result replaced.

        ``ValidationCache`` assigns its result over the published error, and Strawberry
        decides whether to execute inside the validation stage, so what the last hook to
        SET UP published is what counts. ``schema.py::DjangoSchema`` puts this extension
        behind every consumer entry. On a plain ``strawberry.Schema`` whose consumer put a
        validation cache behind it, :meth:`on_execute` refuses instead.
        """
        rejection = admission_rejection()
        if rejection is not None:
            self._hook_context().pre_execution_errors = [rejection]
        yield

    @override
    def on_execute(self) -> Iterator[None]:
        """Refuse to begin executing an operation the walk rejected.

        A rejected operation gets here only where a validation hook set up after this
        extension erased the published error, which a plain ``strawberry.Schema`` allows.
        Every upstream execution path turns the exception into an error entry.
        """
        rejection = admission_rejection()
        if rejection is not None:
            raise rejection
        yield

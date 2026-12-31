"""``DjangoTypeDefinition`` - canonical metadata for collected ``DjangoType`` classes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django.core.exceptions import FieldDoesNotExist
from strawberry import relay
from strawberry.annotation import StrawberryAnnotation
from strawberry.permission import PermissionExtension
from strawberry.relay.exceptions import NodeIDAnnotationError
from strawberry.relay.fields import ConnectionExtension, NodeExtension
from strawberry.types.base import get_object_definition
from strawberry.types.lazy_type import LazyType
from strawberry.types.union import StrawberryUnion
from strawberry.utils.str_converters import to_camel_case

from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    class_namespace,
    is_class,
    read_attr,
    require,
)
from django_strawberry_framework.utils.relations import is_model_class
from django_strawberry_framework.utils.strings import check_graphql_name
from django_strawberry_framework.utils.typing import peel_strawberry_containers

from .relay import (
    _FRAMEWORK_RESOLVE_IDS,
    MODEL_LABEL_STRATEGIES,
    TYPE_NAME_STRATEGIES,
    install_is_type_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TypeAlias

    from django.db import models
    from django.utils.functional import Promise
    from strawberry.types.field import StrawberryField

    from django_strawberry_framework.filters.sets import FilterSet
    from django_strawberry_framework.optimizer.field_meta import FieldMeta
    from django_strawberry_framework.optimizer.hints import OptimizerHint
    from django_strawberry_framework.orders.sets import OrderSet
    from django_strawberry_framework.utils.typing import ModelField

    from .base import DjangoType

    #: A consumer ``globalid_strategy`` encoder, validated to bind
    #: ``(type_cls, model, root)``. Its return is checked per call
    #: (``types/relay.py::encode_typename``), so it is typed ``object``.
    GlobalIDEncoder: TypeAlias = Callable[[type[DjangoType], type[models.Model], object], object]
    #: A validated ``globalid_strategy``: a ``STRING_GLOBALID_STRATEGIES`` name or an encoder.
    GlobalIDStrategy: TypeAlias = str | GlobalIDEncoder


# The extensions ``relay.connection()`` and ``relay.node()`` resolve their field with.
RESOLVING_EXTENSIONS = (ConnectionExtension, NodeExtension)


def has_guards(field: StrawberryField) -> bool:
    """Whether ``field`` declares permission classes or extensions.

    Strawberry adds an extension for ``permission_classes``. The ones ``relay.connection()``
    and ``relay.node()`` add resolve the field and guard nothing.
    """
    return any(type(extension) not in RESOLVING_EXTENSIONS for extension in field.extensions)


def surface_type_name(origin: type, name: str | None) -> str:
    """Return the declaration name from ``Meta.name`` or the re-cased class name.

    Strawberry gives an unnamed ``Cat_Node`` class the definition name
    ``CatNode``. Read-side annotation synthesis passes this spelling as the
    prefix for a new choice enum before a definition or schema exists. If
    an enum is already cached for the model field, synthesis reuses it.
    This helper derives the name. ``DjangoTypeDefinition.graphql_type_name``
    validates it.
    """
    return name if name is not None else to_camel_case(origin.__name__)


def published_leaf(published: object) -> object:
    """Return what a field's type names under its lists, optionals and lazy references.

    A lazy reference can name an alias, which Strawberry resolves as an annotation of its own.
    """
    leaf = peel_strawberry_containers(published)[1]
    if isinstance(leaf, LazyType):
        return published_leaf(StrawberryAnnotation(leaf.resolve_type()).resolve())
    return leaf


def published_members(leaf: object) -> list[DjangoTypeDefinition]:
    """Return the ``DjangoType``s a field's leaf type publishes; none of another type."""
    if isinstance(leaf, StrawberryUnion):
        return [each for named in leaf.types for each in published_members(published_leaf(named))]
    definition = get_object_definition(leaf)
    if is_class(leaf) and definition is not None and definition.is_interface:
        return [each for origin, each in registry.iter_definitions() if issubclass(origin, leaf)]
    member = registry.get_definition(leaf)
    return [] if member is None else [member]


@dataclass
class DjangoTypeDefinition:
    """Collected metadata for a model-backed ``DjangoType`` subclass.

    The dataclass is the canonical metadata record consumed by the
    registry, optimizer, finalizer, relay interface injection, and
    relation resolvers. It has a single construction site in
    ``DjangoType.__init_subclass__`` (``types/base.py``).

    Invariants:
        - ``field_map`` is built and owned by
          ``DjangoType.__init_subclass__`` and treated as immutable by
          every reader (walker, extension, resolvers, finalizer). The
          ``dict`` type is a runtime convenience, not a license to
          mutate post-construction.
        - ``selected_fields`` carries Django field instances in
          ``Model._meta.get_fields()`` selection order; readers may
          rely on that order for stable iteration.
        - ``finalized`` flips exactly once, in
          ``finalize_django_types()`` (``types/finalizer.py``), and
          gates the re-finalization short-circuit; no other site may
          assign it.
        - The four ``consumer_*_fields`` frozensets are the four-corner
          override contract (annotated-vs-assigned x relation-vs-scalar)
          described in ``types/base.py``; their union,
          ``consumer_authored_fields``, is the short-circuit input
          ``_build_annotations`` reads to skip auto-synthesis for any
          name the consumer authored.
        - ``filterset_class`` and ``orderset_class`` come from the
          corresponding ``Meta`` declarations. Finalization binds each set
          class to its first owner. Compatible owners can reuse the class
          with that binding. The finalizer materializes all generated input
          classes in the corresponding ``filters.inputs`` or ``orders.inputs``
          module.
        - ``fields_class`` is reserved. Declaration validation rejects
          ``Meta.fields_class``, so the definition leaves the slot empty.
        - ``connection`` is the normalized ``Meta.connection`` value
          (``{"total_count": bool} | None``) populated by
          ``DjangoType.__init_subclass__`` from the validated ``Meta``
          (spec-030 Decision 8); consumed by
          ``connection.py::_connection_type_for`` to decide whether to
          emit the per-target ``<TypeName>Connection`` carrying the
          opt-in ``totalCount`` field.
        - ``relation_shapes`` is the ``Meta.relation_shapes`` value (values in ``{"list",
          "connection", "both"}``; empty when unset) normalized by
          ``types/base.py::_validate_relation_shapes`` (plus the stage-2 target validator
          ``_validate_relation_shape_targets``), populated by
          ``DjangoType.__init_subclass__`` (spec-032 Decision 7); consumed by
          the ``finalize_django_types()`` Phase-2.5 relation-as-Connection
          synthesis (``types/finalizer.py::_synthesize_relation_connections``)
          to resolve each eligible many-side relation's shape (absent keys
          default to ``DEFAULT_RELATION_SHAPE`` from ``types/base.py``,
          currently ``"connection"`` per spec-047 Decision 5).
        - ``relation_connections`` maps a synthesized connection's Python
          attribute name to its Django relation field name, for example
          ``{"books_connection": "books"}``. Finalization records an entry
          for each attachment and can re-record it when finalization retries.
          The optimizer matches the selected field's declared Python name
          against this mapping (spec-033 Decision 3).
        - ``globalid_strategy`` is the raw normalized ``Meta.globalid_strategy``
          value (``"model"`` / ``"type"`` / ``"type+model"`` / a callable /
          ``None``) populated by ``DjangoType.__init_subclass__`` from the
          validated ``Meta`` (spec-031 Decision 6); ``None`` means the per-type
          opt-in is absent and the precedence step
          (``types/relay.py::install_globalid_typename_resolver``) falls through to the
          ``RELAY_GLOBALID_STRATEGY`` setting then the ``"model"`` default.
        - ``effective_globalid_strategy`` is the finalization-time encode/decode
          classification string (``"model"`` / ``"type"`` / ``"type+model"`` /
          ``"callable"`` / ``"custom"``), distinct from the raw ``globalid_strategy``
          slot above (spec-031 Decision 10). It is set exactly once by the Phase-2.5
          ``install_globalid_typename_resolver`` step (``types/relay.py``), read by,
          among others, ``decode_global_id``, the strategy-aware ``GlobalID`` filter
          and ``has_custom_id_resolver_for``, and doubles as that step's re-entrancy
          guard (non-``None`` means already processed in a prior partial finalize).
          ``None`` means "not a framework-decodable Relay-Node type" (the install step
          runs for Relay types only): decode rejects such a candidate (spec-031
          Decision 8), and the strategy-aware ``GlobalID`` filter fails closed on it
          too - a known ``None`` raises ``GLOBALID_UNVALIDATABLE`` at request time
          (``filters/base.py::_decode_and_validate_global_id``; the build-time audit
          refuses only the encode-only strategies). The only surviving node-id-only
          paths have no target definition at all: no owner, an unbound set's own key,
          or a path into a model no ``DjangoType`` exposes (spec-031 Decision 13).
        - The optimizer and the GlobalID filter consult
          ``related_target_for`` for registered relation target metadata.
        - ``has_custom_id_resolver_for(pk_name, pk_is_relation=...)``
          memoizes the custom id resolver check used by the optimizer's
          FK-id elision guard. It reports an ``origin`` MRO-level id
          resolver override (ignoring the framework-installed Relay
          default), a ``relay.NodeID`` annotation pointing off the pk
          column, and a ``callable`` / ``custom`` effective GlobalID
          strategy, whose type-name slot is consumer code handed the row;
          every input is stable once the definition is finalized.
    """

    origin: type[DjangoType]
    model: type[models.Model]
    name: str | None
    description: str | Promise | None
    selected_fields: tuple[ModelField, ...]
    field_map: dict[str, FieldMeta]
    optimizer_hints: dict[str, OptimizerHint]
    has_custom_get_queryset: bool
    consumer_authored_fields: frozenset[str] = frozenset()
    consumer_annotated_relation_fields: frozenset[str] = frozenset()
    consumer_annotated_scalar_fields: frozenset[str] = frozenset()
    consumer_assigned_relation_fields: frozenset[str] = frozenset()
    consumer_assigned_scalar_fields: frozenset[str] = frozenset()
    # The field assigned to each relation the generated resolver serves with its options.
    relation_options: dict[str, StrawberryField] = field(default_factory=dict)
    interfaces: tuple[type[object], ...] = ()
    filterset_class: type[FilterSet] | None = None
    orderset_class: type[OrderSet] | None = None
    fields_class: type[object] | None = None
    connection: dict[str, bool] | None = None
    # Keyset-cursor opt-in (spec-030): validated ``Meta.cursor_field`` orders or
    # ``None`` (offset cursors); set means KEYSET-MODE. Shape validated at class
    # creation (``types/base.py::_validate_cursor_field``), columns at finalization.
    cursor_field: tuple[str, ...] | None = None
    relation_shapes: dict[str, str] = field(default_factory=dict)
    relation_connections: dict[str, str] = field(default_factory=dict)
    globalid_strategy: GlobalIDStrategy | None = None
    # Finalization classification (spec-031 Decision 10), set once by the Phase-2.5
    # typename-resolver install as its re-entrancy guard; ``None`` means not a
    # framework-decodable Relay-Node type. See the invariants docstring above.
    effective_globalid_strategy: str | None = None
    finalized: bool = False
    _related_target_cache: dict[str, tuple[DjangoTypeDefinition, ModelField] | None] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )
    _published_target_cache: dict[str, DjangoTypeDefinition | None] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )
    # ``has_custom_id_resolver_for`` memo keyed by (pk name, pk-is-relation);
    # membership checks keep a cached ``False`` distinct from a miss.
    _custom_id_resolver_cache: dict[tuple[str, bool], bool] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )

    @property
    def graphql_type_name(self) -> str:
        """The validated GraphQL type name for the default ``NameConverter``.

        Explicit ``Meta.name`` wins. Otherwise the name is the re-cased Python
        class name. Generated types can take their prefix from this declaration
        name. An executing schema's custom converter controls the name it
        publishes. Validation enforces GraphQL's Name grammar and reserves
        the introspection prefix.
        """
        published = surface_type_name(self.origin, self.name)
        check_graphql_name(published, f"GraphQL type name for {introspection.kind(self.origin)}")
        return published

    def related_target_for(
        self,
        field_name: str,
    ) -> tuple[DjangoTypeDefinition, ModelField] | None:
        """Return the registered target definition and the Django relation field.

        Django's field metadata supplies the related model. The registry
        selects its declared ``Meta.primary`` type or its sole registered type.
        Return ``None`` if the field is missing or has no related model, or if
        the registry cannot resolve a target definition, including an ambiguous
        target without a primary during collection.

        Cache both results and misses on this definition after registry
        finalization. While declarations can still change the answer, look
        up the field and target on each call.
        """
        cache_ok = registry.is_finalized()
        if cache_ok and field_name in self._related_target_cache:
            return self._related_target_cache[field_name]

        try:
            model_field = self.model._meta.get_field(field_name)
        except FieldDoesNotExist:
            model_field = None
        result = None
        if model_field is not None and model_field.is_relation:
            target_model = model_field.related_model
            target_type = registry.get(target_model) if target_model is not None else None
            target_definition = registry.get_definition(target_type)
            if target_definition is not None:
                result = (target_definition, model_field)

        if cache_ok:
            self._related_target_cache[field_name] = result
        return result

    def published_relation_target(self, field_name: str) -> DjangoTypeDefinition | None:
        """Return the definition of the type ``origin`` publishes relation ``field_name`` as.

        An annotation override may publish a relation as a secondary ``DjangoType`` of its
        related model (``Meta.primary``), including one declared over a proxy of that model
        or over its concrete model when the relation targets a proxy: proxies share the
        concrete model's table, so they answer for the same rows, while a multi-table
        child or parent does not. The relation serves that type's rows, so its
        ``get_queryset``, field map and optimizer hints answer for the relation in the
        generated resolver and in the optimizer's nested planning alike, whether or not
        the related model has a type of its own. Every other
        relation answers with ``related_target_for``'s registered target, and so does an
        override read before Strawberry has decorated ``origin``; the answer is cached
        once the registry is finalized and ``origin`` is decorated. An override this passes
        over whose own ``get_queryset`` would be skipped is refused at finalization
        (``types/finalizer.py::_audit_annotated_relations``).
        """
        if field_name in self._published_target_cache:
            return self._published_target_cache[field_name]
        resolved = self.related_target_for(field_name)
        target = None if resolved is None else resolved[0]
        if (
            field_name not in self.consumer_annotated_relation_fields
            or (related_model := self.field_map[field_name].related_model) is None
            or not self.finalized
        ):
            return target
        published = registry.get_definition(self._annotated_leaf(field_name))
        concrete_model = related_model._meta.concrete_model
        if published is not None and published.model._meta.concrete_model is concrete_model:
            target = published
        if registry.is_finalized():
            self._published_target_cache[field_name] = target
        return target

    def _annotated_leaf(self, field_name: str) -> object:
        """Return the leaf type (``published_leaf``) decorated ``origin`` publishes a field as."""
        published = get_object_definition(self.origin, strict=True).get_field(field_name)
        return None if published is None else published_leaf(published.type)

    def publishes_off_key(self, field_name: str) -> bool:
        """Return whether a relation's row can be sent as a type its stored key gives no id for.

        ``published_relation_target`` answers with one type over the related model. An annotation
        can name others that take the row: one over a multi-table parent, or a proxy of it, whose
        key is a column of its own, or a member of a union or an interface, whose id a resolver of
        the consumer's can compute from the row, or whose key's own field is handed it
        (``_hands_out_row``). Which member takes a row is not asked, since a
        consumer's ``is_type_of`` and the schema both decide it: a parent's type anywhere among
        them counts.
        """
        related = self.field_map[field_name].related_model
        if related is None or field_name not in self.consumer_annotated_relation_fields:
            return False
        target = self.published_relation_target(field_name)
        model = related if target is None else target.model
        rows, key = model._meta.concrete_model, model._meta.pk
        return any(
            each.has_custom_id_resolver_for(key.name, pk_is_relation=key.is_relation)
            or each._hands_out_row(key.attname)
            if each.model._meta.concrete_model is rows
            else issubclass(model, require(each.model._meta.concrete_model, is_model_class))
            for each in published_members(self._annotated_leaf(field_name))
            if each is not target
        )

    def relation_hands_out_row(self, field_name: str) -> bool:
        """Return whether relation ``field_name`` hands its row to code, whatever it selects.

        An extension on its own field is handed it, and so are the ``is_type_of`` a type that can
        take the row declares and the ``resolve_type`` of an interface it is published as.
        Permission classes are handed the source row. An ``origin`` Strawberry has yet to
        decorate publishes nothing.
        """
        source = get_object_definition(self.origin)
        published = None if source is None else source.get_field(field_name)
        if published is None:
            return False
        leaf = published_leaf(published.type)
        held = get_object_definition(leaf)
        return (
            any(type(each) is not PermissionExtension for each in published.extensions)
            or (
                held is not None
                and held.is_interface
                and read_attr(held, "resolve_type") is not None
            )
            or any(each.declares_is_type_of for each in published_members(leaf))
        )

    @property
    def declares_is_type_of(self) -> bool:
        """Whether ``origin`` answers ``is_type_of`` with a function of the consumer's."""
        return read_attr(self.origin.is_type_of, "__module__") != install_is_type_of.__module__

    def _hands_out_row(self, name: str) -> bool:
        """Return whether the field ``origin`` publishes under ``name`` hands its row to code.

        A resolver of the consumer's is, and so are permission classes and extensions.
        """
        published = get_object_definition(self.origin, strict=True).get_field(name)
        return published is not None and (
            read_attr(published, "base_resolver") is not None or has_guards(published)
        )

    def has_custom_id_resolver_for(self, pk_name: str, *, pk_is_relation: bool = False) -> bool:
        """Return whether ``origin`` resolves its id from something other than ``pk_name``.

        Reports the target-type shapes that make pk-only FK-id elision unsafe:

        - a consumer id resolver override (the framework-installed Relay
          default is *not* counted): ``resolve_id`` on a Relay type, and for a scalar
          key ``resolve_{pk_name}`` or an attribute named ``pk_name``. For a key that
          is a relation (``pk_is_relation``) neither of these counts, since the attribute
          named after such a key is the relation field's own resolver, never the id's;
        - a ``relay.NodeID`` annotation pointing at a non-pk column, so the
          GlobalID is built from a column the FK-id stub does not carry; or
        - a GlobalID type-name slot that is consumer code handed the row: a
          ``callable`` ``effective_globalid_strategy`` (``Meta.globalid_strategy``
          or ``RELAY_GLOBALID_STRATEGY``) or a ``custom`` one (a
          ``resolve_typename`` override), each handed the stub as the row.

        Memoized per ``(pk_name, pk_is_relation)``; every input (MRO class
        attributes, the ``NodeID`` annotation and the effective strategy the
        finalizer records) is stable for a finalized definition.
        """
        cache_key = (pk_name, pk_is_relation)
        if cache_key in self._custom_id_resolver_cache:
            return self._custom_id_resolver_cache[cache_key]

        names = () if pk_is_relation else (pk_name, f"resolve_{pk_name}")
        if issubclass(self.origin, relay.Node):
            names = (*names, "resolve_id")
        found = (_class_has_custom_id_resolver(c, n) for c in self.origin.__mro__ for n in names)
        # A ``callable`` strategy or a ``custom`` ``resolve_typename`` override (the
        # encode-only strategies, in neither payload-shape set) computes the type-name slot.
        strategy = self.effective_globalid_strategy
        slot_reads_row = strategy is not None and strategy not in (
            MODEL_LABEL_STRATEGIES | TYPE_NAME_STRATEGIES
        )
        result = any(found) or _resolves_id_off_pk(self.origin, pk_name) or slot_reads_row
        self._custom_id_resolver_cache[cache_key] = result
        return result


def _resolves_id_off_pk(origin: type[object], pk_name: str) -> bool:
    """Return whether a Relay ``NodeID`` maps the id to a non-``pk_name`` column."""
    return _off_pk_id_attr(origin, pk_name) is not None


def _off_pk_id_attr(origin: type[object], pk_name: str) -> str | None:
    """Return the attribute a Relay ``NodeID`` maps the id to, ``None`` when it is the key.

    A consumer ``relay.NodeID[...]`` annotation on a non-pk field (e.g.
    ``slug: relay.NodeID[str]``) makes the GlobalID derive from a column the
    FK-id elision stub does not populate, so eliding would silently encode the
    field default instead of the real id. Non-Relay targets (no
    ``resolve_id_attr``) resolve ``id`` straight from the pk and are always
    safe; a Relay target with no ``NodeID`` annotation resolves to ``"pk"`` and
    is likewise safe.
    """
    if not issubclass(origin, relay.Node):
        return None
    try:
        id_attr = origin.resolve_id_attr()
    except NodeIDAnnotationError:
        # No ``NodeID`` annotation: the framework default resolves to "pk".
        return None
    return None if id_attr in ("pk", pk_name) else id_attr


def _class_has_custom_id_resolver(type_cls: type[object], name: str) -> bool:
    """Return whether ``type_cls``'s own namespace defines a consumer id resolver marker."""
    class_dict = class_namespace(type_cls)
    if name not in class_dict:
        return False
    if name != "resolve_id":
        return True
    return not _is_framework_relay_id_resolver(class_dict[name])


def _is_framework_relay_id_resolver(value: object) -> bool:
    """Return whether ``value`` holds the installed default or Strawberry's own ``Node.resolve_id``."""
    held = read_attr(value, "__func__", value)
    return any(held is own for own in _FRAMEWORK_RESOLVE_IDS)

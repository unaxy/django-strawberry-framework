"""``DjangoTypeDefinition`` - canonical metadata for collected ``DjangoType`` classes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django.core.exceptions import FieldDoesNotExist
from graphql import GraphQLError, assert_name
from strawberry import relay
from strawberry.relay.exceptions import NodeIDAnnotationError
from strawberry.types.base import get_object_definition
from strawberry.types.lazy_type import LazyType
from strawberry.utils.str_converters import to_camel_case

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import class_namespace, read_attr
from django_strawberry_framework.utils.typing import peel_strawberry_containers

from .relay import _STRAWBERRY_RESOLVE_ID, MODEL_LABEL_STRATEGIES, TYPE_NAME_STRATEGIES

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TypeAlias

    from django.db import models
    from django.utils.functional import Promise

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


def _check_graphql_name(name: str, subject: str) -> None:
    """Raise ``ConfigurationError`` unless ``name`` is a GraphQL Name a type can publish.

    graphql-core's ``assert_name`` owns the Name grammar; the ``__`` prefix GraphQL
    reserves for introspection is enforced by graphql-core only while validating a
    built schema, so it is checked here, where the name is declared.
    """
    message = f"{subject} must be a valid GraphQL name; got {name!r}."
    try:
        _ = assert_name(name)
    except GraphQLError as exc:
        raise ConfigurationError(message) from exc
    if name.startswith("__"):
        raise ConfigurationError(message)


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
        - ``relation_shapes`` is the normalized ``Meta.relation_shapes`` value
          (``dict[str, str] | None``, values in ``{"list", "connection",
          "both"}``) normalized by ``types/base.py::_validate_relation_shapes``
          (plus the stage-2 target validator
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
          ``"callable"`` / ``"custom"``), distinct from the raw
          ``globalid_strategy`` slot above (a raw callable value and the resolved
          ``"callable"`` classification string are different things - spec-031
          Decision 10). It is set exactly once by the
          Phase-2.5 ``install_globalid_typename_resolver`` step
          (``types/relay.py``), read by, among others, ``decode_global_id``,
          the strategy-aware ``GlobalID`` filter and ``has_custom_id_resolver_for``,
          and doubles as that step's
          re-entrancy guard (a non-``None`` value means "already processed in a
          prior partial finalize - skip"). ``None`` means "not a
          framework-decodable Relay-Node type" (the install step runs for Relay
          types only): decode rejects such a candidate (spec-031 Decision 8),
          and the strategy-aware ``GlobalID`` filter fails closed on it too - a
          known ``None`` on a resolved definition raises the coded
          ``GLOBALID_UNVALIDATABLE`` error at request time
          (``filters/base.py::_decode_and_validate_global_id``; the build-time
          audit refuses only the encode-only strategies). The only surviving
          node-id-only paths are those with no target definition - and
          therefore no strategy - at all: no owner, an unbound set's own key,
          or a path into a model no ``DjangoType`` exposes (spec-031
          Decision 13).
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
    interfaces: tuple[type[object], ...] = ()
    # ``interfaces`` is populated by ``_validate_meta``; consumed by
    # ``finalize_django_types()`` as the finalizer's source of truth for
    # base injection.
    filterset_class: type[FilterSet] | None = None
    orderset_class: type[OrderSet] | None = None
    fields_class: type[object] | None = None
    connection: dict[str, bool] | None = None
    # Keyset-cursor opt-in (the spec-030 ``## Keyset cursors`` contract):
    # the validated ``Meta.cursor_field`` order strings, or ``None`` for the
    # default offset-cursor behavior. When set, every connection over this
    # type is KEYSET-MODE: it orders by these columns, mints value-encoded
    # signed cursors (``keyset.py``), and rejects offset cursors. Shape is
    # validated at class creation (``types/base.py::_validate_cursor_field``);
    # the column contract (local / concrete / non-nullable / unique terminal)
    # at finalization (``keyset.validate_cursor_field_columns``).
    cursor_field: tuple[str, ...] | None = None
    # Per-relation shape declaration; values pre-normalized to
    # {"list", "connection", "both"} (spec-032 Decision 7). See the
    # invariants docstring above.
    relation_shapes: dict[str, str] | None = None
    relation_connections: dict[str, str] | None = None
    globalid_strategy: GlobalIDStrategy | None = None
    # Finalization-set encode/decode classification (spec-031 Decision 10).
    # Unlike the raw ``globalid_strategy`` slot above (populated at class
    # creation), it is set exactly once by the Phase-2.5 typename resolver
    # install (``types/relay.py::install_globalid_typename_resolver``) and
    # doubles as its re-entrancy guard. ``None`` => not a framework-decodable
    # Relay-Node type.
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
    # Per-instance memoization of ``has_custom_id_resolver_for``. Values are
    # keyed by (concrete model primary-key field name, whether that key is a
    # relation), the two inputs the answer depends on, and include negative
    # results; use membership checks instead of ``dict.get`` so ``False``
    # remains a valid cached answer.
    _custom_id_resolver_cache: dict[tuple[str, bool], bool] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )

    @property
    def graphql_type_name(self) -> str:
        """Return the validated GraphQL type name for the default ``NameConverter``.

        Explicit ``Meta.name`` wins. Otherwise the name is the re-cased Python
        class name. Generated types can take their prefix from this declaration
        name. An executing schema's custom converter controls the name it
        publishes. Validation enforces GraphQL's Name grammar and reserves
        the introspection prefix.
        """
        published = surface_type_name(self.origin, self.name)
        _check_graphql_name(published, f"GraphQL type name for {introspection.kind(self.origin)}")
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
            if target_type is not None:
                target_definition = registry.get_definition(target_type)
                if target_definition is not None:
                    result = (target_definition, model_field)

        if cache_ok:
            self._related_target_cache[field_name] = result
        return result

    def published_relation_target(self, field_name: str) -> DjangoTypeDefinition | None:
        """Return the definition of the type ``origin`` publishes relation ``field_name`` as.

        An annotation override may publish a relation as a secondary ``DjangoType`` of
        its related model (``Meta.primary``). The relation serves that type's rows, so
        its ``get_queryset``, field map and optimizer hints answer for the relation in
        the generated resolver and in the optimizer's nested planning alike. Every
        other relation answers with ``related_target_for``'s registered target, and so
        does an override read before Strawberry has decorated ``origin``; the answer
        is cached once the registry is finalized and ``origin`` is decorated.
        """
        if field_name in self._published_target_cache:
            return self._published_target_cache[field_name]
        resolved = self.related_target_for(field_name)
        target = None if resolved is None else resolved[0]
        strawberry_definition = get_object_definition(self.origin)
        if (
            target is None
            or field_name not in self.consumer_annotated_relation_fields
            or strawberry_definition is None
            or not registry.is_finalized()
        ):
            return target
        published_field = strawberry_definition.get_field(field_name)
        if published_field is not None:
            _depth, leaf = peel_strawberry_containers(published_field.type)
            if isinstance(leaf, LazyType):
                leaf = leaf.resolve_type()
            published = registry.get_definition(leaf)
            if published is not None and published.model is target.model:
                target = published
        self._published_target_cache[field_name] = target
        return target

    def has_custom_id_resolver_for(self, pk_name: str, *, pk_is_relation: bool = False) -> bool:
        """Return whether ``origin`` resolves its id from something other than ``pk_name``.

        Reports the target-type shapes that make pk-only FK-id elision unsafe:

        - a consumer id resolver override (the framework-installed Relay
          default is *not* counted): ``resolve_{pk_name}`` or an attribute
          named ``pk_name`` for a scalar key; ``resolve_id`` for a key that
          is a relation (``pk_is_relation``), since the attribute named after
          such a key is the relation field's own resolver, never the id's;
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

        names = ("resolve_id",) if pk_is_relation else (pk_name, f"resolve_{pk_name}")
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
    """Return whether ``value`` holds Strawberry's own ``Node.resolve_id`` (installed or re-exported)."""
    return read_attr(value, "__func__", value) is _STRAWBERRY_RESOLVE_ID

"""Internal Relay helpers - interface injection, node resolver defaults, and GlobalID strategies.

This module owns ``install_is_type_of``, the interface base-class injection
step, and the Relay node resolver installs (the ``resolve_id_attr`` and
``resolve_nodes`` defaults beside Strawberry's own ``Node.resolve_id``). The
helpers split by lifecycle phase:

- Class-creation time (``__init_subclass__``): ``install_is_type_of``.
  Discriminator: ``cls.__dict__`` membership.
- Annotation synthesis time (``_build_annotations``):
  ``types/base.py::_is_relay_shaped``, over the class and its validated
  ``Meta.interfaces``.
- Finalization Phase 2.5 (``finalize_django_types()``): ``apply_interfaces``,
  ``_check_composite_pk_for_relay_node``, ``install_relay_node_resolvers``,
  ``install_globalid_typename_resolver``. ``install_relay_node_resolvers`` uses
  the stored-function identity test (``introspection.overrides``) that
  distinguishes consumer-overridden ``resolve_*`` methods from the
  ``relay.Node`` defaults inherited through MRO.
- Finalization Phase 3: ``route_is_type_of``, on each decorated type's
  Strawberry definition.
- Request time: ``route_refetched_row`` marks a root refetch field's row with
  its route, and the ``type``-strategy GlobalID naming authority -
  ``published_node_type_name`` / ``node_definition_for_published_name`` read
  the type names the executing schema published (a lazy per-schema table), so
  a ``type`` id round-trips under whatever ``NameConverter`` that schema runs. The one
  id-slot rule (``_node_id_slot`` / ``_coerce_pk_or_none``) and both decodes over it:
  ``decode_global_id`` for a read, ``decode_model_global_id`` for a write, which needs the
  row's primary key.

Each installer has the same contract as the matching behavior in
``strawberry_django/type.py`` or ``strawberry_django/relay/utils.py`` cited
in the spec; the upstream
package is not imported at runtime.
"""

from __future__ import annotations

import contextlib
from enum import Enum
from functools import cache
from typing import TYPE_CHECKING, Literal, NamedTuple, TypeGuard, TypeVar, cast
from weakref import WeakKeyDictionary

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from graphql import (
    GraphQLObjectType,
    GraphQLType,
    get_named_type,
    is_abstract_type,
    is_type_sub_type_of,
)
from strawberry import relay
from strawberry.relay.exceptions import NodeIDAnnotationError
from strawberry.schema import Schema
from strawberry.types.base import StrawberryObjectDefinition, get_object_definition
from strawberry.types.cast import TYPE_CAST_ATTRIBUTE, get_strawberry_type_cast

from django_strawberry_framework.conf import relay_globalid_strategy_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.resource_policy import check_deadline
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    call_method,
    class_namespace,
    is_str,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.execution_mode import async_execution
from django_strawberry_framework.utils.lazy import unwrap_lazy_object
from django_strawberry_framework.utils.querysets import (
    apply_type_visibility_async,
    apply_type_visibility_sync,
    base_queryset,
    coerce_field_value_or_none,
    identity_key,
    initial_queryset,
    lookup_read_alias,
    model_for,
)
from django_strawberry_framework.utils.typing import (
    definition_backref,
    object_result,
    strawberry_schema_from_info,
)
from django_strawberry_framework.utils.write_transaction import current_write_pipeline

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from strawberry.types import Info
    from strawberry.utils.await_maybe import AwaitableOrValue

    from django_strawberry_framework.utils.typing import ModelField

    from .base import DjangoType
    from .definition import DjangoTypeDefinition, GlobalIDStrategy

    class _RelayDjangoType(DjangoType, relay.Node):
        """A Relay-Node-shaped ``DjangoType``: both surfaces on one class.

        Names the classes ``decode_global_id`` resolves to. Type-checking only:
        a runtime subclass of ``DjangoType`` would run its collection hook.
        """


_ModelT = TypeVar("_ModelT", bound=models.Model)


# Record validated node-field declarations for the finalizer's Node-type check
# (spec-032 Decision 8). The registry clears the ledger.
_node_fields_declared: list[str] = []
register_subsystem_clear(_node_fields_declared.clear, owner="relay.node_fields")


def implements_relay_node(type_cls: type[DjangoType]) -> TypeGuard[type[_RelayDjangoType]]:
    """Return whether ``type_cls`` is a subclass of ``strawberry.relay.Node``.

    Used by ``finalize_django_types()`` Phase 2.5 (after ``__bases__``
    mutation) to decide whether to run the composite-pk gate and the
    ``resolve_*`` installs. Distinct from
    ``types/base.py::_is_relay_shaped``, which runs pre-base-injection at
    collection time, against the class and its validated
    ``Meta.interfaces`` tuple.
    """
    return issubclass(type_cls, relay.Node)


def install_is_type_of(type_cls: type[DjangoType]) -> None:
    """Install the ``is_type_of`` virtual-subclass check.

    Same contract as ``strawberry_django/type.py::_process_type``
    (the ``if "is_type_of" not in cls.__dict__`` branch). Strawberry's
    interface dispatch uses ``is_type_of`` to identify the concrete type
    for a returned ORM instance. Without this check, an interface field
    that returns a Django model can fail Strawberry's isinstance check
    and surface as "Cannot determine type for object of model X" at
    runtime (spec-015 Decision 6,
    spec-015-relay_interfaces-0_0_5.md #"injection (Decision-1 borrow) is added").

    A row of a model's subclass (a multi-table child, a proxy) is accepted too,
    unless an interface or union position holds a type over a model nearer the
    row's class (``_nearer_type_accepts``), which answers whatever the order asked.

    A ``strawberry.cast(SomeType, obj)`` mark takes precedence over the
    isinstance fallback, as in upstream's branch: the type answers ``True``
    exactly when it is the cast type. The mark names the one ``DjangoType`` a
    row resolves to, so a model with two registered types resolves
    ``__typename`` to the cast type instead of whichever candidate graphql-core
    happens to test first. The mark comes from a consumer resolver's own
    ``strawberry.cast``; the root refetch fields route their rows ahead of
    this check instead (``route_is_type_of``). Unmarked instances (relation
    resolvers, uncast consumer resolvers) keep the isinstance behavior.

    Preserves a consumer-declared ``is_type_of`` via the ``cls.__dict__``
    membership check (the same discriminator strawberry-django uses); a
    function inherited from a base does not count as "declared on this
    class" and is overwritten by the framework default.
    """
    if "is_type_of" in type_cls.__dict__:
        return
    model = model_for(type_cls)

    def is_type_of(obj: object, info: object) -> bool:
        obj = unwrap_lazy_object(obj)
        type_cast = get_strawberry_type_cast(obj)
        if type_cast is not None:
            return type_cast is type_cls
        if not isinstance(obj, model):
            return isinstance(obj, type_cls)
        return type(obj) is model or not _nearer_type_accepts(obj, model, info)

    type_cls.is_type_of = is_type_of


def _nearer_type_accepts(row: models.Model, model: type[models.Model], info: object) -> bool:
    """Return whether a possible type over a model nearer ``row``'s class than ``model`` accepts it.

    The completing field's return type tells an interface or union position from
    an object one, which has one candidate and completes any subclass row as it.
    Nearer is earlier in the row class's MRO, which orders two concrete parents
    too. A nearer type is asked its own ``is_type_of``, so one a refetch route or
    a consumer-declared predicate turns away hides no farther type. A nearer type
    holding no predicate (a consumer-declared ``is_type_of = None``, Strawberry's
    unset spelling) accepts no model row, as Strawberry's own fallback answers
    for it. No type leaves a row at an interface declaring Strawberry's
    ``resolve_type``: that method names the type, and graphql-core then asks the
    named type alone.
    """
    position = get_named_type(require_instance(read_attr(info, "return_type"), GraphQLType))
    if not is_abstract_type(position) or (
        read_attr(definition_backref(position), "resolve_type", None) is not None
    ):
        return False
    schema = require_instance(strawberry_schema_from_info(info), Schema)
    published = _published_type_name_table(schema)
    lineage = row.__class__.__mro__
    return any(
        candidate in published
        and node_type_returned_by(schema, position, published[candidate])
        and (candidate_definition := get_object_definition(candidate, strict=True))
        and read_attr(candidate_definition, "is_type_of", None) is not None
        and call_method(candidate_definition, "is_type_of", row, info)
        for nearer in lineage[: lineage.index(model)]
        for candidate in registry.types_for(nearer)
    )


class _RefetchRoute(NamedTuple):
    """The type a root refetch field routes a row to, and that field's response path."""

    type_cls: type
    path: object


_REFETCH_ROUTE = "__dsf_refetch_route__"


def route_refetched_row(row: object, type_cls: type, path: object) -> None:
    """Route ``row`` to ``type_cls`` where the field at response ``path`` completes it.

    ``route_is_type_of`` answers from the route at that position alone. The
    route is no ``strawberry.cast``: a cast names no position, so the checks
    reading it (``install_is_type_of``'s cast branch, and the interface and
    union resolvers of the Strawberry releases that read casts) honor it at
    every position completing the row, a relation leading back to it
    included. A ``strawberry.cast`` already on ``row`` is removed, so the
    route decides at ``path``. An object that rejects attribute writes keeps no
    route and is answered by each type's own ``is_type_of``.
    """
    with contextlib.suppress(AttributeError):
        delattr(row, TYPE_CAST_ATTRIBUTE)
    with contextlib.suppress(AttributeError):
        setattr(row, _REFETCH_ROUTE, _RefetchRoute(type_cls, path))


def route_is_type_of(type_cls: type[DjangoType], definition: StrawberryObjectDefinition) -> None:
    """Answer a root refetch field's route ahead of ``type_cls``'s ``is_type_of``.

    Strawberry builds the GraphQL type's ``is_type_of`` from ``definition``, so
    the class keeps its own predicate, the package default or a
    consumer-declared one. graphql-core asks each candidate's ``is_type_of``
    with the completing field's resolve info, list items included (Strawberry's
    interface and union resolvers fall back to it for a model row, and an
    object position asks its own type's), so while ``info.path`` is the path
    ``route_refetched_row`` stored, every type but the routed one answers
    ``False``. The routed type, and every type at any other position, answers
    its own predicate. A consumer-declared ``is_type_of = None`` holds no
    predicate (Strawberry's unset spelling): the definition is left untouched
    so the converter keeps its unset semantics instead of a wrapper calling
    ``None`` on every row.
    """
    predicate = type_cls.is_type_of
    if predicate is None:
        return

    def is_type_of(obj: object, info: object) -> bool:
        route = read_attr(obj, _REFETCH_ROUTE, None)
        if (
            isinstance(route, _RefetchRoute)
            and route.path is read_attr(info, "path")
            and route.type_cls is not type_cls
        ):
            return False
        return predicate(obj, info)

    definition.is_type_of = is_type_of


def apply_interfaces(type_cls: type[DjangoType], definition: DjangoTypeDefinition) -> None:
    """Inject ``definition.interfaces`` into ``type_cls.__bases__`` (Phase 2.5).

    Skips interfaces already in ``type_cls.__mro__`` so a class that
    already inherits a listed interface directly (e.g. consumer wrote
    ``class Foo(DjangoType, relay.Node): class Meta: interfaces =
    (relay.Node,)``) sees no double-injection
    (spec-015-relay_interfaces-0_0_5.md #"A class that already inherits from one of the listed",
    spec-015-relay_interfaces-0_0_5.md #"only those not already present in",
    spec-015-relay_interfaces-0_0_5.md #"Inherited interfaces via parent").

    Raises:
        ConfigurationError: the ``TypeError`` Python raises when the extended
            bases cannot form a consistent MRO or layout is wrapped with the
            offending interface named in the message so consumers see "cannot
            add interface X" rather than a raw layout error (spec-015 Decision 1,
            spec-015-relay_interfaces-0_0_5.md #"never as a raw layout error").

    """
    # An MRO identity test, never ``issubclass`` or ``in``: neither an interface's own
    # ``__subclasscheck__`` (a ``typing.Protocol``'s, an ABC's ``__subclasshook__``) nor a
    # metaclass ``__eq__`` decides whether it is applied.
    additions = tuple(
        iface
        for iface in definition.interfaces
        if not any(base is iface for base in type_cls.__mro__)
    )
    if not additions:
        return
    try:
        type_cls.__bases__ = (*type_cls.__bases__, *additions)
    except TypeError as exc:
        offending = ", ".join(iface.__name__ for iface in additions)
        raise ConfigurationError(
            f"{type_cls.__name__}: cannot add interface(s) {offending} to bases. "
            f"Python rejected the resulting MRO ({exc!r}). Either drop the "
            "incompatible interface from Meta.interfaces or rework the class "
            "hierarchy.",
        ) from exc


def _check_composite_pk_for_relay_node(type_cls: type[_RelayDjangoType]) -> None:
    """Raise ``ConfigurationError`` when a Relay-declared type has a composite pk.

    Decision 2 (spec-015-relay_interfaces-0_0_5.md #"(Django 5.2+) are explicitly out of scope"):
    combining ``relay.Node`` with a composite-primary-key model is explicitly out of scope.
    Detection is Django's ``Options.is_composite_pk``, which reads the live
    ``_meta.pk`` (``Options.pk_fields`` is cached).

    The error message proposes "declare an explicit ``id: relay.NodeID[...]``
    annotation" as a remediation; honor that here so a consumer who
    escapes the composite-pk surface with a single-column ``NodeID``
    annotation is not unconditionally rejected. The verdict is the type's
    own ``_stamp_relay_id_attr`` scan, never ``type_cls.resolve_id_attr()``
    (a consumer override, on the type or a parent, answers without reading
    annotations): a ``"pk"`` stamp means no ``NodeID`` names a column, and
    on a composite-pk model the pk is no single column either.
    """
    model = model_for(type_cls)
    if not model._meta.is_composite_pk or _stamp_relay_id_attr(type_cls) != "pk":
        return
    raise ConfigurationError(
        f"{model.__name__}: relay.Node is not supported on models with a "
        "composite primary key. Either declare an explicit id: "
        "relay.NodeID[...] annotation on the DjangoType or remove "
        "relay.Node from Meta.interfaces.",
    )


# Framework slot ``_stamp_relay_id_attr`` pins each finalized Relay type's
# resolved id attribute into (read via ``cls.__dict__`` so a subclass NEVER
# inherits its parent's stamp). Deliberately NOT Strawberry's ``_id_attr``
# slot: Strawberry reads that cache through inheritance as a declared
# ``NodeID``, so a ``"pk"`` written there would answer any unseeded upstream
# scan of a subclass in place of its own annotations.
_RELAY_ID_ATTR_SLOT = "_dsf_relay_id_attr"

# Opening of the message ``strawberry/relay/types.py::Node.resolve_id_attr``
# raises its ``NodeIDAnnotationError`` with for ZERO ``relay.NodeID``
# candidates - the only case the ``"pk"`` fallback answers. Upstream raises the
# same class (same ``cls``, ``rich_message`` and ``suggestion``) for MORE than
# one candidate and exposes neither the candidate list nor a count, so the
# message is the only discriminator; identical from the 0.328.0 floor through
# the locked release. Matched fail-closed: any other message (more than one
# candidate, or a reworded zero case) is refused, never read as ``"pk"``.
_NO_NODE_ID_MESSAGE = "No field annotated with `NodeID` found in "


def _stamp_relay_id_attr(type_cls: type[relay.Node]) -> str:
    """Resolve the Relay id attribute ONCE, pin it on the class and return it (Phase 2.5).

    Two defects of resolving it per call through upstream alone:

    - **Order-dependent shadowing.** Strawberry's ``Node.resolve_id_attr``
      caches its scan result on ``cls._id_attr``, and its cache check reads
      INHERITED values - so in a chain where parent and child declare
      DIFFERENT ``relay.NodeID[...]`` annotations, whichever class resolves
      first decides the child's id attribute (the child silently emits and
      filters on the parent's column). Seeding ``_id_attr = None`` into the
      class's OWN ``__dict__`` blinds the inherited-cache read, so the scan
      below always starts from this class's annotations.
    - **Per-row rescan.** Upstream caches only on success; the common
      no-``NodeID`` ``"pk"`` fallback re-runs the full MRO ``eval_type``
      annotation scan on EVERY ``resolve_id`` call - once per row of every
      result set. The stamp turns that into one ``__dict__`` read.

    The seed-then-scan keeps upstream as the single scan implementation (no
    second annotation walk to drift); the ``"pk"`` fallback has the same contract as
    ``strawberry_django/relay/utils.py::resolve_model_id_attr`` for the ZERO
    ``relay.NodeID`` case only. Upstream raises the same
    ``NodeIDAnnotationError`` for more than one candidate, which
    strawberry-django also reads as ``"pk"`` (the type then silently encodes
    and filters on the pk); that case is a ``ConfigurationError`` here,
    raised at finalize. Stamped
    unconditionally for every Relay-Node-shaped type at finalize (when the
    consumer overrode ``resolve_id_attr`` the stamp is simply never read).
    Idempotent across partial-finalize reruns.
    """
    type_cls._id_attr = None
    try:
        id_attr = require_instance(
            call_method(relay.Node.resolve_id_attr, "__func__", type_cls),
            str,
        )
    except NodeIDAnnotationError as exc:
        if not exc.message.startswith(_NO_NODE_ID_MESSAGE):
            raise ConfigurationError(
                f"{type_cls.__name__}: Strawberry refused the type's relay.NodeID "
                f"annotations ({exc.message}). A Relay node takes at most one "
                "relay.NodeID[...] annotation (none keeps the primary key as its id); "
                "keep the one that names the id column.",
            ) from exc
        id_attr = "pk"
    setattr(type_cls, _RELAY_ID_ATTR_SLOT, id_attr)
    return id_attr


def _resolve_id_attr_default(cls: type[_RelayDjangoType]) -> str:
    """Default ``Node.resolve_id_attr`` - the finalize-time stamp, one dict read per call.

    Reads the ``_stamp_relay_id_attr`` slot from the class's OWN ``__dict__``:
    ``install_relay_node_resolvers`` stamps every class before installing this
    default on it, so the read is deterministic at any inheritance depth (each
    chain class carries its own stamp; nothing is inherited). Package readers
    run after the finalize loop has stamped every Relay class. The one unstamped
    caller is a direct call on a class registered after a finalize that failed
    part-way (it inherits a stamped parent's installed default): that class has
    no id attribute until the rerun stamps it, so the call raises
    ``ConfigurationError`` naming ``finalize_django_types()``.

    Deliberately NOT ``super(cls, cls).resolve_id_attr()``: with ``cls``
    bound at runtime, a relay-shaped DjangoType subclassing another
    relay-shaped DjangoType inherits the parent's installed copy of this
    default, and the MRO walk from the child lands back on that copy
    re-bound to the child - infinite recursion. The stamp is the answer
    Strawberry's annotation scan gave for this class itself, so the default
    behaves identically at every inheritance depth.
    """
    # Only ``_stamp_relay_id_attr`` writes the slot, with the scanned ``str``.
    stamped = class_namespace(cls).get(_RELAY_ID_ATTR_SLOT)
    if isinstance(stamped, str):
        return stamped
    raise ConfigurationError(
        f"{cls.__name__} has no Relay id attribute yet: finalize_django_types() has not "
        "finished for it. Run finalize_django_types() before reading its ids.",
    )


# Strawberry's own ``Node.resolve_id`` function (``getattr(root, cls.resolve_id_attr())``),
# installed beside the package's defaults so a stale ``resolve_id = relay.Node.resolve_id``
# re-export (a method bound to ``relay.Node``) is re-bound to the concrete type.
_STRAWBERRY_RESOLVE_ID = require(
    read_attr(class_namespace(relay.Node)["resolve_id"], "__func__"),
    callable,
)


@cache
def _node_id_slot(
    resolved_type: type[_RelayDjangoType],
) -> tuple[str, ModelField | None]:
    """Resolve a Relay type's id slot to ``(id_attr, get_field result or None)``.

    The single statement of "which model attribute backs the GlobalID id slot",
    read by ``_coerce_pk_or_none``, the write decode, the ``resolve_nodes``
    default, the GlobalID filters and the optimizer's ``id`` projection:
    ``resolved_type.resolve_id_attr()`` names the slot - the literal ``"pk"``
    maps to ``model._meta.pk``, any other value resolves through
    ``model._meta.get_field`` - and the three non-concrete shapes each take
    their own path: a name that is no model field at all
    (``FieldDoesNotExist``) yields ``None`` (no column to coerce or filter on:
    a read passes the raw literal on, a write refuses the id in
    ``_decode_and_coerce``); a
    reverse relation yields its ``Rel`` object, which the coercer maps to
    ``None`` (read: ``null`` with no query; write: ``UNCOERCIBLE_PK``); a
    non-concrete forward field (e.g. ``GenericForeignKey``) yields the field
    object and the raw literal flows onward to the filter.

    A finalized type's slot is fixed, so it is computed once per type; the memo
    is cleared by ``registry.clear()``.
    """
    id_attr = resolved_type.resolve_id_attr()
    model = model_for(resolved_type)
    if id_attr == "pk":
        return id_attr, model._meta.pk
    try:
        return id_attr, model._meta.get_field(id_attr)
    except FieldDoesNotExist:
        return id_attr, None


register_subsystem_clear(_node_id_slot.cache_clear, owner="relay.node_id_slot")


def _coerce_pk_or_none(
    resolved_type: type[_RelayDjangoType],
    node_id: object,
    *,
    alias: str | None = None,
) -> object:
    """Coerce ``node_id`` to the resolution field's Python type; ``None`` if uncoercible.

    ``decode_global_id`` validates payload SHAPE only, so a well-formed
    ``library.genre:abc`` decodes to ``(GenreType, "abc")``; a raw
    ``qs.filter(<id_attr>="abc")`` against an integer column would leak Django's
    ``ValueError: Field 'id' expected a number``. A coercion failure is treated
    as "identifies no row" -> ``null`` (single) / positional ``null`` hole
    (batch), with no query issued, so the no-existence-oracle property is
    unaffected (Decision 5). The coercion mechanics (``to_python``, then the bind
    the lookup makes on the database ``alias`` it reads, by default the read alias of the
    type's model (``utils/querysets.py::lookup_read_alias``), and the column's storage
    domain, so neither the node lookup nor the relation ``pk__in`` visibility query
    can raise a backend error; the field's own validators are not run, so an id
    they would refuse still resolves a row that holds it) are the shared
    ``utils/querysets.py::coerce_field_value_or_none`` primitive; this function's only job is
    picking WHICH field to coerce against.

    The coercion field is the SAME one the resolution filters on - the concrete
    field behind ``resolved_type.resolve_id_attr()`` (the value
    ``_resolve_nodes_default`` builds its ``__in`` filter
    from), NOT ``model._meta.pk`` unconditionally. They coincide for the
    default (``"pk"``) but diverge for a consumer ``id: relay.NodeID[...]``
    annotation, which makes the id slot a non-pk column (and is the documented
    composite-pk escape hatch where ``_meta.pk`` is a ``CompositePrimaryKey``
    with no single-column ``to_python``). Coercing against ``_meta.pk`` there
    would mis-type the value (``"007"`` -> ``7`` -> filters ``code=7``
    !=``"007"``) or spuriously reject an existing row. The slot-to-field
    mapping (including a NodeID attr naming no model field at all, which
    skips coercion and passes the raw string) is the shared
    ``_node_id_slot`` rule.
    """
    using = lookup_read_alias(model_for(resolved_type)) if alias is None else alias
    field = _node_id_slot(resolved_type)[1]
    if field is None:
        return node_id
    return coerce_field_value_or_none(field, node_id, alias=using)


def _node_values(
    cls: type[_RelayDjangoType],
    id_attr: str,
    node_ids: Iterable[object],
    *,
    alias: str,
    required: bool,
) -> tuple[list[object], ModelField | None]:
    """Coerce each of ``node_ids`` to its id-slot value (``None`` where it names no row).

    Every caller of ``resolve_nodes`` passes the raw GlobalID ``node_id`` string -
    Strawberry's ``relay.node()`` field and the package's ``DjangoNodeField`` /
    ``DjangoNodesField`` alike, per Strawberry's ``node_id: str`` contract - so the
    default resolver coerces it itself (a ``relay.GlobalID`` is unwrapped first),
    against the concrete field behind ``resolve_id_attr()`` through the same
    ``_coerce_pk_or_none`` rule the root fields use before calling a
    consumer override. The default prepares values on the visibility queryset's
    alias. The coerced value both filters the queryset and keys the reorder, so an
    id spelling a row's value differently (``"007"`` for pk ``7``, an upper-case
    UUID) still finds it, and a literal the column rejects identifies no row
    instead of leaking Django's ``ValueError`` from the filter.

    The id slot is a per-type constant, so it is resolved once for the batch. With
    ``required=True`` an id that identifies no row raises the model's
    ``DoesNotExist``, homogeneous with ``_order_nodes``'s miss, so a consumer
    catches one exception type for "required id identifies no row". Returns the
    values and the slot's field, which ``_order_nodes`` keys the reorder through.
    """
    raw_ids = list(node_ids)
    slot = _node_id_slot(cls)
    values = [
        _coerce_pk_or_none(
            cls,
            node_id.node_id if isinstance(node_id, relay.GlobalID) else node_id,
            alias=alias,
        )
        for node_id in raw_ids
    ]
    if required:
        model = model_for(cls)
        for node_id, value in zip(raw_ids, values, strict=True):
            if value is None:
                raise model.DoesNotExist(
                    f"{model.__name__}: no row matching {id_attr}={node_id!r}.",
                )
    return values, slot[1]


# Keep the GlobalID strategy helpers in this Relay foundation module; do not
# create a parallel public module (spec-031 Decision 11). The public
# testing helpers live in ``testing/relay.py``.


def _validated_globalid_setting() -> GlobalIDStrategy | None:
    """Read and validate the schema-wide ``RELAY_GLOBALID_STRATEGY`` setting once.

    Reads ``conf.relay_globalid_strategy_setting()`` (a thin reader that does not
    validate domain values) and, when non-``None``, validates it through the SAME
    shared ``_validate_globalid_strategy`` rule the per-type ``Meta`` path uses
    (one validator, two sources - spec-031 Decisions 6/7). An unknown string, a
    wrong-arity callable, or an ``async def`` callable in ``RELAY_GLOBALID_STRATEGY``
    therefore raises ``ConfigurationError`` naming the setting rather than failing
    opaquely from the installed closure. A ``None`` setting returns ``None``
    unchanged (no schema-wide override).

    This is the single validation site for the setting: the finalizer computes it
    ONCE per finalization and snapshots the result on the registry
    (``registry._globalid_setting_snapshot``), so the value is read once per build
    rather than once per defaulted type - and an explicitly configured invalid
    value raises even when zero Relay types (or every type overriding) would
    otherwise keep the resolver from ever reading it. Passes ``relay_shaped=True``
    / ``model=None`` so the setting framing (naming ``RELAY_GLOBALID_STRATEGY``) is
    used and the per-type Relay-shape gate - which already ran at type creation -
    is skipped.
    """
    # In-function import: ``base.py`` imports ``install_is_type_of`` from this
    # module at module top, so a module-top ``relay.py -> base.py`` import would
    # close the load cycle. This runs only at finalization - well after module
    # load - so the local import resolves cheaply. Same cycle-dodge justification
    # ``base.py`` documents for its ``FilterSet`` / ``OrderSet`` in-function
    # imports. Do NOT hoist to module top.
    from .base import _validate_globalid_strategy  # noqa: PLC0415 - import cycle

    setting = relay_globalid_strategy_setting()
    if setting is None:
        return None
    return _validate_globalid_strategy(None, setting, relay_shaped=True)


# Single source of truth for the "strategy -> payload shape" mapping:
# the payload-shape memberships read wherever a strategy's emitted
# or accepted shape is decided, rather than re-typing ``{"model", "type+model"}``
# / ``{"type", "type+model"}``. The configurable string vocabulary
# (``STRING_GLOBALID_STRATEGIES`` / ``DEFAULT_GLOBALID_STRATEGY`` in
# ``types/base.py``) is a separate contract. ``callable`` and ``custom`` are
# intentionally in neither set: they are encode-only (no decode path), so the decoder's
# "no decode for these" contract IS their absence from both memberships - there
# is deliberately no ``{"callable", "custom"}`` literal.
#
# ``MODEL_LABEL_STRATEGIES`` answers BOTH directions - which strategies EMIT a
# model label and which ACCEPT one on decode - because for the framework
# strategies the two coincide. Membership is the contract, so readers test the
# sets directly. Split the sets if encode and decode acceptance ever diverge.
MODEL_LABEL_STRATEGIES = frozenset({"model", "type+model"})
TYPE_NAME_STRATEGIES = frozenset({"type", "type+model"})


def encode_typename(
    definition: DjangoTypeDefinition,
    strategy: GlobalIDStrategy,
    type_cls: type[DjangoType],
    root: object,
) -> str:
    """Compute the ``GlobalID`` type-name slot for one resolved strategy.

    The single per-strategy slot computation (spec-031 Decision 4), invoked by
    the installed ``resolve_typename`` closure:

    - ``model`` / ``type+model`` -> ``definition.model._meta.label_lower``
      (Django's canonical ``"app_label.modelname"``, e.g. ``products.item``).
    - ``type`` -> ``definition.graphql_type_name``, the name the DEFAULT
      ``NameConverter`` publishes for the type. The live slot is the name the
      executing schema published (Strawberry's ``info.path.typename`` default,
      kept in place for ``type``; the shadow-install closure of
      ``install_globalid_typename_resolver`` step 2 reads the same value), which
      a type-renaming consumer converter can spell differently. No ``id``
      resolution reaches this branch: only the schema-less
      ``testing/relay.py::global_id_for`` call does, and with a schema that
      helper reads ``published_node_type_name`` instead.
    - callable -> the consumer callable's ``(type_cls, model, root) -> str``
      return, validated non-empty ``str``. A non-``str`` or empty return raises
      ``ConfigurationError`` naming the type and the contract, rather than
      letting Strawberry's ``Node._id`` ``assert isinstance(type_name, str)``
      fire as an opaque ``AssertionError`` (spec-031 Decision 4/10).
      The callable's arity / sync-ness were already
      validated at type creation - this is ONLY the per-call
      return-value check. A callable encoder is a deterministic pure
      per-(type, object) function; ``info`` is deliberately NOT passed so the
      encoder cannot easily depend on the request / actor (purity remains the
      consumer's obligation - withholding ``info`` cannot prevent I/O).
    """
    if callable(strategy):
        result = strategy(type_cls, definition.model, root)
        if not isinstance(result, str) or not result:
            raise ConfigurationError(
                f"{definition.graphql_type_name}: the Meta.globalid_strategy callable "
                f"returned {result!r}; a (type_cls, model, root) -> str encoder "
                "must return a non-empty string for the GlobalID type-name slot.",
            )
        return result
    if strategy in MODEL_LABEL_STRATEGIES:
        return definition.model._meta.label_lower
    # ``type`` (the only remaining string strategy): the GraphQL type name as
    # the default ``NameConverter`` publishes it.
    return definition.graphql_type_name


#: ``{DjangoType: published GraphQL name}`` per executable schema,
#: built once per schema from the names Strawberry published (each already
#: passed through that schema's ``NameConverter`` at build) and dropped with the
#: schema. Keyed per schema because one process-global registry can serve
#: several schemas whose converters spell one class differently.
_published_type_names: WeakKeyDictionary[Schema, dict[type, str]] = WeakKeyDictionary()


def _registered_node_definition(origin: object) -> DjangoTypeDefinition | None:
    """Return the registry definition of a Relay-Node ``DjangoType`` ``origin``, else ``None``."""
    definition = registry.get_definition(origin)
    if definition is None or not implements_relay_node(definition.origin):
        return None
    return definition


def _published_type_name_table(schema: object) -> dict[type, str]:
    """Return ``schema``'s ``{DjangoType: published name}`` table.

    Reads the schema converter's type map: the name a client of this schema sees
    as ``__typename``, and the one Strawberry's ``Node.resolve_typename`` puts in
    a ``type``-strategy GlobalID. The converter itself is never invoked: it is
    consumer code that already ran at schema build, so the published map is
    read back the way ``utils/typing.py::published_argument`` reads an
    argument's wire name. Built on first use and memoized for the schema's
    lifetime; every entry that is not a ``DjangoType`` object type is skipped.
    """
    if not isinstance(schema, Schema):
        # A non-``Schema`` probe (the ``schema=`` of the public testing helpers is
        # consumer-supplied) publishes nothing: answer the empty table unmemoized
        # (a weak key cannot be taken for most probes) and let each caller refuse
        # with its own typed ``ConfigurationError``.
        return {}
    memoized = _published_type_names.get(schema)
    if memoized is not None:
        return memoized
    table: dict[type, str] = {}
    for published_name, concrete in schema.schema_converter.type_map.items():
        definition = concrete.definition
        if isinstance(definition, StrawberryObjectDefinition) and (
            registry.get_definition(definition.origin) is not None
        ):
            table[definition.origin] = published_name
    _published_type_names[schema] = table
    return table


def published_node_type_name(schema: Schema, type_cls: type[object]) -> str | None:
    """Return the GraphQL type name ``schema`` published for ``type_cls``, or ``None``.

    The forward half of the ``type``-strategy naming authority: what a
    ``type``-strategy ``type_cls`` emits in its GlobalID type-name slot under
    ``schema``. ``None`` when ``schema`` publishes no Relay-Node object type for
    the class (it is unreachable from that schema's roots).
    """
    published = _published_type_name_table(schema).get(type_cls)
    return published if issubclass(type_cls, relay.Node) else None


def node_definition_for_published_name(schema: object, name: str) -> DjangoTypeDefinition:
    """Return the Relay-Node ``DjangoTypeDefinition`` a type-name slot names in ``schema``.

    The reverse half of the ``type``-strategy naming authority, and the
    type-name branch of ``decode_global_id`` when the decoder knows its schema.
    ``schema.get_type_by_name`` is the converter-keyed type map Strawberry's own
    ``GlobalID.resolve_type`` reads, so a ``type``-strategy id decodes by the
    same name it was minted with, under whatever ``NameConverter`` the schema
    runs; Strawberry refuses two types sharing one published name at schema
    build, so that match is unique by construction.

    A name the schema publishes nothing under falls back to the schema-less
    ``registry.definition_for_graphql_name`` (the default converter's spelling),
    accepted only when the schema publishes no object type for the definition it
    names: an id for a Relay type this schema does not expose (minted by another
    schema, or by ``testing/relay.py::global_id_for``) decodes as it would with
    no schema, while the default spelling of a type this schema publishes under
    another name stays rejected, since no id of this schema carries it. The
    write and filter decodes keep that fallback; the root ``node`` / ``nodes``
    fields then refuse the decoded type (``require_published_node``).

    Two registered Relay-Node types sharing one ``graphql_type_name`` are not
    ambiguous here when the schema publishes the name for one of them: the
    published one is the type the slot names.

    Raises:
        ConfigurationError: ``name`` is published as something other than a
            Relay-Node ``DjangoType`` (a non-``DjangoType`` object type, an
            interface, enum, scalar or union, or a ``DjangoType`` that is not
            Relay-Node-shaped), reported with the registry's miss text; or it is
            published as nothing and names no registered Relay-Node definition
            (the registry's miss / ambiguity error), or names one ``schema``
            publishes under another name.

    """
    if not isinstance(schema, Schema):
        raise ConfigurationError(
            f"decode_global_id: schema= must be a strawberry Schema, got "
            f"{introspection.kind(schema)}; pass the schema whose emitted id you are decoding.",
        )
    published = schema.get_type_by_name(name)
    if published is None:
        definition = registry.definition_for_graphql_name(name)
        if published_node_type_name(schema, definition.origin) is None:
            return definition
        raise _unpublished_name_refusal(name)
    if (
        isinstance(published, StrawberryObjectDefinition)
        and (definition := _registered_node_definition(published.origin)) is not None
    ):
        return definition
    # The registry's own miss text: under the default converter a published
    # non-Node name (``Query``, ``PageInfo``, an interface, a connection, a scalar)
    # reads exactly as the schema-less decode reports it.
    raise ConfigurationError(f"No registered Relay-Node DjangoType has GraphQL type name {name!r}")


def _unpublished_name_refusal(name: str) -> ConfigurationError:
    """Return the refusal for a type-name slot ``name`` this schema publishes no Relay type under."""
    return ConfigurationError(
        f"No Relay-Node DjangoType is published as GraphQL type {name!r} in this schema",
    )


def require_published_node(schema: Schema, type_cls: type[object], gid: str) -> str:
    """Return the name ``schema`` publishes ``type_cls`` under, refusing an unpublished type.

    ``decode_global_id`` resolves an id naming a Relay type ``schema`` does not
    publish as it would with no schema, the fallback the write and filter
    decodes keep (``node_definition_for_published_name``); a refetch field
    returning such a row hands the engine an object type outside the schema,
    which the interface-typed root ``node`` cannot resolve. The refusal quotes
    only the slot the client sent: a type-name slot reads exactly as a default
    spelling this schema publishes under another name, a model-label slot names
    the label. ``gid`` is the id ``decode_global_id`` already accepted, so its
    parse cannot fail here. The returned name is the one
    ``require_returned_node`` asks the field's return type about.

    Raises:
        ConfigurationError: ``schema`` publishes no object type for ``type_cls``.

    """
    published = published_node_type_name(schema, type_cls)
    if published is not None:
        return published
    type_name = relay.GlobalID.from_id(gid).type_name
    if "." not in type_name:
        raise _unpublished_name_refusal(type_name)
    raise ConfigurationError(
        f"model label {type_name!r} decodes to no Relay-Node DjangoType published in this schema",
    )


def node_type_returned_by(schema: Schema, field_type: GraphQLType, published_name: str) -> bool:
    """Return whether a ``field_type`` field can return the type published as ``published_name``.

    ``published_name`` names an object type ``schema`` publishes. Unwrapped of
    its list and non-null wrappers, an object return holds only that object
    type, where the engine would complete any row for a type with no
    ``is_type_of``; an abstract return (``relay.Node``, a narrower interface, a
    union) holds the object types ``GraphQLSchema.is_sub_type`` names, asked of
    ``schema``'s graphql-core schema as graphql-core's own
    ``ensure_valid_runtime_type`` asks it when a row completes.
    """
    node = require_instance(schema._schema.get_type(published_name), GraphQLObjectType)
    return is_type_sub_type_of(schema._schema, node, get_named_type(field_type))


def require_returned_node(
    schema: Schema,
    field_type: GraphQLType,
    published_name: str,
    gid: str,
) -> None:
    """Refuse a published node type a field returning ``field_type`` cannot return.

    ``published_name`` is the object type ``require_published_node`` found for
    the decoded type in ``schema``; ``field_type`` is the resolving field's
    return type as ``schema`` published it (``node_type_returned_by`` asks
    whether it holds the type). A row of any other type would run the type's
    queryset and then complete as graphql-core's uncoded "Expected value of
    type" or "must resolve to an Object type at runtime" error, as Strawberry's
    union "cannot be resolved for the field", or, under an object type with no
    ``is_type_of``, as that type with the wrong ``__typename``. The refusal
    quotes only the slot the client sent, as ``require_published_node``'s does.

    Raises:
        ConfigurationError: ``field_type`` cannot hold the type published as
            ``published_name``.

    """
    if node_type_returned_by(schema, field_type, published_name):
        return
    type_name = relay.GlobalID.from_id(gid).type_name
    if "." not in type_name:
        raise ConfigurationError(f"GraphQL type {type_name!r} is not a type this field returns")
    raise ConfigurationError(
        f"model label {type_name!r} decodes to a Relay-Node DjangoType this field does not return",
    )


# Sentinel attribute stamped on every framework-installed ``resolve_typename``
# closure (``_install_typename_closure``). The override test below keys on it
# so a framework closure inherited from a CONCRETE Relay parent through the MRO
# is never mistaken for a consumer override - without the marker, a concrete
# Relay child of a concrete Relay parent would see the parent's installed
# closure fail the stored-function identity test and be misclassified ``custom``
# (silently encode-only, audit-blind, and spuriously both-declared when the
# child carries its own ``Meta.globalid_strategy``). The attribute lives on the
# plain function, which a wrapper's ``__func__`` holds.
_FRAMEWORK_CLOSURE_MARKER = "_dsf_globalid_framework_closure"


def install_globalid_typename_resolver(
    type_cls: type[relay.Node],
    definition: DjangoTypeDefinition,
    globalid_setting: GlobalIDStrategy | None,
) -> None:
    """Inject the strategy-parameterized ``resolve_typename`` default (Phase 2.5).

    Runs alongside ``install_relay_node_resolvers`` for every Relay-Node-shaped
    type, in the ordered steps of spec-031 Decision 10:

    0. **Re-entrancy guard.** If ``definition.effective_globalid_strategy`` is
       already set, this type was processed in a prior (possibly partial)
       finalize run - skip override-detection, recording, and install, leaving
       the recorded classification and any installed closure intact
       (spec-031 Decision 10). Load-bearing: a Phase-2.5 raise (including the
       model-label-routing audit) leaves every type ``finalized = False``, so a
       re-run re-enters the finalizer loop; without this guard the override
       test would re-run against the *now-installed framework closure* and
       misclassify the type ``custom``.
    1. **Override detection.** If the consumer overrode ``resolve_typename``:
       declaring an explicit ``Meta.globalid_strategy`` too is a both-declared
       conflict -> ``ConfigurationError`` (the schema-wide
       ``RELAY_GLOBALID_STRATEGY`` setting is NOT a conflict - only the per-type
       ``Meta`` key collides); otherwise the effective strategy is ``custom``,
       install nothing (the override owns the slot).
    2. **No override.** Resolve the raw strategy by precedence (spec-031 Decision 5):
       ``Meta.globalid_strategy``, else the passed ``globalid_setting`` (the
       finalizer's once-per-finalization validated setting snapshot, never a
       per-type setting read), else ``DEFAULT_GLOBALID_STRATEGY``; install the
       framework closure for
       ``model`` / ``type+model`` / ``callable`` (the closure validates a
       non-empty ``str`` callable return); install NOTHING for ``type``
       (Strawberry's default returns ``info.path.typename``, the name the
       executing schema published for the type) - UNLESS the MRO-resolved
       attribute is a framework closure inherited from a concrete Relay parent,
       in which case ``type`` installs its own closure too, one that reads the
       same ``info.path.typename``: the inherited closure captured the PARENT's
       definition and would otherwise keep shadowing Strawberry's default,
       emitting the parent's payload.
    3. **Record** the classification string (``model`` / ``type`` /
       ``type+model`` / ``callable`` / ``custom``) on
       ``definition.effective_globalid_strategy`` - the single value decode and
       the strategy-aware filter read, and the step-0 sentinel.
    """
    if definition.effective_globalid_strategy is not None:
        return

    existing = introspection.mro_attr(type_cls, "resolve_typename")
    existing_func = read_attr(existing, "__func__", existing)
    inherits_closure = read_attr(existing_func, _FRAMEWORK_CLOSURE_MARKER, None) is True
    # An override is any declared shape Strawberry calls with ``(root, info)``
    # (classmethod, staticmethod, plain function), by ``introspection.overrides``'
    # MRO-aware function identity, the discriminator ``install_relay_node_resolvers``
    # uses. Not one: a method inherited unchanged from ``relay.Node`` or re-exported
    # from it, ``resolve_typename = None``, and a framework closure a concrete Relay
    # parent installed (the step-0 guard covers the same definition across re-runs,
    # only the marker a different definition). A consumer override inherited from an
    # abstract base lacks the marker, so it still classifies ``custom``.
    if (
        existing_func is not None
        and not inherits_closure
        and introspection.overrides(type_cls, relay.Node, "resolve_typename")
    ):
        if definition.globalid_strategy is not None:
            raise ConfigurationError(
                f"{definition.graphql_type_name}: declares both a resolve_typename "
                "override and an explicit Meta.globalid_strategy. These are two "
                "contradictory sources for the GlobalID type-name slot; declare a "
                "resolve_typename override OR Meta.globalid_strategy, not both.",
            )
        definition.effective_globalid_strategy = "custom"
        return

    from .base import DEFAULT_GLOBALID_STRATEGY  # noqa: PLC0415 - import cycle

    strategy = definition.globalid_strategy
    if strategy is None:
        strategy = DEFAULT_GLOBALID_STRATEGY if globalid_setting is None else globalid_setting
    classification = "callable" if callable(strategy) else strategy

    if classification != "type" or inherits_closure:
        _install_typename_closure(type_cls, definition, strategy)
    definition.effective_globalid_strategy = classification


def _install_typename_closure(
    type_cls: type[relay.Node],
    definition: DjangoTypeDefinition,
    strategy: GlobalIDStrategy,
) -> None:
    """Install the framework ``resolve_typename`` classmethod capturing ``strategy``.

    The closure mirrors Strawberry's ``resolve_typename(root, info)`` seam and is
    installed via ``setattr(type_cls, "resolve_typename", classmethod(...))``.
    The strategy is resolved once here (at finalization), not per request, so the
    ``id``-resolution hot path does no strategy lookup (spec-031 Decision 5).
    ``model`` / ``type+model`` / ``callable`` always reach here; ``type``
    reaches here only when shadowing a framework closure inherited from a
    concrete Relay parent (otherwise ``type`` keeps Strawberry's default), and
    its closure answers exactly what that default answers - the name the
    executing schema published for the type (``info.path.typename``) - so a
    ``type`` child under a converter emits the same slot as a ``type`` type
    that installed nothing. The closure is stamped with
    ``_FRAMEWORK_CLOSURE_MARKER`` so the override test never mistakes it -
    inherited through a subclass's MRO - for a consumer override.
    """
    if strategy == "type":
        # Strawberry's own ``Node.resolve_typename`` (``info.path.typename``): the name the
        # executing schema published for the type. Read once here, off the hot path; the
        # cast restates the classmethod's declared signature, which ``__func__`` reads ``Any``.
        node_default = cast(
            "Callable[[type[object], object, Info[object, object]], str]",
            relay.Node.resolve_typename.__func__,
        )

        def resolve_typename(
            cls: type[_RelayDjangoType],
            root: object,
            info: Info[object, object],
        ) -> str:
            return node_default(cls, root, info)

    else:

        def resolve_typename(
            cls: type[_RelayDjangoType],
            root: object,
            info: Info[object, object],
        ) -> str:
            # Strawberry's resolve_typename seam passes ``(cls, root, info)``; the
            # encoder contract excludes ``info``, so only ``root`` is
            # forwarded to ``encode_typename``.
            del info
            return encode_typename(definition, strategy, cls, root)

    setattr(resolve_typename, _FRAMEWORK_CLOSURE_MARKER, True)
    # basedpyright: a runtime classmethod install; it rejects the ``classmethod`` for
    # ``Node.resolve_typename``
    type_cls.resolve_typename = classmethod(resolve_typename)  # pyright: ignore[reportAttributeAccessIssue]


def model_for_label_slot(label: str) -> type[models.Model] | None:
    """Return the installed model a model-label ``type_name`` slot names, or ``None``.

    The one reading of a model-label slot (``"app_label.modelname"``), shared by
    ``decode_global_id`` and the GlobalID filter's target check
    (``filters/base.py::_slot_names_target``). It asks ``apps.get_model``, so Django's
    own rule holds: the app label is exact, the model name case-insensitive
    (``library.BOOK`` and ``library.Book`` name ``library.book``; ``Library.book``
    names nothing). Ids this package emits always carry ``label_lower``
    (``encode_typename``). A slot naming no installed model is ``None``.
    """
    app_label, _, model_name = label.partition(".")
    try:
        return apps.get_model(app_label, model_name)
    except LookupError:
        return None


def decode_global_id(
    gid: object,
    *,
    schema: Schema | None = None,
) -> tuple[type[_RelayDjangoType], str]:
    """Decode a ``GlobalID`` to its ``(DjangoType, node_id)`` via resolve-then-enforce.

    The decode half of the GlobalID-encoding feature (spec-031 Decision 8), and the
    one decode primitive three call paths share:

    - the root ``node(id:)`` / ``nodes(ids:)`` fields, through
      ``django_strawberry_framework/relay.py::_decode_or_graphql_error``, which
      converts the uniform ``ConfigurationError`` below into a ``GraphQLError``
      carrying the ``GLOBALID_INVALID`` extensions code, and which then refuse,
      with the same code, a decoded type the executing schema does not publish
      (``require_published_node``) or the field does not return
      (``require_returned_node``);
    - the write side's typed-id decode,
      ``_decode_and_coerce``, which
      ``decode_model_global_id`` and the batched relation-id decode run;
    - the public re-export ``testing/relay.py::decode_global_id``.

    Because those callers feed it arbitrary client-controlled input, every
    failure mode surfaces ONE uniform ``ConfigurationError`` (the
    ``RelatedFilter``-style fail-loud message naming the resolution attempt)
    rather than leaking Strawberry's ``GlobalIDValueError`` or Python's
    ``KeyError`` / ``AttributeError`` / ``TypeError``.

    Steps (the candidate resolution and strategy check follow spec-031 Decision 8):

    - **Input gate.** A value outside ``(relay.GlobalID, str)`` (``None``, an
      ``int``, a lazy proxy of a ``str``) is rejected up front, before any parse;
      a lazy proxy standing for a ``relay.GlobalID`` passes ``isinstance`` and is
      read through the proxy.
    - **Parse.** A ``relay.GlobalID`` is read directly; a ``str`` is parsed via
      ``relay.GlobalID.from_id`` (catching the ``ValueError`` superset that covers
      ``GlobalIDValueError``). An empty ``type_name`` or empty ``node_id`` is
      rejected (``from_id`` does not enforce non-empty slots; the encoder never
      emits an empty type-name slot, and the id it emits for a blank node id, a
      blank primary key or a blank value in a ``relay.NodeID`` column, is refused
      here too).
    - **Resolve a candidate.** A model-label slot (the ``type_name``
      contains a dot, ``"app_label.modelname"``) resolves via
      ``model_for_label_slot`` (app label exact, model name case-insensitive) ->
      ``registry.get(model)`` (the primary / lone type, honoring ``Meta.primary``).
      A GraphQL-type-name slot (no dot) is the name the EMITTING SCHEMA
      published for the type (what Strawberry's default ``resolve_typename``
      reads off ``info.path.typename``), so it resolves
      through that schema: ``node_definition_for_published_name(schema, name)``
      (``schema.get_type_by_name``, the converter-keyed type map Strawberry's own
      ``GlobalID.resolve_type`` reads), falling back to the default spelling
      only for a Relay type the schema does not publish at all. Every
      request-time caller passes the executing schema
      (``utils/typing.py::strawberry_schema_from_info``). A schema-less call -
      the public helper used outside a request - resolves via
      ``registry.definition_for_graphql_name`` (keyed on ``graphql_type_name``,
      the spelling the default ``NameConverter`` publishes, Relay-Node
      definitions only).
    - **Enforce the recorded strategy permits the payload shape.** Reads
      the candidate's stamped ``effective_globalid_strategy``: a model-label
      payload is permitted iff the strategy is in ``MODEL_LABEL_STRATEGIES``
      (``model`` / ``type+model``); a type-name payload iff it is in
      ``TYPE_NAME_STRATEGIES`` (``type`` / ``type+model``). ``callable`` / ``custom`` are in neither
      membership (encode-only: no decode path exists), and an absent (``None``)
      strategy (a non-Relay-Node ``DjangoType`` or a mid-state type) is rejected -
      so a crafted ID cannot resolve to a type that cannot be a Node. The
      rejection names the cause: an encode-only strategy, or the one payload
      shape a ``model`` / ``type`` strategy decodes.

    Returns ``(target_type, node_id)`` where ``target_type`` is the resolved
    ``DjangoType`` class (``definition.origin``) and ``node_id`` is the parsed id
    string.
    """
    is_str_gid = is_str(gid)
    if not (is_str_gid or isinstance(gid, relay.GlobalID)):
        raise ConfigurationError(
            f"decode_global_id: expected a relay.GlobalID or its base64 string, got "
            f"{introspection.kind(gid)}. A GlobalID must be the encoded id, not a raw payload.",
        )

    if is_str_gid:
        raw_gid = introspection.text(gid)
        try:
            decoded = relay.GlobalID.from_id(raw_gid)
        except ValueError as exc:
            raise ConfigurationError(
                f"decode_global_id: {raw_gid!r} is not a valid GlobalID (malformed base64 or "
                "not a 'type_name:node_id' shape).",
            ) from exc
    else:
        # Not a ``str``, so the real-class gate above admitted a ``GlobalID``.
        decoded = gid

    type_name = decoded.type_name
    node_id = decoded.node_id
    if not type_name or not node_id:
        raise ConfigurationError(
            f"decode_global_id: GlobalID has an empty slot (type_name={type_name!r}, "
            f"node_id={node_id!r}); both must be non-empty.",
        )

    is_model_label = "." in type_name
    if is_model_label:
        model = model_for_label_slot(type_name)
        if model is None:
            raise ConfigurationError(
                f"decode_global_id: model label {type_name!r} resolves to no installed "
                "Django model.",
            )
        target_type = registry.get(model)
        if target_type is None:
            raise ConfigurationError(
                f"decode_global_id: model {type_name!r} has no registered (primary) "
                "Relay-Node DjangoType to decode to.",
            )
        definition = registry.get_definition(target_type)
    else:
        definition = (
            registry.definition_for_graphql_name(type_name)
            if schema is None
            else node_definition_for_published_name(schema, type_name)
        )
        target_type = definition.origin

    strategy = definition.effective_globalid_strategy if definition is not None else None
    if strategy is None:
        raise ConfigurationError(
            f"decode_global_id: {type_name!r} resolves to a type with no recorded GlobalID "
            "strategy; it is not a framework-decodable Relay-Node DjangoType.",
        )
    model_ok = strategy in MODEL_LABEL_STRATEGIES
    type_ok = strategy in TYPE_NAME_STRATEGIES
    if not (model_ok if is_model_label else type_ok):
        # The strategy decodes the other payload shape, or (in neither membership) none.
        if model_ok:
            reason = "decodes only a model-label payload"
        elif type_ok:
            reason = "decodes only a type-name payload"
        else:
            reason = "is encode-only (no decode path exists)"
        raise ConfigurationError(
            f"decode_global_id: {type_name!r} ({'model-label' if is_model_label else 'type-name'} "
            f"payload) is not decodable: the candidate's {strategy!r} strategy {reason}.",
        )

    # A recorded strategy is only ever stamped on a Relay-Node-shaped type
    # (``install_globalid_typename_resolver``), so a candidate that is not one is a defect.
    if not implements_relay_node(target_type):
        raise ConfigurationError(
            f"decode_global_id: {type_name!r} resolves to {target_type.__name__}, which records "
            f"the {strategy!r} GlobalID strategy but is not a Relay Node.",
        )
    return target_type, node_id


class GlobalIDDecode(Enum):
    """The outcome code of a typed ``GlobalID`` decode.

    A non-raising classification the caller maps to its own error surface
    (a ``FieldError`` on ``id`` or on the relation field), so the decode +
    model-check + pk-coercion contract is single-sourced while the error shape
    stays caller-specific.
    """

    OK = "ok"
    DECODE_FAILED = "decode_failed"  # malformed / unresolvable type slot.
    WRONG_MODEL = "wrong_model"  # decoded to a type whose model != the expected one.
    UNCOERCIBLE_PK = "uncoercible_pk"  # right model, but no column value names a row by this id.


class DecodeOk(NamedTuple):
    """The ``GlobalIDDecode.OK`` result of a write decode.

    ``pk`` is a primary-key value from ``decode_model_global_id``, and the coerced
    id-slot value, not yet mapped to a primary key, from ``_decode_and_coerce``.
    ``resolved_type`` is the decoded ``DjangoType``.
    """

    status: Literal[GlobalIDDecode.OK]
    pk: object
    resolved_type: type[_RelayDjangoType]


class DecodeRefusal(NamedTuple):
    """A refused write decode: every status but ``OK``.

    ``pk`` is ``None``; ``resolved_type`` is the decoded ``DjangoType`` when decode
    itself succeeded (``None`` when ``DECODE_FAILED``).
    """

    status: Literal[
        GlobalIDDecode.DECODE_FAILED,
        GlobalIDDecode.WRONG_MODEL,
        GlobalIDDecode.UNCOERCIBLE_PK,
    ]
    pk: None
    resolved_type: type[_RelayDjangoType] | None


#: The structured result of both write decodes, told apart by ``status``.
DecodeResult = DecodeOk | DecodeRefusal


def _real_pk_source(resolved_type: type[_RelayDjangoType]) -> models.QuerySet[models.Model]:
    """Return the default-manager queryset the NodeID -> real-pk lookups read.

    Every write decode runs inside ``open_write_pipeline``, which pins the
    transaction alias, so the lookup reads through that alias instead of the
    router's default read database. Standalone decode callers have no pipeline
    and keep the default-manager read.
    """
    pipeline = current_write_pipeline()
    using = None if pipeline is None else pipeline.alias
    return base_queryset(model_for(resolved_type), using=using)


def _decode_and_coerce(
    value: object,
    expected_model: type[models.Model],
    *,
    schema: Schema | None = None,
) -> DecodeResult:
    """Decode + model-check + coerce a typed ``GlobalID`` WITHOUT the real-pk lookup.

    The query-free half of ``decode_model_global_id`` shared by the single-id
    primitive and the batched set decode
    (``utils/write_values.py::decode_visible_relation_ids``): decode the value
    via ``decode_global_id`` (shape-only, under ``schema``, the executing
    schema whose published type names a ``type``-strategy slot carries), verify the resolved type's model
    **is** ``expected_model``, and coerce ``node_id`` through the resolved
    type's id field via ``_coerce_pk_or_none`` (the SAME coercer the node field
    uses, so an uncoercible literal never reaches the ORM as a raw
    ``ValueError``). A NodeID attribute that is no model field is refused as
    ``UNCOERCIBLE_PK``: a write finds its row by a column, and the id's text taken as
    a primary key could name another row.

    Returns a :class:`DecodeResult` whose ``pk`` is the COERCED id-slot value when
    ``status is GlobalIDDecode.OK``. The caller maps it to the real primary key through
    ``_resolve_real_pks_batched``, which passes a ``"pk"`` slot's value on without a
    query and gives ``None`` for any other slot's value that matches no row. Every
    other status is final.
    """
    try:
        resolved_type, node_id = decode_global_id(value, schema=schema)
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        return DecodeRefusal(GlobalIDDecode.DECODE_FAILED, None, None)
    if model_for(resolved_type) is not expected_model:
        return DecodeRefusal(GlobalIDDecode.WRONG_MODEL, None, resolved_type)
    has_field = _node_id_slot(resolved_type)[1] is not None
    pk = _coerce_pk_or_none(resolved_type, node_id) if has_field else None
    if pk is None:
        return DecodeRefusal(GlobalIDDecode.UNCOERCIBLE_PK, None, resolved_type)
    return DecodeOk(GlobalIDDecode.OK, pk, resolved_type)


def _resolve_real_pks_batched(
    pending: list[tuple[type[_RelayDjangoType], object]],
) -> list[object]:
    """Map coerced NodeID-attr values to real pks with one query per ``(type, id_attr)``.

    Write consumers use the result as an actual primary key (``get(pk=...)``, a relation
    ``pk__in``), so a NodeID over a non-pk column must map to the row's pk.
    ``pending`` carries one ``(resolved_type, coerced)`` pair per successful
    ``_decode_and_coerce`` result. The default primary-key shape passes
    through without a query. Each remaining group reads via
    ``_real_pk_source`` in one ``id_attr__in`` query. Each requested slot takes
    the primary key of the last fetched row holding the requested field
    value by ``identity_key``, matching ``_order_nodes``. Both
    paths order by pk when the queryset has no order. An unmatched value maps to
    ``None``, which the caller refuses. Callers apply the visibility check
    downstream.
    """
    results: list[object] = [None] * len(pending)
    groups: dict[tuple[type[_RelayDjangoType], str, ModelField | None], list[int]] = {}
    for index, (resolved_type, _coerced) in enumerate(pending):
        id_attr, field = _node_id_slot(resolved_type)
        if id_attr == "pk":
            results[index] = pending[index][1]
            continue
        groups.setdefault((resolved_type, id_attr, field), []).append(index)
    for (resolved_type, id_attr, field), indices in groups.items():
        source = _real_pk_source(resolved_type).filter(
            **{f"{id_attr}__in": [pending[i][1] for i in indices]},
        )
        source = _node_lookup_order(source, id_attr)
        pairs: list[tuple[object, object]] = list(source.values_list(id_attr, "pk"))
        found: dict[object, object] = {}
        for attr, pk in pairs:
            found[identity_key(field, attr)] = pk
        for i in indices:
            results[i] = found.get(identity_key(field, pending[i][1]))
    return results


def decode_model_global_id(
    value: object,
    expected_model: type[models.Model],
    *,
    schema: Schema | None = None,
) -> DecodeResult:
    """Decode a typed ``GlobalID`` to a primary-key value of ``expected_model``, or a refusal.

    The optional executing ``schema`` supplies the published names used by the
    ``type`` strategy. The decoded model must be ``expected_model``. The id slot is
    coerced through ``_coerce_pk_or_none``. Any slot other than ``"pk"``, such as the
    column a ``relay.NodeID`` names, is then mapped to the row's primary key through
    ``_resolve_real_pks_batched``, on the active write pipeline's alias when one is bound.

    A decode failure, a different model, an uncoercible key, a slot that names no model
    field, or a mapped value no row holds returns a refused ``GlobalIDDecode`` status for the
    caller to translate. A ``"pk"`` slot's key is returned without asking whether its row
    exists. An exception the coercion or the lookup raises propagates.

    The batched set decoder uses the same query-free ``_decode_and_coerce``
    step, followed by ``_resolve_real_pks_batched``.
    """
    intermediate = _decode_and_coerce(value, expected_model, schema=schema)
    if intermediate.status is not GlobalIDDecode.OK:
        return intermediate
    resolved_type = intermediate.resolved_type
    real_pk = _resolve_real_pks_batched([(resolved_type, intermediate.pk)])[0]
    if real_pk is None:
        return DecodeRefusal(GlobalIDDecode.UNCOERCIBLE_PK, None, resolved_type)
    return DecodeOk(GlobalIDDecode.OK, real_pk, resolved_type)


def _node_lookup_order(
    source: models.QuerySet[models.Model],
    id_attr: str,
) -> models.QuerySet[models.Model]:
    """Give unordered custom NodeID lookups the same tie-break on reads and writes."""
    return source if id_attr == "pk" or source.ordered else source.order_by("pk")


def _order_nodes(
    cls: type[_RelayDjangoType],
    results: Sequence[_ModelT],
    values: Sequence[object],
    id_attr: str,
    *,
    field: ModelField | None,
    required: bool,
) -> list[_ModelT | None]:
    """Re-order ``results`` to match ``values`` (same contract as strawberry-django's map_results).

    Same contract as
    ``strawberry_django/relay/utils.py::resolve_model_nodes #"def map_results"``: build
    an index of the rows and emit one entry per requested value. Both sides are keyed by
    ``utils/querysets.py::identity_key`` through ``field``, the id slot's field
    (``_node_id_slot``, as ``_node_values`` resolved it): the row's value
    of that column and the coerced id compare as the column's Python value, so a row
    matches every id spelling that value (an unconstrained decimal ``2.50`` is the
    stored ``2.5``, an aware datetime in any offset is the row read back in UTC); a
    slot naming no model field keys both by ``str``. A ``None`` value
    is an id that coerced to no column value; it is emitted as ``None`` (a required
    miss already raised in ``_node_values``).

    ``required=True`` raises the model's ``DoesNotExist`` for any missing
    key - homogeneous with ``_node_values``'s uncoercible-id miss so
    consumers writing visibility-aware exception handling can catch a
    single exception type for the "required missing id" semantic.
    ``required=False`` emits ``None`` for missing keys. Rows sharing one key
    (a ``relay.NodeID`` over a non-unique column) answer with the last row
    the queryset yields, as upstream's ``map_results`` does.
    """
    index = {identity_key(field, _row_id_value(obj, id_attr, field)): obj for obj in results}
    output: list[_ModelT | None] = []
    model = model_for(cls)
    for value in values:
        if value is None:
            output.append(None)
            continue
        found = index.get(identity_key(field, value))
        if required and found is None:
            raise model.DoesNotExist(
                f"{model.__name__}: no row matching {id_attr}={str(value)!r}.",
            )
        output.append(found)
    return output


def _row_id_value(obj: models.Model, id_attr: str, field: ModelField | None) -> object:
    """Return ``obj``'s value of its id slot: the column's own value when the slot is a field.

    ``Field.value_from_object`` reads the column (a key's ``attname``, never the related
    row its descriptor loads), the value the ``__in`` filter compared; a slot naming no
    concrete field reads ``id_attr`` itself.
    """
    if isinstance(field, models.Field):
        return object_result(field.value_from_object, obj)
    return read_attr(obj, id_attr)


#: The ``SyncMisuseError`` recourse ``_resolve_nodes_default`` appends when the type's
#: ``get_queryset`` is ``async def`` on the sync branch: the Relay node defaults await
#: the same hook on the async branch.
_RELAY_ASYNC_RECOURSE = (
    "The Relay node defaults only await async get_queryset hooks on the async "
    "branch; either invoke the Relay node default from an async resolver, or "
    "redefine get_queryset as a sync method."
)


def _resolve_nodes_default(
    cls: type[_RelayDjangoType],
    *,
    info: Info[object, object],
    node_ids: Iterable[object] | None = None,
    required: bool = False,
) -> AwaitableOrValue[models.QuerySet[models.Model] | list[models.Model | None]]:
    """Default ``Node.resolve_nodes`` - order-preserving, missing-aware.

    Signature mirrors ``strawberry.relay.Node.resolve_nodes`` after
    ``classmethod`` binding: ``(cls, *, info, node_ids, required=False)``.
    The package installs no ``resolve_node``: Strawberry's own
    ``strawberry/relay/types.py::Node.resolve_node`` answers a single id as
    ``resolve_nodes(node_ids=[node_id])``, and ``relay.py::DjangoNodeField``
    makes that call itself for a type that keeps it, so ``node(id:)``,
    ``relay.node()`` and ``GlobalID.resolve_node`` read one id through this
    default, or through a consumer's ``resolve_nodes`` override, with the same
    answer a batch gives it.
    ``node_ids`` defaults to ``None`` here (Strawberry's upstream slot is
    a required keyword argument) so the package can offer the bulk-fetch
    "no ids -> full queryset" path documented in the spec without
    forcing callers to thread ``node_ids=None`` explicitly.

    When ``node_ids`` is ``None`` returns the filtered queryset (the
    caller materializes via iteration as needed). When ``node_ids`` is
    provided, returns a list whose indexes correspond 1:1 with
    ``node_ids``: ``required=False`` yields ``None`` for missing ids,
    ``required=True`` raises the model's ``DoesNotExist`` for missing
    ids.

    The executor driving the operation is read from
    ``utils/execution_mode.py::async_execution`` so async
    ``get_queryset`` hooks are awaited before the id filter; in the
    async branch the caller must ``await`` the call to obtain either
    the queryset (``node_ids=None``) or the order-preserving list
    (``node_ids`` provided). Sync resolver contexts cannot await an
    async ``get_queryset`` hook and surface ``SyncMisuseError`` (a
    ``ConfigurationError`` subclass that also inherits ``RuntimeError``)
    instead.

    The cooperative deadline (``resource_policy.py::check_deadline``) is
    checked first, ahead of the execution-mode branch, so one check covers
    both modes for every caller: the package refetch fields, Strawberry's own
    ``relay.node()`` field, and a consumer's ``GlobalID.resolve_node``.
    """
    check_deadline(info)
    id_attr = cls.resolve_id_attr()
    if async_execution():
        return _resolve_nodes_async(cls, id_attr, node_ids, info=info, required=required)
    qs = apply_type_visibility_sync(cls, initial_queryset(cls), info, _RELAY_ASYNC_RECOURSE)
    if node_ids is None:
        return qs
    qs, values, field = _filter_node_ids(cls, qs, id_attr, node_ids, required=required)
    return _order_nodes(cls, list(qs), values, id_attr, field=field, required=required)


async def _resolve_nodes_async(
    cls: type[_RelayDjangoType],
    id_attr: str,
    node_ids: Iterable[object] | None,
    *,
    info: Info[object, object],
    required: bool,
) -> models.QuerySet[models.Model] | list[models.Model | None]:
    """Async sibling of ``_resolve_nodes_default``.

    Awaits the ``get_queryset`` hook before applying the id filter so
    async ``get_queryset`` hooks are honored. Returns the queryset
    directly when ``node_ids`` is ``None`` (the caller materializes via
    ``async for``); when ``node_ids`` is provided, materializes via
    ``async for`` and returns the order-preserving list shape.
    """
    qs = await apply_type_visibility_async(cls, initial_queryset(cls), info)
    if node_ids is None:
        return qs
    qs, values, field = _filter_node_ids(cls, qs, id_attr, node_ids, required=required)
    results = [obj async for obj in qs]
    return _order_nodes(cls, results, values, id_attr, field=field, required=required)


def _filter_node_ids(
    cls: type[_RelayDjangoType],
    queryset: models.QuerySet[models.Model],
    id_attr: str,
    node_ids: Iterable[object],
    *,
    required: bool,
) -> tuple[models.QuerySet[models.Model], list[object], ModelField | None]:
    """Filter the visible rows on the same database that prepared the id values."""
    alias = queryset.db
    values, field = _node_values(cls, id_attr, node_ids, alias=alias, required=required)
    # Keep one alias for preparation and execution, including when a router chose it.
    filtered = queryset.using(alias).filter(
        **{f"{id_attr}__in": [value for value in values if value is not None]},
    )
    return _node_lookup_order(filtered, id_attr), values, field


def uses_default_resolve_nodes(cls: type[_RelayDjangoType]) -> bool:
    """Return whether the type uses the framework's default batch resolver."""
    method = cls.resolve_nodes
    return read_attr(method, "__func__", method) is _resolve_nodes_default


# Single source of truth for the Relay resolver method names the package
# defaults, plus the implementation each one maps to: the package's own for
# ``resolve_id_attr`` and ``resolve_nodes``, Strawberry's for ``resolve_id``.
# ``resolve_node`` is absent: Strawberry's ``Node.resolve_node`` delegates to
# ``resolve_nodes``. Iterated by ``install_relay_node_resolvers``; appears
# nowhere else.
_RELAY_RESOLVER_DEFAULTS: tuple[tuple[str, Callable[..., object]], ...] = (
    ("resolve_id", _STRAWBERRY_RESOLVE_ID),
    ("resolve_id_attr", _resolve_id_attr_default),
    ("resolve_nodes", _resolve_nodes_default),
)


def install_relay_node_resolvers(type_cls: type[relay.Node]) -> None:
    """Install the ``resolve_*`` resolvers via the stored-function identity test.

    Step 0 stamps the type's resolved Relay id attribute
    (``_stamp_relay_id_attr``) - the one-time scan whose result the
    installed ``resolve_id_attr`` default reads per call instead of
    re-running Strawberry's annotation walk per row.

    For each ``(name, default)`` pair in ``_RELAY_RESOLVER_DEFAULTS``:

    - Look up the inherited method on ``type_cls`` (resolves through MRO
      to ``relay.Node``'s default if no consumer override exists).
    - Compare its stored function with ``relay.Node``'s
      (``utils/introspection.py::overrides``). When they match (or ``existing`` is
      ``None``), the consumer has not overridden the
      method and the framework default is installed via
      ``setattr(type_cls, attr, classmethod(default))``.
    - When they differ, the consumer's override wins and is preserved.

    Same contract as ``strawberry_django/type.py::_process_type``
    (the ``if issubclass(cls, relay.Node)`` branch). This installer compares
    the inherited resolver's stored function. The ``is_type_of`` installer
    checks class-local ``__dict__`` membership. The declaration check tests
    whether the class or any validated interface entry subclasses ``relay.Node``.
    """
    _ = _stamp_relay_id_attr(type_cls)
    for attr, default_impl in _RELAY_RESOLVER_DEFAULTS:
        existing = introspection.mro_attr(type_cls, attr)
        if existing is None or not introspection.overrides(type_cls, relay.Node, attr):
            setattr(type_cls, attr, classmethod(default_impl))

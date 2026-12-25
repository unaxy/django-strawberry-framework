"""Permission-gate primitives and Django/Channels request-context decoding.

FilterSet and OrderSet share the SAME active-input permission contract, run by
``sets_mixins.py::ActiveInputPermissionMixin._run_permission_checks``. The
neutral primitives that walk calls are single-sited here, so the two families
cannot diverge on them: resolving the request from ``info``
(``request_from_info``, the Channels adapter), firing one
``check_<field>_permission`` gate with its per-class dedup and async refusal
(``invoke_permission_method``), and reading the gates a flat relation path
fires (``relation_path_gates``, ``flat_path_gates``). The family-specific shape lives on
``sets_mixins.ActiveInputPermissionAttrs`` (one instance per set class) and the
mixin's hooks.

It depends on neither family package (it operates on a duck-typed ``cls`` that
exposes the per-family permission methods), so both can import it without a
cycle -- same contract as ``utils/connections.py`` / ``utils/inputs.py``.

``walk_declared_relation_path`` reads a flat relation path as the declared
branch chain it spells. The flat-path gates fire along it, and
``filters/sets.py::FilterSet`` applies each hop's target visibility along the same
chain, so authorization and row scoping never disagree about which branches a
flat leaf walks.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from io import BytesIO
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, TypeAlias, TypeGuard, overload

from django.apps import apps
from django.core.handlers.asgi import ASGIRequest
from django.db import router
from django.db.models.constants import LOOKUP_SEP
from django.http import HttpRequest
from graphql import GraphQLError

from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.types.definition import DjangoTypeDefinition

from . import introspection
from ._narrowing import (
    class_namespace,
    dict_get,
    is_class,
    is_mapping,
    is_real_instance,
    is_str,
    optional_instance,
    read_attr,
    require,
    require_instance,
)
from .input_values import (
    is_inactive_value,
)
from .querysets import reject_async_in_sync_context, relation_target_type
from .relations import (
    descendant_relation_path,
    field_name_paths,
    field_named_path,
    is_model_class,
    leading_relation_hops,
    row_key_names,
)
from .strings import flatten_lookup_path

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping

    from django.db import models

    from django_strawberry_framework.sets_mixins import ActiveInputPermissionMixin
    from django_strawberry_framework.types.base import DjangoType

    #: A Channels connection scope as the adapter holds it. A scope its producer typed
    #: is ``str``-keyed (an ASGI scope); one read reflectively off a context object is
    #: proven a ``Mapping`` only, since walking a hostile mapping's keys to prove them
    #: strings would dispatch its ``__iter__``. The adapter reads it by ``str`` key, which
    #: both forms answer.
    ChannelsScope: TypeAlias = Mapping[str, object] | Mapping[object, object]
    #: A ``ChannelsScope`` proven mutable, for the per-scope state the package stores on it.
    MutableChannelsScope: TypeAlias = MutableMapping[str, object] | MutableMapping[object, object]

# Recourse text shared by every ``check_<field>_permission`` async-guard raise. A
# filter / order permission gate is fired synchronously (on the async surface it
# runs on a ``sync_to_async`` worker: for a filter set, the one ``FilterSet.apply_async``
# builds the set in), so it can never await; an
# ``async def`` gate returns a TRUTHY, orphaned coroutine and a naive call would
# treat that as a silent success -- an authorization BYPASS. Mirrors
# ``mutations/permissions.py::_PERMISSION_ASYNC_RECOURSE``.
_GATE_ASYNC_RECOURSE = (
    "A FilterSet / OrderSet permission gate runs synchronously, so it cannot await "
    "an async hook; redefine check_<field>_permission as a sync method (def, not "
    "async def)."
)


__all__ = [
    "ChannelsRequestAdapter",
    "extract_branch_value",
    "invoke_permission_method",
    "request_from_info",
    "resolve_auth_aliases",
]


#: The request attributes the adapter reads off Django's own request over the scope.
#: Strawberry's ``ChannelsRequest`` has no ``COOKIES`` or ``path`` and keys ``headers``
#: by lower-case name only; the WebSocket consumer has none of the four.
_DJANGO_REQUEST_ATTRS = frozenset(
    {
        "COOKIES",
        "headers",
        "method",
        "path",
    },
)


class ChannelsRequestAdapter:
    """Request-like wrapper for Strawberry's Channels context values.

    The HTTP consumer supplies a ``ChannelsRequest`` whose scope lives at
    ``request.consumer.scope``. The WebSocket consumer supplies itself, with the
    scope directly at ``request.scope``. For both shapes this adapter reads
    ``user``, ``session`` and ``scope`` from the connection scope, ``headers``,
    ``COOKIES``, ``path`` and ``method`` from Django's own request over that scope,
    and ``consumer`` as the Channels consumer. Every other attribute is delegated to
    the original context value.

    The contract is deliberately duck-typed so importing this module does not
    require the optional ``channels`` dependency (spec-041 Decision 11).
    """

    def __init__(self, request: object, scope: ChannelsScope) -> None:
        """Wrap the Channels ``request`` value and ``scope`` as one request-like object."""
        self._request: object = request
        self._scope: ChannelsScope = scope

    @property
    def scope(self) -> ChannelsScope:
        """Return the resolved Channels connection scope."""
        return self._scope

    @property
    def user(self) -> object:
        """The scope's ``user`` (``AuthMiddlewareStack``-populated); ``None`` when absent."""
        return self._scope.get("user")

    @property
    def session(self) -> object:
        """The scope's ``session`` (``SessionMiddleware``-populated); ``None`` when absent."""
        return self._scope.get("session")

    @cached_property
    def _django_request(self) -> ASGIRequest:
        """Django's own request over the scope's method, path and headers.

        A WebSocket scope carries no ``method``: its handshake is a ``GET``. The query
        string stays out, since the constructor decodes it and nothing read here needs it.
        """
        scope = self._scope
        return ASGIRequest(
            {
                "method": scope.get("method", "GET"),
                "path": scope["path"],
                "headers": scope.get("headers", ()),
            },
            BytesIO(),
        )

    def __getattr__(self, name: str) -> object:
        """Read a Django request attribute off the scope; delegate the rest to the wrapped value."""
        if name in _DJANGO_REQUEST_ATTRS:
            return read_attr(self._django_request, name)
        if name == "consumer":
            # The WebSocket shape wraps the consumer itself.
            return read_attr(self._request, name, self._request)
        return read_attr(self._request, name)


def _channels_scope(request: object) -> Mapping[object, object] | None:
    """Resolve Strawberry's HTTP or WebSocket Channels scope shape."""
    consumer: object = getattr(request, "consumer", None)
    scope: object = getattr(consumer, "scope", None)
    if is_mapping(scope):
        return scope
    scope = getattr(request, "scope", None)
    if is_mapping(scope):
        return scope
    return None


def _is_request(value: object) -> bool:
    """Whether ``value`` is a Django ``HttpRequest`` or a ``ChannelsRequestAdapter``.

    Decided by the value's real class, the same check
    ``auth/sessions.py::classify_transport`` classifies the resolved request by,
    so a request this resolver accepts is one the auth boundary recognises. A
    stand-in that only forwards ``__class__`` (a Django lazy proxy included) is
    not a request.
    """
    return is_real_instance(value, HttpRequest) or is_real_instance(value, ChannelsRequestAdapter)


def _request_from_context(context: object) -> object:
    """Resolve every supported Django or Channels request context shape.

    A context that is itself a request wins, then a real request in its ``request``
    slot: a Django ``ASGIRequest`` carries its ASGI scope too, so it is never wrapped.
    Otherwise the context, then its ``request``, is wrapped in a
    ``ChannelsRequestAdapter`` when it carries an ASGI scope (``_channels_scope``). A
    mapping context resolves nothing else; an object context falls back to its
    ``request``.
    """
    if _is_request(context):
        return context
    request = context.get("request") if is_mapping(context) else getattr(context, "request", None)
    if _is_request(request):
        return request
    for carrier in (context, request):
        if isinstance(carrier, ChannelsRequestAdapter):
            return carrier
        scope = _channels_scope(carrier)
        if scope is not None:
            return ChannelsRequestAdapter(carrier, scope)
    return None if is_mapping(context) else request


def request_from_info(info: object, *, family_label: str) -> object:
    """Resolve the Django request from ``info.context``.

    Canonical Strawberry-Django shape: ``info.context.request``. The
    wrapper-less alternative (``info.context`` *is* a bare ``HttpRequest`` -- the
    Django test-client default) is also accepted so consumers work without
    bespoke wiring. A normal mapping context whose ``"request"`` value is a
    Django ``HttpRequest`` is equivalent to the attribute form; this is the
    standard direct-``Schema.execute`` context shape; a Django ``ASGIRequest`` in
    any of these shapes stays the request although it carries an ASGI scope.
    Strawberry's Channels context is also accepted, mapping- or attribute-style,
    or its ``"request"`` value passed as the context itself: a value that is not a
    Django ``HttpRequest`` and carries the ASGI scope through ``consumer.scope``
    for HTTP or directly through ``scope`` for WebSockets is wrapped in a
    ``ChannelsRequestAdapter`` (spec-041 Decision 11). Any other shape raises
    ``ConfigurationError`` naming ``family_label``
    (``FilterSet`` / ``OrderSet`` / ``DjangoMutation``) so the consumer sees which
    surface failed. The message is **family-neutral** (no ``.apply`` suffix): the
    helper is shared by the filter / order ``apply`` seam AND the mutation
    ``check_permission`` seam, which has no ``.apply`` method, so hard-coding
    ``.apply`` would mis-describe the mutation caller.
    """
    context: object = getattr(info, "context", None)
    if context is None:
        raise ConfigurationError(
            f"{family_label} requires `info.context`; received `info` without a context.",
        )
    request = _request_from_context(context)
    if request is not None:
        return request
    raise ConfigurationError(
        f"{family_label} could not resolve a Django HttpRequest from `info.context` "
        f"(got {introspection.kind(context)}). Expected `info.context.request`, a bare "
        "HttpRequest, a mapping whose `request` is an HttpRequest, or a Strawberry "
        "Channels mapping context whose `request` carries an ASGI scope "
        '(`context["request"].consumer.scope` for the HTTP consumer, '
        '`context["request"].scope` for the WebSocket consumer).',
    )


def _safe_get_model(label: str) -> type[models.Model] | None:
    """Return the ``"app_label.ModelName"`` model, or ``None`` when it is not installed.

    ``apps.get_model`` answers an uninstalled app or model with ``LookupError`` and a
    label that is not two dotted parts with ``ValueError``.
    """
    try:
        return apps.get_model(label)
    except (LookupError, ValueError):
        return None


def resolve_auth_aliases() -> frozenset[str]:
    """Return the database aliases the auth machinery reads from (for the authorization phase).

    The write pipeline's dedicated authorization phase permits READ-ONLY SQL on
    exactly these aliases while it resolves the request user + permission set, so
    a divergent read/write router that keeps auth OFF the write alias is not
    rejected as a cross-alias read. Derived from the router's own read answer for
    the auth models actually queried during permission evaluation - the user
    model, ``auth.Permission`` / ``auth.Group``, ``contenttypes.ContentType``,
    and ``sessions.Session`` (resolving the lazy request user loads a
    database-backed session from there) - so it tracks whatever alias each deployment
    routes auth to (``default`` in the common single-database case). A model the
    deployment does not install is skipped; an empty result grants nothing. No
    pre-guard permission-cache warming is needed: the authorization phase
    does its real work on the auth alias directly, which fills the same
    per-user cache as a side effect, so later ``has_perm`` reads stay cache-only.
    """
    # ``AUTH_USER_MODEL`` is ``"app_label.ModelName"``; resolving it through the
    # same ``_safe_get_model`` as the other auth models keeps ONE code path (an
    # uninstalled / misconfigured model is skipped, never an error).
    candidates = [
        _safe_get_model(require(django_setting("AUTH_USER_MODEL"), is_str)),
        _safe_get_model("auth.Permission"),
        _safe_get_model("auth.Group"),
        _safe_get_model("contenttypes.ContentType"),
        _safe_get_model("sessions.Session"),
    ]
    return frozenset(router.db_for_read(model) for model in candidates if model is not None)


def extract_branch_value(input_value: object, field_name: str) -> object:
    """Return the value at ``field_name`` on a dataclass-or-dict input.

    Collapses a missing field, ``None`` and ``strawberry.UNSET`` to "branch not
    supplied" so the active-branch caller treats absent branches uniformly. A real
    ``dict`` is read through the base ``dict.get`` slot, anything else by
    ``getattr``. Used by the filter side's logical-branch walk
    (``filters/sets.py::FilterSet._iter_logic_branches``) to read ``and_`` / ``or_``
    / ``not_`` arms off the raw input.
    """
    value = (
        dict_get(input_value, field_name)
        if is_real_instance(input_value, dict)
        else getattr(input_value, field_name, None)
    )
    return None if is_inactive_value(value) else value


def invoke_permission_method(
    bare_instance: object,
    field_path: str,
    request: object,
    *,
    fired: set[str] | None = None,
) -> None:
    """Call ``check_<field_path>_permission(request)`` if defined on ``bare_instance``.

    A gate allows by returning ``None`` or ``True`` and denies by raising or by
    returning anything else. A returned denial raises the same plain
    ``GraphQLError`` a gate raises itself, so a DRF-style ``return
    user.is_staff`` (or ``0``, ``""``, ``1``) can never read as an allow:
    only the two explicit allow values pass, and the read fails closed.

    When ``fired`` is supplied, the method name is recorded after an allowing
    fire and subsequent calls with the same name skip the attribute lookup
    entirely; a denial is never recorded. The dedup is scoped to the supplied
    set -- the caller passes the per-class set keyed out of its shared
    ``_fired`` map.

    The gate result runs through ``reject_async_in_sync_context``: an
    ``async def check_<field>_permission`` returns a truthy, un-awaited coroutine
    whose ``raise`` never executes, so an intended DENIAL would silently become a
    no-op -- an authorization BYPASS. It is rejected loudly with
    ``SyncMisuseError`` instead.

    The gate SLOT itself is validated the same fail-loud way. A DECLARED gate
    that is not callable (``check_name_permission = 42``) is silently skipped
    by a bare ``callable()`` probe -- an intended gate that never runs and
    never errors, the same authorization no-op the async guard closes -- so a
    non-callable non-``None`` slot is a ``ConfigurationError``. The slot read is
    the consumer class's own attribute lookup, so a descriptor that raises
    propagates, except ``AttributeError``, which reads as an absent gate (the
    ``getattr`` default). A ``None`` slot stays indistinguishable from an absent
    one and remains a silent no-op.
    """
    method_name = f"check_{flatten_lookup_path(field_path)}_permission"
    if fired is not None and method_name in fired:
        return
    method: object = getattr(bare_instance, method_name, None)
    if method is not None and not callable(method):
        raise ConfigurationError(
            f"The {introspection.name(type(bare_instance))} permission gate "
            f"{method_name!r} must be callable; got {method!r}. "
            "Define check_<field>_permission as a method (def, not async def) "
            "or remove the attribute.",
        )
    if method is not None:
        owner = introspection.name(type(bare_instance))
        result = reject_async_in_sync_context(
            method(request),
            owner=owner,
            method=method_name,
            context="permission-check",
            recourse=_GATE_ASYNC_RECOURSE,
        )
        if result is not None and result is not True:
            raise GraphQLError(f"Not authorized to use {field_path} on {owner}.")
        if fired is not None:
            fired.add(method_name)


@dataclass(frozen=True)
class DeclaredHop:
    """One declared branch a flat source path walks through.

    ``owner`` declares ``related_obj`` (a ``RelatedFilter`` / ``RelatedOrder``)
    under the public attribute ``declared_attr``; ``target`` is the child set
    class the declaration resolves, ``None`` when it resolves none. ``spelled`` is
    the rest of the path on ``owner`` as written where it names the relation by its
    column (``branch_id``) or as ``pk``, ``None`` where it names the relation itself.
    """

    owner: type[object]
    declared_attr: str
    related_obj: object
    target: type[object] | None
    spelled: str | None = None


@dataclass(frozen=True)
class UndeclaredHop:
    """One relation a flat source path walks through that no branch declares.

    The relation segment ``declared_attr`` of the model the walk has reached
    (``owner`` is the set whose model that is, ``None`` past another undeclared
    hop), reaching ``model``, whose rows answer for ``target_type``
    (``utils/querysets.py::relation_target_type``; ``None`` when no type is
    registered for it).

    A hop over a ``FilteredRelation`` alias the walked queryset holds (``alias``, a
    path's first segment, the one place Django reads one) crosses the model relations
    the alias joins: ``declared_attr`` is that ``relation_name``, an alias it starts at
    read as its own relation, so it may span several segments, and ``via`` holds one
    hop per relation it crosses before its last, each ``declared_attr`` the path to
    that relation's rows as a query holding the alias spells it.
    """

    owner: type[object] | None
    declared_attr: str
    model: type[models.Model]
    target_type: type[DjangoType] | None
    alias: str | None = None
    via: tuple[UndeclaredHop, ...] = ()

    @property
    def scope(self) -> type[DjangoType] | None:
        """The type whose ``get_queryset`` scopes this hop's rows, ``None`` when none does.

        ``target_type`` when it declares a ``get_queryset`` of its own (the
        identity default changes no row), as
        ``utils/querysets.py::relation_path_visibility_types`` reads each hop.
        """
        target = self.target_type
        return target if target is not None and target.has_custom_get_queryset() else None


#: One relation a flat source path walks through: a declared branch, or a relation none declares.
RelationHop: TypeAlias = DeclaredHop | UndeclaredHop


def declared_relation_text(name: str, declaration: object) -> str:
    """Use the declaration name only when the ORM accessor is omitted.

    An explicit empty path must reach validation unchanged. Render lazy
    accessors once, just as their plain string spellings would be read.
    """
    field_name: object = getattr(declaration, "field_name", None)
    return introspection.text(name if field_name is None else field_name)


def declared_relation_segments(name: str, declaration: object) -> tuple[str, ...]:
    """Split the declared accessor for declaration checks."""
    return tuple(declared_relation_text(name, declaration).split(LOOKUP_SEP))


#: No ``FilteredRelation`` alias (``walk_declared_relation_path``'s default ``aliases``).
_NO_ALIASES: Mapping[str, str] = MappingProxyType({})


@overload
def walk_declared_relation_path(
    owning_cls: type[ActiveInputPermissionMixin],
    source_path: str,
    *,
    undeclared: Literal[False] = False,
    aliases: Mapping[str, str] = ...,
) -> tuple[tuple[DeclaredHop, ...], tuple[str, ...]]: ...


@overload
def walk_declared_relation_path(
    owning_cls: type[ActiveInputPermissionMixin],
    source_path: str,
    *,
    undeclared: bool,
    aliases: Mapping[str, str] = ...,
) -> tuple[tuple[RelationHop, ...], tuple[str, ...]]: ...


def walk_declared_relation_path(
    owning_cls: type[ActiveInputPermissionMixin],
    source_path: str,
    *,
    undeclared: bool = False,
    aliases: Mapping[str, str] = _NO_ALIASES,
) -> tuple[tuple[RelationHop, ...], tuple[str, ...]]:
    """Read a flat ``source_path`` as the declared branch chain it spells, plus the rest.

    The one reading of a flat relation path (``category__name``,
    ``entries__property__category__name``) as its nested twin
    (``category: {name: ...}``): the flat-path permission gates fire along these
    hops (``relation_path_gates``) and a flat filter leaf applies each
    hop's target visibility along them
    (``filters/sets.py::FilterSet._flat_leaf_walk``), so both see the same chain.

    Each hop is resolved against the current set's declared related collection
    (``related_filters`` / ``related_orders``, the ``related_attr`` of
    ``owning_cls._permission``; the walk moves only to sets of its family) by matching a declaration's
    ``field_name`` -- the ORM accessor, NOT the public attribute name, read as the
    text it renders so a lazy ``field_name`` matches as its plain spelling does, both read
    by each field's own name (``utils/relations.py::field_named_path``) so ``shelf_id``
    walks the branch on ``shelf`` -- so a
    renamed branch (``visible_shelves = RelatedFilter(ShelfFilter,
    field_name="shelves")``) still resolves; a set declares each relation once
    (``sets_mixins.py::collect_related_declarations``), so no two declarations
    claim one relation. A declaration whose target set is over a
    multi-table-inheritance descendant of the model its
    ``field_name`` reaches also matches that path continued down the parent links
    (``descendant_relation_path_of``: ``venue__lendingdesk__selfservedesk`` for
    ``venue`` into a set over ``SelfServeDesk``), the longer spelling winning where
    the path spells it. A declaration whose ``field_name`` spans several ORM
    segments (``target_version__milestone``) is one hop and wins over a shorter
    overlapping declaration (``target_version``); a set where a path through
    the shorter branch continues into the longer one is refused when it
    expands (``sets_mixins.py::reject_captured_branches``), so every path a
    branch spells reads that branch, as its nested twin does. A relation-key path
    (``shelf``, ``shelf__branch``: nothing after a declared relation) consumes
    that last relation as a hop too and leaves an empty remainder. The walk
    stops at the first segment no declaration claims, and after a hop whose
    target does not resolve to a class; the unconsumed segments are returned as
    the remainder, a path relative to the deepest hop's target.

    ``undeclared=True`` is the visibility reading: past the last declared hop the
    walk goes on through every relation segment of the model reached, one
    undeclared hop each (``UndeclaredHop``), until a segment that is not a relation.
    A relation reaching the table of the set the undeclared hops start from
    answers for the type that set is bound to
    (``utils/querysets.py::relation_target_type``): same table is the same
    ``_meta.concrete_model``, so a proxy and its concrete model share one, while
    a multi-table-inheritance parent and child do not. A path whose first segment
    is a ``FilteredRelation`` alias of the queryset walked (``aliases``: each alias to
    its ``relation_name``, as ``Query._filtered_relations`` holds them) walks that
    alias first, as one undeclared hop over the relations it joins
    (``UndeclaredHop.alias``), then on from its target. The gates read the declared
    walk alone: an undeclared hop has no branch gate.
    """
    related_attr = owning_cls._permission.traversal.related_attr
    target_attr = owning_cls._permission.target_attr
    segments = tuple(source_path.split(LOOKUP_SEP))
    hops: list[RelationHop] = []
    current_cls: type[object] = owning_cls
    index = 0
    while index < len(segments):
        matches: list[tuple[int, str, object]] = []
        related = require(introspection.mro_attr(current_cls, related_attr, {}), is_mapping)
        set_model = _set_model(current_cls)
        left = segments[index:]
        named = _named_segments(set_model, LOOKUP_SEP.join(left))
        for key, related_obj in related.items():
            declared_attr = require_instance(key, str)
            field_name = declared_relation_text(declared_attr, related_obj)
            field_segments = _named_segments(set_model, field_name)
            if named[: len(field_segments)] != field_segments:
                continue
            # The descendant spelling continues ``field_name``, so only a path it starts
            # can spell it; the longer spelling it matches is the one the path walks.
            relation = descendant_relation_path_of(
                current_cls,
                field_name,
                related_obj,
                target_attr,
            )
            extended = _named_segments(set_model, relation)
            if named[: len(extended)] == extended:
                field_segments = extended
            matches.append((len(field_segments), declared_attr, related_obj))
        if not matches:
            break
        consumed, declared_attr, related_obj = max(matches, key=lambda match: match[0])
        target: object = getattr(related_obj, target_attr, None)
        resolved = target if is_class(target) else None
        spelled = None if left[:consumed] == named[:consumed] else LOOKUP_SEP.join(left)
        hops.append(DeclaredHop(current_cls, declared_attr, related_obj, resolved, spelled))
        index += consumed
        if resolved is None:
            return tuple(hops), segments[index:]
        current_cls = resolved
    # Past the declared hops, the hops are ``utils/relations.py::leading_relation_hops``'s
    # over the rest of the path, so each reaches the model Django's join reaches. A ``pk``
    # segment names the primary key, a relation on a model keyed by one (a one-to-one
    # primary key, a multi-table-inheritance child), recorded under that field's name. A
    # set with no ``Meta.model`` has no relation to walk.
    model = _set_model(current_cls) if undeclared else None
    if model is not None:
        root = set_bound_type(current_cls)
        owner: type[object] | None = current_cls
        if index == 0 and segments and segments[0] in aliases:
            # The alias is one hop over the relations it joins. Django joins an alias only
            # over a path of relations (``Query.add_filtered_relation`` resolves its
            # ``relation_name``), so every one classifies; one that does not is refused
            # rather than walked unscoped.
            alias = segments[0]
            relations, spelled = _alias_spelling(alias, aliases)
            relation = LOOKUP_SEP.join(relations)
            crossed = leading_relation_hops(model, relation)
            if len(crossed) != len(relations):
                raise ConfigurationError(
                    f"FilteredRelation alias {alias!r} joins {relation!r}, which is not a path of "
                    f"relations of {model.__qualname__} a filter can scope.",
                )
            via = tuple(
                UndeclaredHop(
                    None,
                    path,
                    hop.target_model,
                    relation_target_type(hop.target_model, root=root),
                )
                for path, hop in zip(spelled[:-1], crossed[:-1], strict=True)
            )
            target = crossed[-1].target_model
            hops.append(
                UndeclaredHop(
                    current_cls,
                    relation,
                    target,
                    relation_target_type(target, root=root),
                    alias=alias,
                    via=via,
                ),
            )
            owner, model, index = None, target, 1
        for hop in leading_relation_hops(model, LOOKUP_SEP.join(segments[index:])):
            name = model._meta.pk.name if hop.segment == "pk" else hop.segment
            target_type = relation_target_type(hop.target_model, root=root)
            hops.append(UndeclaredHop(owner, name, hop.target_model, target_type))
            owner, model = None, hop.target_model
            index += 1
    return tuple(hops), segments[index:]


def _named_segments(model: type[models.Model] | None, path: str) -> tuple[str, ...]:
    """Split ``path`` with each segment spelled by its field's name, as written with no model."""
    named = field_named_path(model, path) if is_model_class(model) else path
    return tuple(named.split(LOOKUP_SEP))


def descendant_relation_path_of(
    owner: type[object],
    field_name: str,
    related_obj: object,
    target_attr: str,
) -> str:
    """Return the ORM path a declaration's relation reaches its target set's rows by, from ``owner``.

    ``field_name``, continued down the parent links to the target set's model where that
    model is a multi-table-inheritance descendant of the one ``field_name`` reaches
    (``utils/relations.py::descendant_relation_path``: ``venue`` into a set over
    ``SelfServeDesk`` reads ``venue__lendingdesk__selfservedesk``). A flat path may spell
    the branch either way (``walk_declared_relation_path``), and a ``RelatedFilter``'s
    flat copy of a target filter carries the continued path
    (``filters/sets.py::_expand_related_filter``), the one Django resolves from
    ``owner``'s model. ``field_name`` alone for a set or target with no model.
    """
    target_cls: object = getattr(related_obj, target_attr, None)
    model = _set_model(owner)
    target = _set_model(target_cls) if is_class(target_cls) else None
    if not is_model_class(model) or not is_model_class(target):
        return field_name
    return descendant_relation_path(model, field_name, target)


def _set_model(holder: object) -> type[models.Model] | None:
    """Return the model a set class, set instance or hop face is over, else ``None``.

    The one read of a set's model for both families: a filter set's ``Meta.model``, off the
    ``_meta`` django-filter's metaclass keeps, and an ``OrderSet``'s off its ``Meta``, or
    where it declares none the model of the type it is bound to.
    """
    options: object = getattr(holder, "_meta", None)
    if options is None:
        options = getattr(holder, "Meta", None)
        if getattr(options, "model", None) is None:
            options = set_bound_definition(holder)
    model: object = getattr(options, "model", None)
    return model if isinstance(model, type) else None


def set_bound_definition(set_cls: object) -> DjangoTypeDefinition | None:
    """Return the definition of the ``DjangoType`` a set class is bound to, ``None`` when unbound.

    The one read of the owner slot ``types/finalizer.py::_bind_set_owner_common``
    writes and ``registry.clear()`` drops: the class's OWN ``_owner_definition``,
    never one inherited from a base set. A subclass of a bound set is a separate
    set (the multi-owner refusal's remedy), so until a ``DjangoType`` wires it, it
    is unbound like any other unwired set and answers for no owner of its base.
    ``None`` too for anything that is not a class (a ``RelatedFilter(None)``
    placeholder's target).
    """
    # The binder is the one writer of a class's own slot and stores a ``DjangoTypeDefinition``;
    # the set bases' own ``None`` is the unbound default. Anything else in the slot is a
    # defect, refused rather than read as an owner.
    if not is_class(set_cls):
        return None
    return optional_instance(
        class_namespace(set_cls).get("_owner_definition"),
        DjangoTypeDefinition,
    )


def set_bound_type(set_cls: object) -> type[DjangoType] | None:
    """Return the ``DjangoType`` a set class is bound to (``set_bound_definition``'s ``origin``), if any."""
    definition = set_bound_definition(set_cls)
    return None if definition is None else definition.origin


def _alias_spelling(alias: str, aliases: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Return the model relations ``alias`` joins and the path to each as a query holding it spells it.

    Django reads an alias only as a path's first name, so an alias's ``relation_name``
    may start at an alias defined before it, read as that alias's own relations; the
    last spelling is ``alias`` itself.
    """
    first, *more = aliases[alias].split(LOOKUP_SEP)
    if first in aliases and first != alias:
        relations, spelled = _alias_spelling(first, aliases)
    else:
        relations, spelled = [first], [first]
    for segment in more:
        relations.append(segment)
        spelled.append(f"{spelled[-1]}{LOOKUP_SEP}{segment}")
    spelled[-1] = alias
    return relations, spelled


def alias_relation_path(alias: str, aliases: Mapping[str, str]) -> str:
    """Return the path of model relations the ``FilteredRelation`` alias ``alias`` joins.

    ``aliases`` maps each alias of a queryset to its ``relation_name``
    (``filters/base.py::_query_aliases``); an alias whose ``relation_name`` starts at an
    alias defined before it reads that alias's own relations (``_alias_spelling``), as
    Django's ``Query.names_to_path`` does: ``vbranch`` over ``vshelf__branch``, where
    ``vshelf`` joins ``shelf``, is ``shelf__branch``.
    """
    return LOOKUP_SEP.join(_alias_spelling(alias, aliases)[0])


def relation_path_gates(
    owning_cls: type[ActiveInputPermissionMixin],
    source_path: str,
    _keyed: tuple[type[object], ...] = (),
) -> tuple[tuple[type[object], str], ...]:
    """Return the ``(set class, gate path)`` pairs the nested twin of a flat ``source_path`` fires.

    A flat leaf (``categoryName`` -> source path ``category__name``, a deep
    ``entriesPropertyCategoryName``, a declared filter whose ``field_name`` is
    ``books__title``) constrains the SAME column as its nested twin
    (``category: {name: ...}``), whose gates are those of each set it passes
    through. Along the hops ``walk_declared_relation_path`` reads: each walked
    branch gate on its owner, keyed on the PUBLIC attr so it matches the
    ``check_<branch>_permission`` the nested form fires; then the last
    resolved target set's gate for the path the walk leaves there, the gate path
    the twin's leaf on that set carries (``name``; ``property__name`` for a
    remainder crossing an undeclared relation). A relation-key path leaves
    nothing, and its twin filters the target's own key (``shelves: {some: {id: ...}}``),
    so the target gates are those of every name the target model holds its key under
    (``utils/relations.py::row_key_names``: ``id`` and each parent link for a
    multi-table-inheritance child). A set past the first is asked the path left on it
    as written and by each field's own name (``_named_gates``): ``shelf__pk`` fires
    ``pk`` and ``id`` on the shelf set, ``shelf__branch_id`` its ``branch_id`` gate and
    its ``branch`` branch's. A key that is itself a relation (a one-to-one key) goes on
    through the target set's branch on it, once per set (``_keyed``), as
    ``profile: {patron: {id: ...}}`` does for ``profile``. A path whose
    first relation segment no declaration claims names no gate here and no
    target set is guessed: the owner's own gate stays the authorization point.
    """
    hops, remainder = walk_declared_relation_path(owning_cls, source_path)
    gates: list[tuple[type[object], str]] = []
    for position, hop in enumerate(hops):
        if position and hop.spelled is not None:
            gates.append((hop.owner, hop.spelled))
        gates.append((hop.owner, hop.declared_attr))
    target = hops[-1].target if hops else None
    if target is not None:
        model = _set_model(target)
        names = row_key_names(model) if is_model_class(model) else ()
        if remainder:
            path = LOOKUP_SEP.join(remainder)
            gates.append((target, path))
            names = tuple(name for _, name in _named_gates(target, path))
        gates.extend((target, name) for name in names)
        if target not in _keyed and _is_gated_set(target):
            for name in names:
                gates.extend(relation_path_gates(target, name, (*_keyed, target)))
    return tuple(gates)


def _is_gated_set(set_cls: type[object]) -> TypeGuard[type[ActiveInputPermissionMixin]]:
    """Return whether ``set_cls`` holds its family's permission facade, as every real set does."""
    return introspection.mro_attr(set_cls, "_permission", None) is not None


def _named_gates(set_cls: type[object], path: str) -> tuple[tuple[type[object], str], ...]:
    """Return the gates of ``set_cls`` for the field names ``path`` spells as ``pk`` or an ``attname``."""
    model = _set_model(set_cls)
    names = field_name_paths(model, path) if is_model_class(model) else ()
    return tuple((set_cls, name) for name in names if name != path)


def flat_path_gates(
    owning_cls: type[ActiveInputPermissionMixin],
    gate_path: str,
) -> tuple[tuple[type[object], str], ...]:
    """Return the gates a leaf gated on the ORM path ``gate_path`` fires beyond that path's own.

    The gates of the same column under its fields' own names (``_named_gates``: ``shelf``
    for ``shelf_id``, ``id`` for ``pk``), then its nested twin's (``relation_path_gates``).
    """
    return (*_named_gates(owning_cls, gate_path), *relation_path_gates(owning_cls, gate_path))

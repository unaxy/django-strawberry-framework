"""Relation-shape helpers shared by converters, resolvers, the optimizer, and input selectors."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from functools import lru_cache
from typing import (
    TYPE_CHECKING,
    Literal,
    NamedTuple,
    Protocol,
    TypeAlias,
    TypeGuard,
    overload,
)

from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.db.models import Field
from django.db.models.constants import LOOKUP_SEP
from django.db.models.fields.reverse_related import ForeignObjectRel

from django_strawberry_framework.exceptions import (
    ConfigurationError,
    LookupValidationError,
    PathResolutionError,
)
from django_strawberry_framework.utils._narrowing import (
    instance_state,
    is_class,
    is_concrete_field,
    is_str,
    read_attr,
    require,
    require_instance,
)

from . import introspection

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from django.db.models.expressions import Expression
    from django.db.models.query_utils import PathInfo
    from typing_extensions import TypeIs

    from .typing import ConcreteField, ForeignKeyField, ModelField


def is_model_class(value: object) -> TypeIs[type[models.Model]]:
    """Return whether ``value`` is a Django model class, asked of its real type."""
    return is_class(value) and issubclass(value, models.Model)


RelationKind: TypeAlias = Literal[
    "many",
    "reverse_many_to_one",
    "reverse_one_to_one",
    "forward_single",
    "generic",
    "reverse_generic",
]


def relation_bool(field: object, name: str, *, default: bool = False) -> bool:
    """Read one relation flag off a Django field (or ``FieldMeta``); absent or ``None`` is ``default``."""
    value: bool | None = getattr(field, name, default)
    return default if value is None else value


def relation_name(field: object, name: str) -> str | None:
    """Read an optional GenericRelation field-name slot (``None`` when absent)."""
    value: str | None = getattr(field, name, None)
    return value


class _TraversableRelationLike(Protocol):
    """A relation whose ``path_infos`` a path walk can follow."""

    @property
    def path_infos(self) -> Sequence[PathInfo]: ...


def relation_kind(field: object) -> RelationKind:
    """Classify a Django relation field by GraphQL/runtime cardinality.

    Six shapes are distinguished:

    - ``"many"`` - a many-to-many relation from either side (``many_to_many=True``:
      a forward ``ManyToManyField`` or the reverse ``ManyToManyRel``), and no other shape.
    - ``"generic"`` - a ``contenttypes`` ``GenericRelation`` (the reverse
      side of a ``GenericForeignKey``), detected duck-typed by the presence
      of non-``None`` ``content_type_field_name`` and ``object_id_field_name``
      attributes. It is many-valued (``one_to_many=True``,
      ``auto_created=False``) and would otherwise land in ``"reverse_many_to_one"``
      below; the explicit kind lets the optimizer partition by the child
      ``object_id`` column (Django's generic manager adds the content-type predicate)
      instead of guessing a reverse join.
    - ``"reverse_many_to_one"`` - the reverse side of a ``ForeignKey``
      (Django's ``ManyToOneRel`` descriptor: ``one_to_many=True``; Django's
      one other ``one_to_many`` shape is the ``GenericRelation`` classified
      above). Cardinality-wise this collapses into
      the many-side for plan building today, but the descriptor itself
      is conceptually distinct from a forward M2M and is named so
      kind readers (``optimizer/field_meta.py::FieldMeta``) can
      disambiguate.
    - ``"reverse_one_to_one"`` - the reverse side of a
      ``OneToOneField`` (Django's ``OneToOneRel`` descriptor:
      ``one_to_one=True`` + ``auto_created=True`` + ``concrete=False``).
      ``concrete`` distinguishes it from Django's auto-created MTI parent
      link, which is a forward ``OneToOneField`` with the same other flags.
    - ``"reverse_generic"`` - the reverse ``GenericRel`` of a ``GenericRelation``,
      which a ``related_query_name`` makes visible on the generic-key model. It
      reports none of the cardinality flags above (Django's
      ``ForeignObjectRel.many_to_one`` mirrors the ``GenericRelation``'s own
      ``one_to_many``), and is ``auto_created`` without being ``concrete``: every
      other relation either reports a cardinality flag read above or is
      ``concrete`` (a forward ``ForeignKey`` / ``OneToOneField``, the MTI parent
      link) or not ``auto_created`` (a ``ForeignObject``, a ``GenericForeignKey``).
      It is single-valued, with its ``object_id`` carrier on the source row, so
      filters, orders and paths read it like a forward relation; Django can
      neither ``select_related`` it nor read it as a related object (its instance
      accessor is the ``GenericRelation``'s manager on the other model).
    - ``"forward_single"`` - every other forward single-row relation
      (``ForeignKey``, forward ``OneToOneField``, ``ForeignObject``,
      ``GenericForeignKey``, and the concrete auto-created MTI parent link).

    Examples:
        ``ManyToManyField``-like -> ``"many"``;
        ``GenericRelation``-like -> ``"generic"``;
        ``ManyToOneRel``-like -> ``"reverse_many_to_one"``;
        ``OneToOneRel``-like -> ``"reverse_one_to_one"``;
        ``GenericRel``-like -> ``"reverse_generic"``;
        ``ForeignKey``-like -> ``"forward_single"``;
        MTI ``<parent>_ptr``-like -> ``"forward_single"``.

    """
    many_to_many = relation_bool(field, "many_to_many")
    one_to_many = relation_bool(field, "one_to_many")
    one_to_one = relation_bool(field, "one_to_one")
    auto_created = relation_bool(field, "auto_created")
    concrete = relation_bool(field, "concrete")
    content_type_field_name = relation_name(field, "content_type_field_name")
    object_id_field_name = relation_name(field, "object_id_field_name")

    if many_to_many:
        return "many"
    # A ``GenericRelation`` (and a ``FieldMeta`` snapshot of one) is detected
    # duck-typed BEFORE the ``one_to_many`` arm below. The
    # ``getattr(..., None) is not None`` form (not ``hasattr``) is load-bearing:
    # ``FieldMeta`` is a slotted dataclass that ALWAYS carries the two slots, so
    # ``hasattr`` would misclassify every ``FieldMeta`` as ``"generic"`` - only a
    # genuine ``GenericRelation`` populates the slots with real field names.
    if content_type_field_name is not None and object_id_field_name is not None:
        return "generic"
    if one_to_many:
        return "reverse_many_to_one"
    if one_to_one and auto_created and not concrete:
        return "reverse_one_to_one"
    if auto_created and not concrete:
        return "reverse_generic"
    return "forward_single"


def is_many_side_relation_kind(kind: RelationKind | None) -> bool:
    """Return ``True`` for relation kinds that reach many related rows (a list or a connection)."""
    return kind in ("many", "reverse_many_to_one", "generic")


def is_source_carried_relation_kind(kind: RelationKind | None) -> bool:
    """Return ``True`` for the single-valued kinds whose link carriers sit on the source row.

    A forward single relation, and the reverse ``GenericRel`` of a ``GenericRelation``, whose
    ``object_id`` carrier is a column of the generic-key row it is read from (``RelationLink``).
    """
    return kind in ("forward_single", "reverse_generic")


@dataclass(frozen=True)
class RelationPathHop:
    """One resolved relation segment of a classified model-field path.

    ``many_side`` is read from Django's ``PathInfo.m2m``, which is ``True`` for an ordinary
    non-unique reverse FK too: it, not ``kind``, decides whether the hop multiplies rows.
    ``target_model`` is the model the walk continues from. A segment Django expands to several
    ``PathInfo`` records (an M2M's through table) is one hop.
    """

    segment: str
    kind: RelationKind
    target_model: type[models.Model]
    many_side: bool


@dataclass(frozen=True)
class ClassifiedPath:
    """The strict, immutable classification of one model-field path.

    ``hops`` are the relation segments in order, empty for a local column. ``terminal`` is the
    field the last segment names; for a path ending on a relation (``genres`` under an ``isnull``
    filter) that is the relation, which is the last hop too. It is ``None`` only for a ``pk``
    segment on an abstract model with no primary key. ``first_many_index`` is the index into
    ``hops`` of the first ``many_side`` hop, ``None`` when no hop multiplies rows.
    """

    model: type[models.Model]
    path: str
    hops: tuple[RelationPathHop, ...]
    terminal: ModelField
    first_many_index: int | None


def _resolve_segment_field(model: type[models.Model], segment: str) -> ModelField:
    """Return the field a path segment names, resolving ``pk`` to the pk field.

    ``pk`` is Django's alias for the model's primary key in any segment. Any other name
    ``get_field`` rejects raises ``FieldDoesNotExist``, the model name of a reverse relation hidden
    by ``related_name="+"`` included.
    """
    if segment == "pk":
        return model._meta.pk
    return model._meta.get_field(segment)


def choice_key_field(model: type[models.Model], key: str | None) -> ConcreteField | None:
    """Return the field of ``model`` a model-choice ``to_field_name`` resolves its choice by.

    Unset, ``""`` and ``"pk"`` key by the primary key (``ModelChoiceField.to_python``
    looks up ``to_field_name or "pk"``); any other name resolves by name or attname.
    ``None`` when ``model`` has no column of that name.
    """
    return written_model_field(model, key or "pk")


def _is_traversable_relation(field: object) -> TypeGuard[_TraversableRelationLike]:
    """Return whether a resolved field is a relation the walk can follow.

    A forward ``GenericForeignKey`` reports ``is_relation=True`` but has no ``path_infos``, so read
    ``path_infos`` only after this returns ``True``.
    """
    if not relation_bool(field, "is_relation"):
        return False
    return hasattr(field, "path_infos")


def classify_path(model: type[models.Model], field_path: str) -> ClassifiedPath:
    """Strictly classify an ORM ``field_path`` into an immutable relation plan.

    ``_resolve_segment_field`` reads each segment. A column may only come last; a relation that
    comes last is both ``terminal`` and the last hop. Raises ``PathResolutionError``, naming the
    model the walk stopped on, the path and the segment, for an unknown name, a column that is not
    last, a forward ``GenericForeignKey``, and a path whose type is not exactly ``str``.

    ``_classify_path_cached`` is the cached form. What a filter reads on a path this refuses is
    ``filters/base.py::_filterset_resolved_field``'s to say.

    The other two path walkers also go segment by segment but answer differently, so they stay
    separate (spec-055 Decision 8). ``optimizer/plans.py::_select_path_missing_connectors`` returns
    the connectors a ``select_related`` path still needs under a ``.only()`` projection, or
    ``None`` for a path Django does not descend;
    ``utils/querysets.py::_prefetch_relation_target_or_none`` reads each segment as an accessor
    name, then as a query name, and returns the terminal model or ``None``. A caller needing
    another walker's answer, or this classifier gaining an accessor-name fallback or a non-raising
    mode, reopens the question.
    """
    if type(field_path) is not str:
        raise PathResolutionError(model, field_path, field_path) from None
    segments = field_path.split(LOOKUP_SEP)
    current = model
    hops: list[RelationPathHop] = []
    resolved: list[ModelField] = []
    last_index = len(segments) - 1
    for index, segment in enumerate(segments):
        try:
            field = _resolve_segment_field(current, segment)
        except FieldDoesNotExist:
            raise PathResolutionError(current, field_path, segment) from None
        resolved.append(field)
        if relation_bool(field, "is_relation"):
            if not _is_traversable_relation(field):
                raise PathResolutionError(current, field_path, segment)
            path_infos = field.path_infos
            target_model = path_infos[-1].to_opts.model
            many_side = any(relation_bool(path_info, "m2m") for path_info in path_infos)
            kind = relation_kind(field)
            hops.append(
                RelationPathHop(
                    segment=segment,
                    kind=kind,
                    target_model=target_model,
                    many_side=many_side,
                ),
            )
            current = target_model
        elif index != last_index:
            raise PathResolutionError(current, field_path, segment)
    first_many_index = next((i for i, hop in enumerate(hops) if hop.many_side), None)
    return ClassifiedPath(
        model=model,
        path=field_path,
        hops=tuple(hops),
        # Every segment resolved or raised, so the last resolved field is the final segment's.
        terminal=resolved[-1],
        first_many_index=first_many_index,
    )


def lookup_operand(
    field: ConcreteField,
    lookup_expr: str,
) -> tuple[ConcreteField, type[models.lookups.Lookup], tuple[type[object], ...]]:
    """Return the field ``lookup_expr``'s final lookup compares on ``field``, that lookup, and its nodes.

    The walk is ``_walk_lookup_expr``'s, so a ``GeneratedField`` resolves on its ``output_field``
    instance (``lookup_registry``). The field is the output of the transforms the expression
    applies, or the column's own when it applies none; a ``GeneratedField``'s ``output_field``
    instance answers as the column it computes (``generated_column``), so an identity test against
    that column holds. The nodes are ``_LookupWalk.node_types``. Raises ``LookupValidationError``
    as the walk does.
    """
    walk = _walk_lookup_expr(field, lookup_expr)
    output = require(read_attr(walk.lhs, "output_field"), is_concrete_field)
    if output is lookup_registry(field):
        output = generated_column(field) or output
    return output, walk.lookup, walk.node_types


def lookup_transform_parts(terminal: ModelField | Expression, lookup_expr: str) -> tuple[str, ...]:
    """Return the parts of ``lookup_expr`` Django's query applies to ``terminal`` as transforms.

    Every part ahead of the final one, and the final one too when it is a trailing transform with
    an implicit ``exact``: ``genre_key__in`` applies ``genre_key``, and so does a bare
    ``genre_key``. Raises ``LookupValidationError`` as ``_walk_lookup_expr`` does.
    """
    return _walk_lookup_expr(terminal, lookup_expr).transforms


class _LookupWalk(NamedTuple):
    """``_walk_lookup_expr``'s answer: the lookup's left-hand side, the lookup, the transforms applied.

    ``node_types`` are the classes the predicate Django builds for the expression holds
    past its column, in order: each transform's (the class of the node ``get_transform``'s
    answer builds, a factory's product included), then the lookup's.
    """

    lhs: Expression | models.ForeignObjectRel
    lookup: type[models.lookups.Lookup]
    transforms: tuple[str, ...]
    node_types: tuple[type[object], ...]


def lookup_registry(field: ModelField) -> ModelField:
    """Return the field whose registry Django's query resolves ``field``'s lookups on.

    ``field`` itself, except a ``GeneratedField``, whose column's output is its ``output_field``
    instance. The generated field's own ``get_lookup`` and ``get_transform`` answer first from a
    copy of the output class's lookups that Django files on it, which misses later registrations
    (spec-052 Decision 3).
    """
    if isinstance(field, models.GeneratedField) and field.output_field is not None:
        return field.output_field
    return field


def _walk_lookup_expr(terminal: ModelField | Expression, lookup_expr: str) -> _LookupWalk:
    """Return the expression ``lookup_expr``'s final lookup applies to, that lookup, and its transforms.

    ``terminal`` is a ``ClassifiedPath.terminal`` or a queryset expression, which starts the walk
    as itself. ``lookup_expr`` is zero or more transforms and a final lookup joined by
    ``LOOKUP_SEP`` (``"date__year__gte"``, ``"isnull"``).

    A ``Field`` starts the walk at its column (``Field.cached_col``), where Django's
    ``Query.build_lookup`` starts, so a transform that declares no ``output_field`` of its own
    (``Lower``, a ``JSONField`` key) resolves one from it. A reverse ``ForeignObjectRel`` has no
    column and starts as itself. Each part is validated against the output of the transform before
    it, never against the original terminal. A final part that is no lookup is a trailing transform
    with an implicit ``exact``, as Django compiles it, and the lookup answered is then that
    ``exact``.

    Raises ``LookupValidationError``, naming the terminal, the expression and the offending part,
    for an expression that is empty or not exactly a ``str``, an empty part, an unknown transform,
    and a final part that is neither a lookup nor a transform whose output supports ``exact``.
    """
    if type(lookup_expr) is not str:
        raise LookupValidationError(terminal, lookup_expr, lookup_expr) from None
    if not lookup_expr:
        raise LookupValidationError(terminal, lookup_expr, lookup_expr)
    parts = lookup_expr.split(LOOKUP_SEP)
    for part in parts:
        if not part:
            raise LookupValidationError(terminal, lookup_expr, part)
    cursor: Expression | models.ForeignObjectRel = (
        terminal.cached_col if isinstance(terminal, Field) else terminal
    )
    # ``str.split`` always yields at least one part, so the final part always exists.
    *transform_parts, final_part = parts
    node_types: list[type[object]] = []
    for part in transform_parts:
        transform = cursor.get_transform(part)
        if transform is None:
            raise LookupValidationError(terminal, lookup_expr, part)
        cursor = transform(cursor)
        node_types.append(type(cursor))
    lookup = cursor.get_lookup(final_part)
    if lookup is not None:
        return _LookupWalk(cursor, lookup, tuple(transform_parts), (*node_types, lookup))
    transform = cursor.get_transform(final_part)
    if transform is not None:
        transformed = transform(cursor)
        exact = transformed.get_lookup("exact")
        if exact is not None:
            return _LookupWalk(
                transformed,
                exact,
                tuple(parts),
                (*node_types, type(transformed), exact),
            )
    raise LookupValidationError(terminal, lookup_expr, final_part)


@lru_cache(maxsize=2048)
def _classify_path_cached(model: type[models.Model], field_path: str) -> ClassifiedPath:
    """Bounded ``lru_cache`` over ``classify_path`` for the hot to-many probe and filter reads.

    ``path_traverses_to_many`` is called repeatedly with the same
    definition-time ``(model, field_path)`` pairs during filter/order
    generation, and ``filters/base.py::_filterset_resolved_field`` on every request with
    a filter's ``(model, field_name)``, fixed when its FilterSet is defined; caching the
    frozen ``ClassifiedPath`` here avoids re-walking model metadata.
    """
    return classify_path(model, field_path)


def leading_relation_hops(
    model: type[models.Model],
    field_path: str,
) -> tuple[RelationPathHop, ...]:
    """Return ``classify_path``'s hops for the longest leading part of ``field_path`` it classifies.

    The relation segments a path crosses before whatever follows them: a column,
    a transform or key path past it (``created__year``, ``data__key``), or a
    segment that resolves to nothing. Each hop's ``target_model`` is the model
    Django's join reaches, and the hops cover ``field_path``'s first
    ``len(hops)`` segments. Empty when even the first segment does not classify
    as a relation.
    """
    segments = field_path.split(LOOKUP_SEP)
    for end in range(len(segments), 0, -1):
        with contextlib.suppress(PathResolutionError):
            return _classify_path_cached(model, LOOKUP_SEP.join(segments[:end])).hops
    return ()


def relation_path_target(
    model: type[models.Model],
    relation_path: str,
) -> type[models.Model] | None:
    """Return the model ``relation_path`` reaches from ``model``, ``None`` off the relations.

    Every segment must be a relation Django can join (``leading_relation_hops``): a column,
    a name the model reached does not carry, or a ``GenericForeignKey`` answers ``None``.
    """
    hops = leading_relation_hops(model, relation_path)
    return hops[-1].target_model if len(hops) == len(relation_path.split(LOOKUP_SEP)) else None


def require_relation_path(
    labels: tuple[str, str],
    owner: type[object],
    declared_attr: str,
    relation: str,
    model: type[models.Model],
) -> type[models.Model]:
    """Return the model ``relation`` reaches from ``model``, refusing a path that is not all relations.

    A related declaration (``RelatedFilter`` / ``RelatedOrder``) reads its target
    across every segment of its ``field_name``, so a path ``relation_path_target``
    answers ``None`` for is a declaration error. ``labels`` is the
    ``(set family, declaration)`` pair the message names, such as
    ``("FilterSet", "RelatedFilter")``.
    """
    family, declaration = labels
    reached = relation_path_target(model, relation)
    if reached is None:
        segment = relation.split(LOOKUP_SEP)[len(leading_relation_hops(model, relation))]
        raise ConfigurationError(
            f"{family} {owner.__qualname__}: {declaration} {declared_attr!r} has field_name "
            f"{relation!r}, but {segment!r} is not a relation of the model the "
            f"path has reached from {model.__qualname__}. A {declaration}'s field_name must "
            "name a path of relations.",
        )
    return reached


def descendant_relation_path(
    model: type[models.Model],
    relation_path: str,
    target_model: type[models.Model],
) -> str:
    """Return ``relation_path`` from ``model`` continued down the parent links to ``target_model``.

    A relation reaching a model that ``target_model`` extends by multi-table inheritance reaches a
    ``target_model`` row only across the reverse parent links from the ancestor down, each named as
    a query spells it (``venue`` reaching ``Venue`` reads ``SelfServeDesk`` rows as
    ``venue__lendingdesk__selfservedesk``). ``relation_path`` is returned as it is for any other
    ``target_model`` (the model reached, a proxy or an ancestor of it), for a path that is not all
    relations, and when Django hides a link's reverse relation (``related_name="+"``: every hidden
    relation of a model shares that one name, so no query names the link alone).
    """
    joined = relation_path_target(model, relation_path)
    if joined is None:
        return relation_path
    reached = require(joined._meta.concrete_model, is_model_class)
    target = require(target_model._meta.concrete_model, is_model_class)
    if target is reached or not issubclass(target, reached):
        return relation_path
    links = [link.join_field for link in target._meta.get_path_from_parent(reached)]
    if any(relation_bool(link, "hidden") for link in links):
        return relation_path
    names = [require_instance(read_attr(link, "name"), str) for link in links]
    return LOOKUP_SEP.join((relation_path, *names))


@lru_cache(maxsize=2048)
def _path_traverses_to_many_cached(model: type[models.Model], field_path: str) -> bool:
    """Answer ``path_traverses_to_many`` for definition-time model/path pairs (cached)."""
    return type(field_path) is str and any(
        hop.many_side for hop in leading_relation_hops(model, field_path)
    )


def path_traverses_to_many(model: type[models.Model], field_path: str) -> bool:
    """Return whether an ORM ``field_path`` traverses a to-many relation.

    True when any relation the path crosses (``leading_relation_hops``) multiplies rows, whatever
    follows it: a column, a transform (``genres__name__icontains``) or a name that resolves to
    nothing (``genres__nonexistent``). ``False`` when nothing the path crosses does, an
    unresolvable head, a ``GenericForeignKey`` head and a hashable value whose type is not exactly
    ``str`` included.

    Each hop answers by ``PathInfo.m2m``, not by ``relation_kind``, which reads every
    ``ManyToOneRel`` as many-side: the reverse side of a ``ForeignKey(unique=True)`` is
    single-valued, so it needs neither the ``distinct`` that filter generation sets nor the
    row-preserving aggregate that order resolution uses for a ``True`` path.
    """
    return _path_traverses_to_many_cached(model, field_path)


def is_forward_many_to_many(field: object) -> TypeGuard[ConcreteField]:
    """Return whether ``field`` is a forward ``ManyToManyField`` (never its reverse rel)."""
    return is_concrete_field(field) and relation_bool(field, "many_to_many")


def is_forward_single_relation(field: object) -> bool:
    """Return whether ``field`` is a forward relation to one row, whatever its shape.

    A ``ForeignKey`` / ``OneToOneField`` (the MTI parent link included), a
    ``ForeignObject`` of any width and a ``GenericForeignKey``: exactly the
    relations ``relation_kind`` reads ``"forward_single"``. ``is_relation`` is read
    too, since a plain column also classifies ``"forward_single"``.
    """
    return relation_bool(field, "is_relation") and relation_kind(field) == "forward_single"


@dataclass(frozen=True)
class RelationLink:
    """A relation link's column pairs, as Django's ``ForeignObject`` declares them.

    ``carriers`` are the columns on the model that STORES the key; ``targets`` are the columns they
    reference, index-for-index. Which model each side lives on depends on the hop:

    - a forward ``ForeignKey`` / ``OneToOneField`` / ``ForeignObject``: carriers on the source row,
      targets on the related model (its pk, a ``to_field``, the ``to_fields``);
    - a reverse FK, one-to-one or ``ForeignObject``: carriers on the child, targets on the source
      row;
    - a ``GenericRelation``: the child's ``object_id`` carrying the source pk;
    - its reverse ``GenericRel``, read from the generic-key row: the same pair, so the
      ``object_id`` carrier is on the source row and its target is the pk of the model that
      declares the ``GenericRelation``;
    - an M2M hop in either direction: the through table's foreign key onto the SOURCE model, so
      carriers on the through row and targets on the source row (its pk, or that key's
      ``to_field``).

    Both are empty for a shape with no such link: a ``GenericForeignKey``, a non-relation, an M2M
    whose through table does not resolve.
    """

    carriers: tuple[ConcreteField, ...] = ()
    targets: tuple[ConcreteField, ...] = ()

    @property
    def carrier_attnames(self) -> tuple[str, ...]:
        """The carrier columns' attnames, in link order."""
        return tuple(field.attname for field in self.carriers)

    @property
    def target_attnames(self) -> tuple[str, ...]:
        """The target columns' attnames, in link order."""
        return tuple(field.attname for field in self.targets)


def relation_link(field: object) -> RelationLink:
    """Return the column pairs of the link ``field`` is, or is the reverse of.

    The one reader of "which columns join this relation"; ``RelationLink`` says which side each
    pair sits on. Never derive a column from a relation's ``attname`` instead: it names the carrier
    only for a ``ForeignKey`` (``<name>_id``), while a plain ``ForeignObject`` has
    ``attname == name`` and ``column`` ``None``.

    Shapes that carry no pairs answer the empty ``RelationLink``. An M2M whose through key is no
    ``ForeignKey`` raises ``ConfigurationError`` (``m2m_through_link_fields``).
    """
    link = field
    carriers: tuple[ConcreteField, ...] | None = getattr(field, "local_related_fields", None)
    if carriers is None:
        link = (
            m2m_through_link_fields(field)[0]
            if relation_bool(field, "many_to_many")
            else read_attr(field, "field", None)
        )
        carriers = getattr(link, "local_related_fields", None)
    if not carriers:
        return RelationLink()
    targets: tuple[ConcreteField, ...] = getattr(link, "foreign_related_fields", ())
    return RelationLink(carriers=carriers, targets=targets)


def m2m_through_link_fields(
    field: object,
    *,
    correlated: bool = False,
) -> tuple[ForeignKeyField | None, ForeignKeyField | None]:
    """Return the M2M through table's (FK onto the source, FK onto the target) for one M2M hop.

    ``field`` is the forward ``ManyToManyField`` or the reverse ``ManyToManyRel``. The keys are
    read off the first and last joins of its ``path_infos``, Django's own plan, which honors
    ``through_fields`` and so stays exact for a self-referential M2M, where picking the through
    model's FKs by target would be ambiguous; a parent-link join stands between them when they sit
    on different multi-table-inheritance levels. ``(None, None)`` for a field that carries no
    ``path_infos`` (a ``FieldMeta`` snapshot).

    Raises ``ConfigurationError`` for a through key that is no ``ForeignKey`` (a
    ``ForeignObject``). A ``correlated`` reader (a filter walk correlating the through rows of
    visible targets) also refuses what :func:`m2m_through_join_path` refuses.
    """
    if not _is_traversable_relation(field):
        return None, None
    infos = m2m_through_join_path(field) if correlated else field.path_infos
    source, target = read_attr(infos[0].join_field, "field", None), infos[-1].join_field
    if is_single_column_foreign_key(source) and is_single_column_foreign_key(target):
        return source, target
    raise _no_foreign_key_through(
        field,
        target if is_single_column_foreign_key(source) else source,
    )


def m2m_through_join_path(field: object) -> Sequence[PathInfo]:
    """Return the joins a walk crosses through a many-to-many ``field``'s through rows.

    Its ``path_infos``, refused with ``ConfigurationError`` for a through key of several
    columns (a multi-column ``ForeignObject``), whose rows no one key column joins, and for a
    through key onto the source declared neither on the model declaring the key onto the
    target nor on a descendant of it (keys on different multi-table-inheritance levels),
    whose rows carry no target key to correlate.
    """
    infos = require(field, _is_traversable_relation).path_infos
    source, target = read_attr(infos[0].join_field, "field"), infos[-1].join_field
    for key in (source, target):
        if len(relation_link(key).carriers) != 1:
            raise _no_foreign_key_through(field, key)
    declared = require(read_attr(target, "model"), is_model_class)
    if not issubclass(require(read_attr(source, "model"), is_model_class), declared):
        raise ConfigurationError(
            f"{_through_relation(field)}: through key {source} is declared on neither "
            f"{declared._meta.label} nor a descendant of it, where through key {target} is: the "
            "through model holds its two keys on different multi-table-inheritance levels, so "
            "its rows cannot be correlated under a target type that hides rows. Declare both "
            "through keys on one model.",
        )
    return infos


def _no_foreign_key_through(field: object, key: object) -> ConfigurationError:
    return ConfigurationError(
        f"{_through_relation(field)}: through key {key} is a {type(key).__name__}, not a "
        "ForeignKey, and this relation joins, correlates or stores its through rows by "
        "ForeignKey. Declare each through key onto an endpoint as a ForeignKey.",
    )


def _through_relation(field: object) -> str:
    """Return ``"<app>.<Model>.<relation>"`` for a many-to-many ``field`` read from its source."""
    infos = require(field, _is_traversable_relation).path_infos
    return f"{infos[0].from_opts.label}.{read_attr(field, 'name')}"


def is_single_column_foreign_key(field: object) -> TypeGuard[ForeignKeyField]:
    """Return whether ``field`` is a forward FK / OneToOne whose value is one column.

    Ask it before reading ``.column``, ``.attname`` or ``.target_field`` as ONE column. A
    multi-table-inheritance parent link passes. A reverse relation, a many-to-many, a
    ``GenericForeignKey``, a ``GenericRelation`` and a plain ``ForeignObject`` of any width do not
    (spec-034 Decision 5); the ``column`` check refuses a ``ForeignKey`` shape whose value is not
    one concrete column.
    """
    return isinstance(field, models.ForeignKey) and getattr(field, "column", None) is not None


@overload
def stored_value_link(field: ConcreteField) -> tuple[ConcreteField, tuple[str, ...]]: ...
@overload
def stored_value_link(field: ModelField) -> tuple[ModelField, tuple[str, ...]]: ...
def stored_value_link(field: ModelField) -> tuple[ModelField, tuple[str, ...]]:
    """Return the column ``field`` stores and the target-field names the walk to it crosses.

    A ``ForeignKey`` / ``OneToOneField`` holds the value of the column it references, which may
    itself be a foreign key: a one-to-one primary key, a multi-table-inheritance parent link, a
    ``to_field`` naming another key. Each link is followed to its ``target_field`` up to the first
    column that is not a foreign key, as ``ForeignKey.get_col`` does, so a value typed or
    range-checked against the column (``[0]``) is held to the column that stores it. Appended to a
    path ending on ``field``, the names reach that column (``pk`` + ``("id",)`` is ``pk__id``),
    which Django reads on the key's own column with no join. Any other field, a composite primary
    key and a reverse relation included, answers itself and ``()``. A ``GeneratedField`` reached
    answers as the column it computes (``generated_column``).
    """
    names: list[str] = []
    while isinstance(field, models.ForeignKey):
        field = field.target_field
        names.append(field.name)
    return generated_column(field) or field, tuple(names)


def carrier_backed_link(field: object) -> RelationLink | None:
    """Return the link of a forward relation whose value lives only in separate carrier columns.

    That is a forward ``ForeignObject`` that is not a ``ForeignKey``: its own ``column`` is
    ``None``. ``None`` for every other field: a ``ForeignKey`` / ``OneToOneField`` has a column of
    its own, a ``GenericRelation`` is many-valued, a ``GenericForeignKey`` has no link pairs, and
    the link of a reverse descriptor (a ``GenericRel`` included) belongs to the field on the other
    model.
    """
    if not is_forward_single_relation(field) or is_single_column_foreign_key(field):
        return None
    link = relation_link(field)
    return link if link.carriers else None


def non_pk_forward_link(field: object) -> RelationLink | None:
    """Return the link of a forward relation keyed by columns other than the related pk.

    A ``ForeignKey`` whose ``to_field`` is not the pk, or a ``ForeignObject`` whose ``to_fields``
    are not that one field (the members of a ``CompositePrimaryKey`` are not). Django reaches
    ``<relation>__pk`` of such a relation through a join, and an inner join drops a source row
    whose carriers match no related row (no database constraint holds a ``ForeignObject``, nor a
    ``db_constraint=False`` key). ``None`` for a relation keyed by the related pk, whose
    ``<relation>__pk`` Django trims to the carrier column, for a ``GenericForeignKey``, which has
    no link pairs, and for every field that is not a forward single-valued relation.
    """
    if not is_forward_single_relation(field):
        return None
    link = relation_link(field)
    if not link.carriers:
        return None
    # A forward single-valued relation with link pairs names a resolved model; an
    # unresolved ``"app.Model"`` string is a ``TypeError``.
    related = require(read_attr(field, "related_model", None), is_model_class)
    return None if link.targets == (related._meta.pk,) else link


def non_pk_relation_key_attname(field: object) -> str | None:
    """Return the related column a write through ``field`` stores, when it is not the related pk.

    A ``ForeignKey`` / ``OneToOneField`` stores the value of the column it references (its
    ``to_field``). A forward M2M's through row stores the value of the column its target-side
    foreign key references, which is also what ``.set()`` reads a non-instance member as. ``None``
    when that column is the related pk, and for a ``GenericForeignKey``, a ``GenericRelation``, a
    reverse relation or a plain column. A ``ForeignObject`` that is not a ``ForeignKey`` stores
    nothing itself, so its answer (its first target column, unless it is keyed by the pk) is no key
    to write.
    """
    if is_forward_many_to_many(field):
        _source_fk, field = m2m_through_link_fields(field)
    link = non_pk_forward_link(field)
    return None if link is None else link.target_attnames[0]


def order_column_paths(field_path: str, terminal: ModelField | None) -> tuple[str, ...]:
    """Return the column paths an ordering term over ``field_path`` orders by, in order.

    A path ending on a carrier-backed forward relation (:func:`carrier_backed_link`) orders by each
    carrier column in link order, under the relations the path crosses: ``"shelf__fo"`` over
    ``from_fields=["tenant", "code"]`` is ``("shelf__tenant", "shelf__code")``, what Django's
    ``order_by("shelf__fo")`` compiles to and ``F("shelf__fo")`` cannot spell
    (spec-028 Decision 3). Every other path is returned unchanged. ``terminal`` is the field
    ``field_path`` ends on, the ``terminal`` of its :func:`classify_path`, or ``None`` past a
    transform, which no carrier spells.
    """
    link = carrier_backed_link(terminal)
    if link is None:
        return (field_path,)
    head, _sep, _tail = field_path.rpartition(LOOKUP_SEP)
    prefix = f"{head}{LOOKUP_SEP}" if head else ""
    return tuple(f"{prefix}{carrier.name}" for carrier in link.carriers)


def instance_accessor(field: object) -> str:
    """Return the attribute name relation rows are reached through on an instance.

    A reverse relation answers its accessor (``get_accessor_name()``), which attribute access and
    ``prefetch_related()`` read and which can differ from ``field.name``, its query name
    (spec-032 Decision 6). A forward field answers ``name``. An
    ``optimizer/field_meta.py::FieldMeta`` answers the accessor its builder took from this helper.

    ``field.name`` stays the GraphQL-surface and optimizer-key vocabulary; generated relation reads
    and optimizer prefetch paths use the instance spelling. ``respell_relation_path`` translates a
    whole lookup path between the two.
    """
    precomputed: str | None = getattr(field, "accessor_name", None)
    if precomputed is not None:
        return precomputed
    get_accessor_name: Callable[[], str] | None = getattr(field, "get_accessor_name", None)
    if get_accessor_name is not None:
        return get_accessor_name()
    return require(read_attr(field, "name"), is_str)


def reverse_relation_by_accessor(model: type[models.Model], part: str) -> ForeignObjectRel | None:
    """Return the reverse relation of ``model`` whose accessor name is spelled ``part``.

    ``_meta.get_field`` finds a reverse relation by its query name, which may differ from the
    accessor, so each relation is asked for ``get_accessor_name()``. A miss returns ``None``.
    """
    reverse = (rel for rel in model._meta.get_fields() if isinstance(rel, ForeignObjectRel))
    return next((rel for rel in reverse if rel.get_accessor_name() == part), None)


def field_by_attribute(model: type[models.Model], name: str) -> ModelField | None:
    """Return the field or reverse relation ``model`` holds under the instance attribute ``name``.

    A reverse relation answers by its accessor (``reverse_relation_by_accessor``), any other
    field by a name ``Options.get_field`` holds for it (its name, a concrete field's
    ``attname``). ``None`` for anything else, a reverse relation's query name where it differs
    from the accessor and the ``pk`` alias included.
    """
    reverse = reverse_relation_by_accessor(model, name)
    if reverse is not None:
        return reverse
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    return None if isinstance(field, ForeignObjectRel) else field


#: The two vocabularies Django names a relation lookup path in: ``"query"`` for
#: ``select_related``, ``only()`` and filters (a reverse relation's
#: ``related_query_name()``), ``"accessor"`` for ``prefetch_related`` and the
#: instance attribute (a reverse relation's ``get_accessor_name()``).
RelationSpelling: TypeAlias = Literal["query", "accessor"]


def _relation_spelled(
    model: type[models.Model],
    part: str,
    spelling: RelationSpelling,
) -> object | None:
    """Return the relation of ``model`` that ``part`` names in ``spelling``, or ``None``.

    A scalar field answers to its name too, so the caller checks ``is_relation``.

    Each vocabulary is asked through the Django metadata that defines it, so a
    query name of one relation that equals the accessor of another resolves to
    the relation the spelling means. Under ``"query"`` it is ``_meta.get_field``
    (forward fields by name, reverse relations by query name), and only a field
    whose ``name`` is ``part`` answers: the ``attname`` alias the field map also
    holds names a column, never a relation hop. Under ``"accessor"`` a reverse
    relation answers by ``get_accessor_name()``, a forward field by its name.
    """
    field: object
    if spelling == "accessor":
        field = field_by_attribute(model, part)
        if isinstance(field, ForeignObjectRel):
            return field
    else:
        try:
            field = model._meta.get_field(part)
        except FieldDoesNotExist:
            return None
    if getattr(field, "name", None) != part:
        return None
    return field


def respell_relation_path(
    model: type[models.Model],
    path: str,
    *,
    source: RelationSpelling,
) -> str | None:
    """Return the lookup ``path`` from ``model``, given in ``source`` spelling, in the other one.

    ``None`` when a hop names no relation in ``source`` spelling (an unknown name, a column, a
    ``to_attr``), names one without a model (a ``GenericForeignKey``), or is a hidden reverse
    relation without an accessor; a caller compares such a path as written.
    """
    hops: list[str] = []
    for field in relation_path_fields(model, path, source=source):
        spelled: object = (
            field.get_accessor_name()
            if source == "query" and isinstance(field, ForeignObjectRel)
            else relation_name(field, "name")
        )
        if type(spelled) is not str:
            return None
        hops.append(spelled)
    return LOOKUP_SEP.join(hops) or None


def relation_path_fields(
    model: type[models.Model],
    path: str,
    *,
    source: RelationSpelling,
    fallback: RelationSpelling | None = None,
) -> tuple[object, ...]:
    """Return the relation each hop of the lookup ``path`` from ``model`` names.

    Empty when a hop names no relation to a model in ``source`` spelling
    (``_relation_spelled``), nor in ``fallback``, which a hop ``source`` names nothing for is read in.
    """
    fields: list[object] = []
    for part in path.split(LOOKUP_SEP):
        field = _relation_spelled(model, part, source)
        if field is None and fallback is not None:
            field = _relation_spelled(model, part, fallback)
        related: object = getattr(field, "related_model", None)
        if not getattr(field, "is_relation", False) or not is_model_class(related):
            return ()
        fields.append(field)
        model = related
    return tuple(fields)


def is_stored_column(field: object) -> TypeGuard[ConcreteField]:
    """Return whether ``field`` is a stored column of the table its model's rows live in.

    Django's own answer: membership of ``Options.concrete_fields`` of ``field.model`` (the
    declaring parent for a field a multi-table child or a proxy inherits). ``Field.concrete``
    cannot answer it: Django 5.2 reports a forward ``ManyToManyField`` concrete, 6.0 does not. A
    ``ForeignKey`` / ``OneToOneField`` is one; a many-to-many field, a ``GenericRelation``, a
    ``GenericForeignKey``, a column-less ``ForeignObject`` and a reverse descriptor are not.
    """
    return is_concrete_field(field) and field in field.model._meta.concrete_fields


def generated_column(field: object) -> ConcreteField | None:
    """Return the column a ``GeneratedField`` computes, or ``None`` for any other field.

    A clone of its ``output_field`` bound as the generated field's column. spec-052 Decision 3 says
    which facts come from which; its ``null`` holds when either flag does. It answers
    classification reads only (class, nullability, choices, codec). Never hand it to a query, an
    ordering or a projection, which name the generated field by its path, and never read a lookup
    off it, whose registry is its class's alone (``lookup_registry``, ``lookup_operand``).

    One clone is filed per field and model, on the field itself, so an identity test between two
    reads of it holds, a concurrent first read files no second one (``dict.setdefault``), and a
    discarded model (a test's isolated app) is collected with it. A copy Django's abstract
    inheritance takes of a field already read files its own.
    """
    if not isinstance(field, models.GeneratedField):
        return None
    # Keyed by the model, whose id no other model takes while the filed column holds it.
    key = f"_dsf_generated_column_{id(field.model)}"
    state = instance_state(field)
    filed = state.get(key) or state.setdefault(key, _computed_column(field))
    return require(filed, is_concrete_field)


def _computed_column(field: models.GeneratedField) -> ConcreteField:
    """Return a new column computing ``field``, bound as ``generated_column`` describes."""
    output = require(read_attr(field, "output_field"), is_concrete_field)
    column = output.clone()
    column.model = field.model
    column.db_column = field.db_column
    column.set_attributes_from_name(field.name)
    column.choices = field.choices
    column.blank = field.blank
    column.help_text = field.help_text
    column.null = field.null or output.null
    return column


def generated_column_source(column: ConcreteField) -> models.GeneratedField | None:
    """Return the ``GeneratedField`` whose computed column ``column`` is, or ``None`` for any other.

    The inverse of ``generated_column``, by identity. A filter's path resolves to the clone, and
    its lookups are read through this field (``lookup_registry``, ``lookup_operand``). An unbound
    transform output, which has no model or name, answers ``None``.
    """
    model = getattr(column, "model", None)
    name = getattr(column, "name", None)
    if not is_model_class(model) or not isinstance(name, str):
        return None
    field = model._meta.get_field(name)
    if isinstance(field, models.GeneratedField) and generated_column(field) is column:
        return field
    return None


def is_row_key_column(column: ConcreteField) -> bool:
    """Return whether a write to ``column`` lands on the primary key of the table holding it.

    The key itself (a multi-table child's parent link, the key a child inherits from its parent and
    the ``CompositePrimaryKey`` field a ``pk`` alias resolves to included), or a member of a
    composite key. A member's own ``primary_key`` flag is ``False``, so the flag alone cannot
    answer this; Django's own unique check reads the same ``pk_fields``
    (``Model._perform_unique_checks``).
    """
    return column.primary_key or column in column.model._meta.pk_fields


def root_key_column(field: ConcreteField | None) -> ConcreteField | None:
    """Return the field whose column stores ``field``'s value, following parent links upward."""
    while (
        field is not None
        and isinstance(field, models.ForeignKey)
        and relation_bool(field.remote_field, "parent_link")
    ):
        field = field.target_field
    return field


def holds_row_primary_key(field: ModelField, model: type[models.Model]) -> bool:
    """Return whether ``field`` stores the primary-key value of every ``model`` row.

    ``model``'s own primary key does, and so does an ancestor's primary key when the parent
    links of both lead to one column (``root_key_column``): each such link stores the next
    model's key. Any other ancestor key (a second concrete parent's, or one behind a link
    that is not its model's key) does not, nor does the key of a model ``model`` does not
    derive from.
    """
    if isinstance(field, ForeignObjectRel) or not field.primary_key:
        return False
    return issubclass(model, field.model) and (
        root_key_column(field) is root_key_column(model._meta.pk)
    )


def row_key_names(model: type[models.Model]) -> tuple[str, ...]:
    """Return every field name of ``model`` holding its rows' key (``holds_row_primary_key``).

    ``("id", "venue_ptr", "lendingdesk_ptr")`` for the multi-table child ``SelfServeDesk``.
    """
    if introspection.mro_attr(model._meta, "pk", None) is None:
        return ()
    held = [field.name for field in model._meta.fields if holds_row_primary_key(field, model)]
    return tuple(dict.fromkeys((*held, model._meta.pk.name)))


def field_named_path(model: type[models.Model], path: str) -> str:
    """Return the ORM ``path`` from ``model`` with each segment spelled by its field's own name.

    Django also reads ``pk`` and a forward relation's ``attname``: ``shelf_id`` is ``shelf``,
    ``shelf__pk`` is ``shelf__id``. Segments past the last field named (a transform, a key
    path, a queryset alias) are kept, one segment for each of ``path``.
    """
    segments = path.split(LOOKUP_SEP)
    reached: object = model
    for index, segment in enumerate(segments):
        if not is_model_class(reached):
            break
        try:
            field = _resolve_segment_field(reached, segment)
        except FieldDoesNotExist:
            break
        name = read_attr(field, "name", None)
        if not is_str(name):
            break
        segments[index] = name
        reached = field.related_model
    return LOOKUP_SEP.join(segments)


def field_name_paths(model: type[models.Model], path: str) -> tuple[str, ...]:
    """Return ``field_named_path``'s ``path``, a final ``pk`` once per ``row_key_names`` name."""
    head, _sep, last = path.rpartition(LOOKUP_SEP)
    owner = relation_path_target(model, head) if head else model
    if last != "pk" or owner is None:
        return (field_named_path(model, path),)
    prefix = f"{field_named_path(model, head)}{LOOKUP_SEP}" if head else ""
    return tuple(f"{prefix}{name}" for name in row_key_names(owner))


def written_model_field(model: type[models.Model], source: str) -> ConcreteField | None:
    """Return the concrete model field a one-segment ``source`` writes, or ``None``.

    DRF assigns ``validated_data[source]`` onto the instance by ``setattr`` (update) or as a
    constructor kwarg (create), so every spelling Django accepts there names the field written: its
    name, a forward relation's ``attname``, and ``pk``, the primary-key alias every model answers
    to. A source naming no concrete field (a serializer-only key a custom ``create()`` reads, a
    reverse accessor) writes nothing on the model and yields ``None``.
    """
    try:
        field = _resolve_segment_field(model, source)
    except FieldDoesNotExist:
        return None
    # A reverse relation (``ForeignObjectRel``) is no attribute DRF writes.
    return field if isinstance(field, models.Field) else None

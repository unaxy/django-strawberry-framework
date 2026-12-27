"""Relation-shape helpers shared by converters, resolvers, the optimizer, and input selectors."""

from __future__ import annotations

import contextlib
import threading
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
    ``object_id`` carrier is a column of the generic-key row it is read from. Their link targets
    are the related row's columns; every other kind's link carriers sit on the related row (or
    on an M2M's through row).
    """
    return kind in ("forward_single", "reverse_generic")


@dataclass(frozen=True)
class RelationPathHop:
    """One resolved relation segment of a classified model-field path.

    ``kind`` is ``relation_kind(field)`` - the semantic topology of the hop.
    ``many_side`` is the SQL-cardinality answer read from Django's
    ``PathInfo`` records (``any(pi.m2m for pi in field.path_infos)``): despite
    the name, ``PathInfo.m2m`` is ``True`` for an ordinary non-unique reverse
    FK too, so it, not ``kind``, decides whether the hop multiplies rows.
    ``target_model`` is ``field.path_infos[-1].to_opts.model`` - the model the
    walk continues from after one declared segment (which may expand to several
    ``PathInfo`` records, e.g. an M2M through table, collapsed at the segment
    boundary). No Django ``PathInfo`` object is retained on the frozen record.
    """

    segment: str
    kind: RelationKind
    target_model: type[models.Model]
    many_side: bool


@dataclass(frozen=True)
class ClassifiedPath:
    """The strict, immutable classification of one model-field path.

    ``hops`` are the ordered relation segments (empty for a local scalar).
    ``terminal`` is NEVER ``None`` except for a ``pk`` segment on a pk-less
    abstract model, where it is ``None``: for a path ending on a column it is that
    concrete Django field; for a relation-terminal path (e.g. ``genres`` used
    by an ``isnull`` relation filter) it is the terminal relation descriptor
    itself, which ALSO appears as the last hop. ``first_many_index`` is the
    index into ``hops`` of the first ``many_side`` hop, or ``None`` when the
    whole path is row-preserving.
    """

    model: type[models.Model]
    path: str
    hops: tuple[RelationPathHop, ...]
    terminal: ModelField
    first_many_index: int | None


def _resolve_segment_field(model: type[models.Model], segment: str) -> ModelField:
    """Return the field a path segment names, resolving ``pk`` to the pk field.

    ``pk`` is Django's ORM alias for the model's primary key; a ``pk`` segment
    anywhere in a path behaves like that pk field. Any other unresolvable
    segment surfaces as ``FieldDoesNotExist`` for the caller to convert into a
    typed ``PathResolutionError`` (this includes a hidden reverse relation
    declared ``related_name="+"``, whose reverse name ``get_field`` rejects,
    and a model carrying no ``_meta`` at all, as the bare ``Model`` root does).
    """
    if introspection.mro_attr(model, "_meta", None) is None:
        raise FieldDoesNotExist(f"{model.__name__} has no field named {segment!r}")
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

    A traversable relation is one exposing usable ``path_infos``. A forward
    ``GenericForeignKey`` reports ``is_relation=True`` but defines NO
    ``path_infos`` - reading it before this guard would raise ``AttributeError``
    instead of the typed error, so ``path_infos`` is touched ONLY after this
    returns ``True``.
    """
    if not relation_bool(field, "is_relation"):
        return False
    return hasattr(field, "path_infos")


def classify_path(model: type[models.Model], field_path: str) -> ClassifiedPath:
    """Strictly classify an ORM ``field_path`` into an immutable relation plan.

    Splits on ``LOOKUP_SEP`` and walks each segment through
    ``Model._meta.get_field`` (with ``pk`` resolved to the pk field). A
    non-relation field is a valid terminal only as the LAST segment; anywhere
    earlier the path continues past an untraversable column and raises. A
    relation segment must expose ``path_infos``; its hop records
    ``relation_kind(field)`` as ``kind`` and ``any(pi.m2m ...)`` as
    ``many_side``, and the walk continues from ``path_infos[-1].to_opts.model``.
    A relation reached at the final segment is preserved as ``terminal`` AND as
    the last hop. Raises ``PathResolutionError`` (naming model, path, and
    segment) for a missing, non-traversable (forward ``GenericForeignKey``), or
    non-relation-mid-path segment.

    ``_classify_path_cached`` layers a bounded ``lru_cache`` over it for the
    hot ``path_traverses_to_many`` path, keyed on the hashable,
    definition-time-stable ``(model, field_path)`` pair.

    ``filters/base.py::_filterset_resolved_field`` walks a filter's ``field_name`` with
    it (cached), so a declared filter over ``pk`` resolves as the ORM resolves it; on a
    path this classifier refuses that reader keeps django-filter's own walk
    (``django_filters.utils.get_model_field``), whose answer there (``None``, a forward
    ``GenericForeignKey``, a lazy-relation ``RuntimeError``) is the one its callers read,
    unless that walk stayed on a model past a part it cannot cross (a key path into a
    column, ``payload__flag``), which names no field there.

    Two other ``_meta`` path walkers share the split-and-``get_field``
    mechanism under different contracts and stay separate:
    ``optimizer/plans.py::_select_path_missing_connectors`` answers the connectors a
    ``select_related`` path still needs under a ``.only()`` projection, or
    ``None`` when the path does not resolve; and
    ``utils/querysets.py::_prefetch_relation_target_or_none`` answers the
    terminal model or ``None`` (fail-open, in ``_relation_spelled``'s accessor
    then query spelling) for the consumer-``Prefetch`` target check. A caller needing
    another walker's answer, or this classifier gaining an accessor-name
    fallback or a non-raising mode, reopens the question.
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

    The walk is ``_walk_lookup_expr``'s, from ``field.cached_col``, the column Django's
    ``Query.build_lookup`` starts from, so every transform and lookup is the one Django's
    query resolves; for a ``GeneratedField`` that is its ``output_field`` instance's
    registry (``lookup_registry``), never the copy of the output class's lookups the
    generated field files on itself. The field is the output of the transforms the
    expression applies (the lookup's left-hand side), the column's own output when it
    applies none; an output that is a ``GeneratedField``'s ``output_field`` instance
    answers as the column it computes (``generated_column``), so an identity test
    against that column holds. The nodes are the classes the predicate holds past the
    column (``_LookupWalk.node_types``). Raises ``LookupValidationError`` as the walk does.
    """
    walk = _walk_lookup_expr(field, lookup_expr)
    output = require(read_attr(walk.lhs, "output_field"), is_concrete_field)
    if output is lookup_registry(field):
        output = generated_column(field) or output
    return output, walk.lookup, walk.node_types


def lookup_transform_parts(terminal: ModelField | Expression, lookup_expr: str) -> tuple[str, ...]:
    """Return the parts of ``lookup_expr`` Django's query applies to ``terminal`` as transforms.

    Every part ahead of the final one, and the final one too when it is a trailing
    transform with an implicit ``exact`` (``_walk_lookup_expr``'s rule, Django's own
    ``Query.build_lookup``): ``genre_key__in`` applies ``genre_key``, and so does a bare
    ``genre_key``. ``terminal`` may be a queryset expression (an annotation), which the
    walk starts from as itself, as ``Query.build_lookup`` does. Raises
    ``LookupValidationError`` as the walk does.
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

    ``field`` itself, except a ``GeneratedField``: its ``cached_col`` / ``get_col`` hand the
    query a ``Col`` whose output is the ``output_field`` instance, so every lookup and
    transform resolves there. The generated field's own ``get_lookup`` / ``get_transform``
    answer a name from the copy of the output class's lookups
    ``GeneratedField.contribute_to_class`` files on it, falling back to the
    ``output_field`` only for a name the copy lacks, so a later registration (on that
    instance, or on the output class after the model was built) replacing a name the copy
    holds is answered by the copy's original, and the copy's ``get_lookups()`` lists
    neither kind of later registration.
    """
    if isinstance(field, models.GeneratedField) and field.output_field is not None:
        return field.output_field
    return field


def _walk_lookup_expr(terminal: ModelField | Expression, lookup_expr: str) -> _LookupWalk:
    """Return the expression ``lookup_expr``'s final lookup applies to, that lookup, and its transforms.

    Lookup validation is a contract SEPARATE from path classification. ``terminal`` is a
    ``ClassifiedPath.terminal`` - a concrete Django field or a relation
    descriptor (forward relation field / ``ForeignObjectRel``) - or a queryset
    expression, which starts the walk as itself. ``lookup_expr``
    is a ``LOOKUP_SEP``-joined chain of zero or more transforms followed by a
    final lookup (e.g. ``"icontains"``, ``"date__year__gte"``, ``"exact"``,
    ``"isnull"``).

    The walk advances an EXPRESSION cursor (the terminal's column, then
    successive transform instances). For each non-final part the cursor's
    ``get_transform`` must resolve a transform; the cursor advances to that
    transform bound to the previous cursor, so validation of the next part runs
    against the transform's own output field - NEVER re-validated against the
    original terminal. For the final part the cursor's ``get_lookup`` is tried
    first; if it returns ``None`` the part is treated as a TRAILING TRANSFORM
    with an implicit ``exact`` (Django's own ORM semantics: a lookup path
    ending on a transform compiles as ``transform + exact``), accepted only
    when the transform's output field supports ``exact``.

    A ``Field`` terminal (scalar or forward relation) starts the walk at its
    column, ``Field.cached_col``: the ``Col`` whose output field is the
    terminal itself, which is where Django's own ``Query.build_lookup`` starts.
    The column answers ``get_lookup`` / ``get_transform`` through that output
    field, and a transform that declares no ``output_field`` of its own
    (``Lower``, a ``JSONField`` key) resolves one from the column, so
    ``lower__icontains`` and ``a__b`` validate exactly as Django compiles them.
    A reverse ``ForeignObjectRel`` has no column; it starts the walk as itself,
    answering ``get_lookup`` / ``get_transform`` through its forward field
    (``RelatedIsNull`` / ``RelatedExact`` / ``RelatedIn``).

    The answer's ``lookup`` is the resolved final lookup CLASS (the
    trailing-transform case answers the ``exact`` lookup class).

    Raises ``LookupValidationError`` (naming the terminal, the full
    ``lookup_expr``, and the offending part) for an empty expression, an empty
    part, an unresolvable mid-chain transform, or a final part that is neither
    a lookup nor a trailing transform with a supported ``exact``.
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

    A relation reaching a model that ``target_model`` extends by multi-table
    inheritance (its concrete model a strict subclass of the one reached) reaches a
    ``target_model`` row only across the reverse parent links Django joins from the
    ancestor down: ``Options.get_path_from_parent``, one ``PathInfo`` per link, each
    named by its ``join_field`` as a query spells it (``venue`` reaching ``Venue`` reads
    ``SelfServeDesk`` rows as ``venue__lendingdesk__selfservedesk``). Any other
    ``target_model`` (the model reached, a proxy of it, an ancestor of it), a path whose
    segments are not all relations, and a link whose reverse relation Django hides
    (``related_name="+"``: ``get_field`` reads every hidden relation of a model under
    that one name, so no query names the link alone) leave ``relation_path`` as it is.
    """
    joined = relation_path_target(model, relation_path)
    if joined is None:
        return relation_path
    reached = require(joined._meta.concrete_model, is_model_class)
    if introspection.mro_attr(target_model, "_meta", None) is None:
        return relation_path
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

    True when any relation the path crosses (``leading_relation_hops``) multiplies rows,
    whatever follows it: a column, a transform (``genres__name__icontains``) or a name that
    resolves to nothing (``genres__nonexistent``). ``False`` for an unresolvable head, a
    forward ``GenericForeignKey`` and a value that is no ``str``.

    Each hop answers by ``PathInfo.m2m``, not by ``relation_kind``, which reads every
    ``ManyToOneRel`` as many-side: the reverse side of a ``ForeignKey(unique=True)`` is
    single-valued, so it neither fans out nor needs the ``distinct`` stamp / order
    aggregate a ``True`` would trigger.

    Filter generation uses the result to set ``distinct=True`` on plain
    generated leaf filters; order resolution uses it to replace a fan-out
    ``order_by`` with a row-preserving aggregate. The answer depends only on
    model metadata, so the bounded process-lifetime cache safely serves both
    subsystems.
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

    ``carriers`` are the columns on the model that STORES the key (the link's
    ``local_related_fields``); ``targets`` are the columns they reference on the
    other model (``foreign_related_fields``), index-for-index. Which model each
    side lives on depends on the hop:

    - a forward ``ForeignKey`` / ``OneToOneField`` / ``ForeignObject``: carriers
      on the source row (``(<name>_id,)``, one per ``from_fields`` entry),
      targets on the related model (its pk, a ``to_field``, the ``to_fields``);
    - a reverse FK / reverse one-to-one / reverse ``ForeignObject``: the forward
      link read from the other side, so carriers on the child and targets on the
      source row, except the reverse ``GenericRel`` of a ``GenericRelation``,
      whose link is that ``GenericRelation``'s: its ``object_id`` carrier on the
      source row, its target the pk of the model declaring the ``GenericRelation``;
    - a ``GenericRelation``: the child's ``object_id`` carrying the source pk;
    - an M2M hop in either direction: the through table's foreign key onto the
      SOURCE model (``m2m_through_link_fields``), so carriers on the through row
      and targets on the source row (the source pk, or a through FK's
      ``to_field``).

    Both tuples are empty for every shape that is not such a link (a
    ``GenericForeignKey``, a non-relation, an M2M whose through table does not
    resolve).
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

    The one reader of "which columns join this relation". A forward
    ``ForeignObject`` (``ForeignKey``, ``OneToOneField``, ``GenericRelation``
    included) answers from its own ``local_related_fields`` /
    ``foreign_related_fields``; an M2M hop (forward ``ManyToManyField`` or
    reverse ``ManyToManyRel``) answers from its through table's foreign key onto
    the source model; a reverse descriptor (``ManyToOneRel``, ``OneToOneRel``,
    ``ForeignObjectRel``) answers from its forward ``.field``.
    A relation's ``attname`` names its carrier column only for a ``ForeignKey``
    (``<name>_id``): a plain ``ForeignObject`` has ``attname == name``,
    ``column`` ``None``, and its columns exist only as these pairs, so a
    consumer deriving a column from ``attname`` reads a name no table carries.

    Shapes that carry no pairs answer the empty ``RelationLink``.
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

    Read off the hop's own ``path_infos`` (Django's join plan for the relation,
    which honors ``through_fields`` and so stays exact for a self-referential
    M2M, where scanning the through model's FKs by target would be ambiguous).
    ``field`` is the forward ``ManyToManyField`` or the reverse
    ``ManyToManyRel``; either way the first hop is the reverse of the through
    FK onto the source and the last hop is the through FK onto the target, with
    a parent-link hop between them when the two FKs sit on different
    multi-table-inheritance levels of the through model. ``(None, None)`` for a
    field that carries no ``path_infos`` (a ``FieldMeta`` snapshot). A through key
    that is no ``ForeignKey`` (a ``ForeignObject``) raises ``ConfigurationError``, and a
    ``correlated`` reader (a filter walk correlating the through rows of visible targets)
    also refuses what :func:`m2m_through_join_path` refuses.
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

    ``isinstance(field, models.ForeignKey)`` is the forward-concrete test:
    ``OneToOneField`` subclasses ``ForeignKey`` (MTI ``<parent>_ptr`` parent
    links included), while reverse relations (``ForeignObjectRel``), M2M
    (join-table-backed), ``GenericForeignKey`` (virtual, polymorphic),
    ``GenericRelation`` (a ``ForeignObject`` but not a ``ForeignKey``), and plain
    ``ForeignObject`` relations of any width are all excluded by construction.
    The ``column`` check guards the single-column contract against a
    ``ForeignKey`` shape whose value is not one concrete column. Every consumer
    that joins, casts, or filters on ``.column`` / ``.attname`` /
    ``.target_field`` as ONE column (the visibility cascade's edge, the
    lateral and single-parent fetch link) gates on this predicate.
    """
    return isinstance(field, models.ForeignKey) and getattr(field, "column", None) is not None


@overload
def stored_value_link(field: ConcreteField) -> tuple[ConcreteField, tuple[str, ...]]: ...
@overload
def stored_value_link(field: ModelField) -> tuple[ModelField, tuple[str, ...]]: ...
def stored_value_link(field: ModelField) -> tuple[ModelField, tuple[str, ...]]:
    """Return the column ``field`` stores and the target-field names the walk to it crosses.

    A ``ForeignKey`` / ``OneToOneField`` holds the value of the column it references
    (``ForeignKey.target_field``: the related pk, or its ``to_field``), and that column
    may itself be a key: a one-to-one primary key, a multi-table-inheritance parent
    link (one link per inheritance level), a ``to_field`` naming another key. Each
    link is followed to its ``target_field``, whose name is recorded, to the first
    column that is not a key, the walk ``ForeignKey.get_col`` makes to pick a key's
    output field, so a value typed or range-checked against the column (``[0]``) is
    held to the column that stores it. Appended to a path ending on ``field``, the names
    reach the column (``pk`` + ``("id",)`` is ``pk__id``), which Django reads on the
    key's own column with no join. A field that is not a key (a plain column, a
    composite primary key, a reverse relation) walks no link: itself and ``()``. A
    ``GeneratedField`` reached is answered as the column it computes
    (``generated_column``), whose name is the generated field's own.
    """
    names: list[str] = []
    while isinstance(field, models.ForeignKey):
        field = field.target_field
        names.append(field.name)
    return generated_column(field) or field, tuple(names)


def carrier_backed_link(field: object) -> RelationLink | None:
    """Return the link of a forward relation whose value lives only in separate carrier columns.

    A forward ``ForeignObject`` that is not a ``ForeignKey`` stores nothing in a
    column of its own (``column`` is ``None``): its link is the pairs of
    carrier columns on this model and target columns on the related model that
    :func:`relation_link` reads. ``None`` for every other field, a
    ``ForeignKey`` / ``OneToOneField`` (one column of its own), a
    ``GenericRelation`` (many-valued), a ``GenericForeignKey`` (no link
    pairs) and every reverse descriptor (a ``ForeignObjectRel``, the reverse
    side of a ``GenericRelation`` included, whose link belongs to the field
    on the other model) included.
    """
    if not is_forward_single_relation(field) or is_single_column_foreign_key(field):
        return None
    link = relation_link(field)
    return link if link.carriers else None


def non_pk_forward_link(field: object) -> RelationLink | None:
    """Return the link of a forward relation keyed by columns other than the related pk.

    A ``ForeignKey`` with a ``to_field`` and a ``ForeignObject`` whose
    ``to_fields`` are not the related model's primary key: ``<relation>__pk``
    names a column the source row does not hold, so Django reaches it through
    a join, and a link whose carriers match no related row (no database
    constraint holds a ``ForeignObject``, nor a ``db_constraint=False`` key)
    drops the source row from an inner join. ``None`` for a relation keyed by
    the related pk (Django trims ``<relation>__pk`` to the carrier column, no
    join) and for every field that is not a forward single-valued relation.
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

    A forward ``ForeignKey`` / ``OneToOneField`` stores the value of the column it
    references (``ForeignKey.target_field``: a ``to_field``), and a forward M2M's through
    row stores the value of the column its target-side foreign key references
    (:func:`m2m_through_link_fields`), which is also what ``.set()`` reads a non-instance
    member as. Both read through :func:`non_pk_forward_link`. ``None`` when that column
    is the related pk (the pk is then the stored key itself) and for every field that is
    neither shape.
    """
    if is_forward_many_to_many(field):
        _source_fk, field = m2m_through_link_fields(field)
    link = non_pk_forward_link(field)
    return None if link is None else link.target_attnames[0]


def order_column_paths(field_path: str, terminal: ModelField | None) -> tuple[str, ...]:
    """Return the column paths an ordering term over ``field_path`` orders by, in order.

    A path ending on a carrier-backed forward relation (:func:`carrier_backed_link`)
    orders by each carrier column in link order, under the relations the path
    crosses: ``"fo"`` over ``from_fields=["tenant", "code"]`` is
    ``("tenant", "code")`` and ``"shelf__fo"`` is ``("shelf__tenant",
    "shelf__code")``. That is what Django's string ``order_by("fo")`` compiles
    to (``SQLCompiler.find_ordering_name``: one ``OrderBy`` per local column,
    no join, the related model's ``Meta.ordering`` never applied), and the
    only spelling an expression accepts: ``F("fo")`` reads one column, so
    ``Query.resolve_ref`` raises ``FieldError`` for a link of several. Every
    other path is returned unchanged: a ``ForeignKey`` / ``OneToOneField``
    leaf already names its own column. ``terminal`` is the field
    ``field_path`` ends on, the ``terminal`` of its :func:`classify_path`, which
    the caller has already classified, or ``None`` past a transform, which no carrier
    spells.
    """
    link = carrier_backed_link(terminal)
    if link is None:
        return (field_path,)
    head, _sep, _tail = field_path.rpartition(LOOKUP_SEP)
    prefix = f"{head}{LOOKUP_SEP}" if head else ""
    return tuple(f"{prefix}{carrier.name}" for carrier in link.carriers)


def instance_accessor(field: object) -> str:
    """Return the attribute name relation rows are reached through on an instance.

    Django registers a reverse relation in model metadata under its query name
    (``ForeignObjectRel.name``). Instance attribute access and Django's
    ``prefetch_related()`` traversal reach the reverse descriptor through the
    accessor named by ``get_accessor_name()``. By default a reverse FK or M2M
    uses the related model name plus ``_set`` for its accessor, and a reverse
    one-to-one uses the bare model name. An explicit ``related_query_name``
    sets the query spelling independently of the accessor. Forward fields
    (``ForeignKey``, ``ManyToManyField``, ``OneToOneField``) use ``name`` as the
    instance attribute.
    ``respell_relation_path`` translates a whole lookup path between the two
    vocabularies.

    Three-tier read, matching the two field shapes the package passes
    around: an ``optimizer/field_meta.py::FieldMeta`` carries the accessor
    precomputed on its ``accessor_name`` slot (the builders derive it from
    the raw descriptor via this same helper); a raw Django reverse-relation
    descriptor answers ``get_accessor_name()``; everything else (forward
    fields, test doubles) falls back to ``name``.

    ``field.name`` stays the GraphQL-surface and optimizer-key vocabulary.
    Generated relation reads and optimizer prefetch paths use the instance spelling.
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

    ``_meta.get_field`` registers a reverse relation under its query name.
    Django's prefetch traversal uses the descriptor's instance accessor, which
    may have a different name. The accessor lookup asks each Django
    ``ForeignObjectRel`` in ``_meta.get_fields()`` for ``get_accessor_name()``.
    A miss returns ``None``.
    """
    if introspection.mro_attr(model, "_meta", None) is None:
        return None
    for candidate in model._meta.get_fields():
        if not isinstance(candidate, ForeignObjectRel):
            # Forward relations carry no accessor: their field-map name is it.
            continue
        accessor: object = candidate.get_accessor_name()
        if type(accessor) is str and accessor == part:
            return candidate
    return None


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
    if introspection.mro_attr(model, "_meta", None) is None:
        return None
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

    Walks ``path`` one hop at a time through Django's relation metadata
    (``_relation_spelled``) and spells each hop in the other vocabulary: a
    reverse relation's ``get_accessor_name()`` for an accessor, its ``name``
    (``related_query_name()``) for a query name, a forward field's own name for
    either. ``None`` when a hop names no relation in ``source`` spelling (an
    unknown name, a column, a ``to_attr``), ends on a model-less relation (a
    ``GenericForeignKey``), or is a hidden reverse relation without an
    accessor; a caller compares such a path as written.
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

    Django's own answer: membership of ``Options.concrete_fields`` of the model that holds the
    field (``field.model``: the declaring parent for a field a multi-table child or a proxy
    inherits). That list is the forward fields carrying a database column, so it holds no
    many-to-many field on any supported Django (``Field.concrete`` alone differs: Django 5.2
    reports a forward ``ManyToManyField`` concrete, 6.0 does not), no reverse descriptor, no
    ``GenericRelation`` / ``GenericForeignKey`` and no column-less forward ``ForeignObject``;
    a forward ``ForeignKey`` / ``OneToOneField`` (its ``<name>_id`` column) is in it.
    """
    return is_concrete_field(field) and field in field.model._meta.concrete_fields


# The attribute a ``GeneratedField`` files its computed column under, and the lock its
# filing holds; see ``generated_column``.
_GENERATED_COLUMN_ATTR = "_dsf_generated_column"
_GENERATED_COLUMN_LOCK = threading.Lock()


def generated_column(field: object) -> ConcreteField | None:
    """Return the column a ``GeneratedField`` computes, or ``None`` for any other field.

    The column is a clone of the field's ``output_field`` bound the way Django binds a
    real column, the idiom ``GeneratedField.check`` uses to validate the output (an
    ``output_field.clone()`` given the generated field's model): the generated field's
    model, ``db_column`` and name (``Field.set_attributes_from_name``, so ``attname`` and
    ``column`` are the generated field's own, and an ``ArrayField`` output binds its
    ``base_field`` with it), and the facts Django reads off the outer field, never the
    output: ``choices``, ``blank`` (forced ``True``), ``help_text``. Its ``null`` is either
    flag: the schema editor emits the generated clause in place of ``NULL`` / ``NOT
    NULL``, so the database enforces neither, and either one is the consumer saying the
    expression can be null. ``empty_strings_allowed`` stays the output class's.

    The column answers classification reads only (its class, nullability, choices, its
    codec): it is not in ``Options.concrete_fields`` and is never handed to a query, an
    ordering or a projection, which name the generated field by its path, nor asked for a
    lookup: its registry is its class's alone, while Django's query resolves the generated
    column's lookups on the ``output_field`` instance (``lookup_registry``), where a project
    may register its own (``Field.register_lookup`` on an instance). A lookup is read off
    that registry, and a walk starts from the generated field's own column
    (``lookup_operand``; ``generated_column_source`` reads the field back from the clone).
    One column is filed per field, on the field itself (under a lock, so a concurrent first
    read files no second one), and every caller gets the one filed, so an identity test
    between two reads of it holds; the column lives exactly as long as its field, so a
    discarded model (a test's isolated app) is collected with it. A column filed for
    another model (a copy Django's abstract inheritance takes of a field already read) is
    filed again.
    Type output conversion reads it through ``types/converters.py::generated_output_field``;
    filter resolution reads it directly, then checks the same output policy in the
    declaring FilterSet's context before input dispatch. The identity codec reads it
    through ``stored_value_link``.
    """
    if not isinstance(field, models.GeneratedField):
        return None
    filed = _filed_generated_column(field)
    if filed is not None:
        return filed
    with _GENERATED_COLUMN_LOCK:
        filed = _filed_generated_column(field)
        if filed is None:
            filed = _computed_column(field)
            setattr(field, _GENERATED_COLUMN_ATTR, filed)
        return filed


def _filed_generated_column(field: models.GeneratedField) -> ConcreteField | None:
    """Return the column ``generated_column`` filed on ``field`` for its own model, or ``None``."""
    filed = read_attr(field, _GENERATED_COLUMN_ATTR, None)
    if is_concrete_field(filed) and filed.model is field.model:
        return filed
    return None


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

    The inverse of ``generated_column`` for a bound column: the field its model names by
    the column's name, when ``generated_column`` files ``column`` for it. A filter's
    path resolves to the clone, so its lookups are read through this field
    (``lookup_registry``, ``lookup_operand``), never through the clone, whose registry is
    its class's alone. An unbound transform output has no model or column name and
    answers ``None``; it cannot be a clone filed on a model field.
    """
    model = getattr(column, "model", None)
    name = getattr(column, "name", None)
    if not is_model_class(model) or not isinstance(name, str):
        return None
    try:
        field = model._meta.get_field(name)
    except (AttributeError, FieldDoesNotExist):
        return None
    if isinstance(field, models.GeneratedField) and generated_column(field) is column:
        return field
    return None


def is_row_key_column(column: ConcreteField) -> bool:
    """Return whether a write to ``column`` lands on the primary key of the table holding it.

    The key itself (``primary_key``: an auto key, a ``OneToOneField(primary_key=True)``, a
    multi-table child's parent link, the key a child inherits from its parent, and the
    ``CompositePrimaryKey`` field a ``pk`` alias resolves to) or a member of it (``Options.pk_fields``
    of the declaring model: each column of a ``CompositePrimaryKey``). A composite member's own
    ``primary_key`` flag is ``False``, so the flag alone cannot answer this; Django's own unique
    check reads the same membership (``Model._perform_unique_checks``).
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
    if introspection.mro_attr(model, "_meta", None) is None:
        return ()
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
    constructor kwarg (create), so every spelling Django accepts there names the field written:
    the field's name, a forward relation's ``attname`` (``Options.get_field`` answers to both),
    and ``pk``, the primary-key alias every model answers to (``Model.pk`` reads and writes
    ``_meta.pk``, the parent link under multi-table inheritance). A source naming no concrete
    field (a serializer-only key a custom ``create()`` reads, a reverse accessor) writes
    nothing on the model and yields ``None``.
    """
    try:
        field = _resolve_segment_field(model, source)
    except FieldDoesNotExist:
        return None
    # A reverse relation (``ForeignObjectRel``) is no attribute DRF writes.
    return field if isinstance(field, models.Field) else None

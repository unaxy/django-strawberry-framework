"""Parent/child join-condition taxonomy for nested-connection fetch planning.

The classifier owns the join metadata for window partitions, child projections
and correlated fetches. The topology follows graph-node's join-condition
taxonomy (RFC-0001 "types A-D", derived or stored, scalar or list). Reverse FK,
reverse O2O, M2M and generic relations are window candidates. A single-valued
forward relation contributes projection metadata.

======================  =====================  ==========================
Django relation          graph-node analog      join shape
======================  =====================  ==========================
reverse ``ForeignKey``   B (child stores one    ``DIRECT_FK`` - the child
(``reverse_many_to_one``) parent id)            table carries the parent id
reverse ``OneToOne``     B, scalar cardinality  ``DIRECT_FK``
forward ``M2M`` /        A (child derives a     ``THROUGH_TABLE`` - the
reverse ``M2M``          parent-id list)        join table owns the attach
forward FK / O2O         D (parent stores the   ``UNSUPPORTED`` - single-
(``forward_single``)     child id)              valued; nothing to window
``GenericRelation``      B (child stores a      ``DIRECT_FK`` - the child
(``generic``)            parent id + a morph    ``object_id`` column carries
                         content type)          the parent id; the content
                                                type is a constant WHERE.
                                                Without an FK link, lateral
                                                delegates to the window.
======================  =====================  ==========================

``classify_relation_join`` returns the ORM partition expression, the related-row
projection entries and any link fields needed to correlate a child query.
Projection writers use ``prefetch_attach_columns`` for the complete tuple.
Django's through-table lookup supplies its own M2M attach values.

The nested planner classifies the raw Django relation. The ordinary projection writer can
classify a ``FieldMeta`` snapshot. It can read the stamped carrier and target
attnames or project the related pk for M2M. The M2M window path and through
links require the raw relation. Optional partition and link metadata can
be absent. Recognized shapes can still require related-model metadata.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_str,
    is_tuple,
    optional_instance,
    read_attr,
    require,
)
from django_strawberry_framework.utils.relations import (
    RelationKind,
    is_single_column_foreign_key,
    m2m_through_link_fields,
    relation_kind,
    relation_link,
)

if TYPE_CHECKING:
    from django_strawberry_framework.utils.typing import ForeignKeyField, ModelField

    from .field_meta import FieldMeta


class LateralJoinShape(enum.Enum):
    """How a lateral (or correlated) child subquery would join to one parent."""

    DIRECT_FK = "direct_fk"
    THROUGH_TABLE = "through_table"
    UNSUPPORTED = "unsupported"


# Candidate kinds for windowed prefetch. Each also needs a resolved partition.
WINDOWABLE_RELATION_KINDS: frozenset[RelationKind] = frozenset(
    {
        "many",
        "reverse_many_to_one",
        "reverse_one_to_one",
        "generic",
    },
)


@dataclass(frozen=True)
class RelationJoinDescriptor:
    """Describe the resolved metadata for one relation join.

    ``partition_expr`` is the ORM name or path supplied to the window's
    ``PARTITION BY``. ``parent_join_columns`` contains the related-row projection
    entries: carrier attnames for a reverse link, the related pk for M2M,
    target attnames for a forward link, or the object-ID attname for a
    generic relation. It is empty when no entries resolve.

    The correlated strategies use the resolved ``parent_link_field`` and,
    for ``THROUGH_TABLE``, ``through_child_field``. For ``DIRECT_FK``, a resolved
    link is the child-side FK accepted by ``utils/relations.py::is_single_column_foreign_key``.
    A reverse ``ForeignObject`` with one carrier can window on that carrier.
    It has no eligible correlated link. Multiple carriers leave the
    nested connection to per-parent resolution.

    For a ``GenericRelation``, ``content_type_column`` is the child attname
    paired with the object ID in Django's attach key. Django constrains
    the content type at fetch time. When both columns belong to the child
    table, the index advisory can use the content-type prefix before the
    object-ID column.
    """

    kind: RelationKind
    windowable: bool
    partition_expr: str | None
    parent_join_columns: tuple[str, ...]
    lateral_shape: LateralJoinShape
    parent_link_field: ForeignKeyField | None = None
    through_child_field: ForeignKeyField | None = None
    content_type_column: str | None = None

    @property
    def prefetch_attach_columns(self) -> tuple[str, ...]:
        """Return the related-row attnames a prefetch projection must include.

        Include each compound link component and both values of a generic
        attach key, in object-ID then content-type order. An M2M contributes
        the related pk. Django supplies the M2M attach values from the
        through table. Return an empty tuple when there are no entries.
        """
        if self.content_type_column is None:
            return self.parent_join_columns
        return (*self.parent_join_columns, self.content_type_column)


def _partition_expr(field: object) -> str | None:
    """Return the ORM path for the parent's M2M window partition.

    Strawberry-Django's ``_get_hints_from_django_relation`` selects the name
    used by ``_optimize_prefetch_queryset`` (spec-033 Decision 4). A reverse
    M2M uses the child's forward M2M field name. A forward M2M uses the
    target's reverse query name, which can differ from its accessor.
    """
    remote_field = read_attr(field, "remote_field", None)
    return optional_instance(
        read_attr(remote_field, "attname", None) or read_attr(remote_field, "name", None),
        str,
    )


def _precomputed_attnames(field: object, slot: str) -> tuple[str, ...]:
    """Return the ``FieldMeta`` link slot stamped from ``relation_link``; ``()`` if absent or malformed."""
    precomputed = read_attr(field, slot, None)
    if is_tuple(precomputed):
        attnames = tuple(attname for attname in precomputed if isinstance(attname, str))
        if len(attnames) == len(precomputed):
            return attnames
    return ()


def _carrier_attnames(field: object) -> tuple[str, ...]:
    """Return the child columns carrying the parent key of a reverse FK / reverse O2O link.

    A raw rel descriptor answers through ``utils/relations.py::relation_link``
    (``("shelf_id",)`` for a reverse ``ForeignKey``, one entry per
    ``from_fields`` member for a reverse ``ForeignObject``); a ``FieldMeta``
    answers from its ``link_carrier_attnames`` slot, which its builder fills
    from the same reader. ``()`` when neither resolves.
    """
    carriers = relation_link(field).carrier_attnames
    if carriers:
        return carriers
    return _precomputed_attnames(field, "link_carrier_attnames")


def _forward_join_columns(field: object) -> tuple[str, ...]:
    """Return the related-model columns a forward single-valued relation's link targets.

    Django's prefetch attach for a forward relation keys each related row by
    these columns (the target pk, a ``to_field``, every ``to_fields`` member of
    a ``ForeignObject``), so a prefetched related queryset must load them all. A
    raw field answers through ``utils/relations.py::relation_link``; a
    ``FieldMeta`` from its ``link_target_attnames`` slot, which its builder fills
    from the same reader. ``()`` when neither resolves.
    """
    targets = relation_link(field).target_attnames
    if targets:
        return targets
    return _precomputed_attnames(field, "link_target_attnames")


def _generic_child_attname(field: object, name_attr: str) -> str:
    """Resolve a GenericRelation's named child field to its ORM attname.

    The relation must name both the object-ID field and the content-type
    FK. Django's ``Options.get_field`` resolves each declared name on the
    related model.
    """
    related_model = read_attr(field, "related_model")
    child_field_name = read_attr(field, name_attr)
    child = call_method(read_attr(related_model, "_meta"), "get_field", child_field_name)
    return require(read_attr(child, "attname"), is_str)


def classify_relation_join(field: ModelField | FieldMeta) -> RelationJoinDescriptor:
    """Describe one Django relation field or optimizer field snapshot.

    The reads use model metadata and perform no queries. Unsupported kinds
    and candidate relations without a single resolved partition return
    ``windowable=False`` with no partition. The planner leaves those
    relations to per-parent resolution. Recognized kinds still require
    their model metadata, including the related pk for M2M and both named
    child fields for a generic relation.
    """
    kind = relation_kind(field)
    is_m2m = kind == "many"
    windowable = kind in WINDOWABLE_RELATION_KINDS
    parent_link_field = None
    through_child_field = None
    content_type_column = None
    partition: str | None = None
    if kind == "generic":
        # The object ID partitions the window. Django's generic manager
        # constrains the content type at fetch time on the effective alias and
        # reads both values to attach each row. Without a resolved FK link,
        # lateral delegates this direct join to the windowed strategy.
        partition = _generic_child_attname(field, "object_id_field_name")
        parent_join_columns = (partition,)
        content_type_column = _generic_child_attname(field, "content_type_field_name")
        lateral_shape = LateralJoinShape.DIRECT_FK
    elif is_m2m:
        partition = _partition_expr(field)
        # Django keys the attach on the through table's source columns
        # (``ManyRelatedManager.get_prefetch_querysets``); the related row adds only its pk.
        pk = read_attr(read_attr(read_attr(field, "related_model"), "_meta"), "pk")
        parent_join_columns = (require(read_attr(pk, "attname"), is_str),)
        lateral_shape = LateralJoinShape.THROUGH_TABLE
        parent_link_field, through_child_field = m2m_through_link_fields(field)
    elif windowable:
        # Reverse FK / reverse O2O: the child rows carry the parent key in the
        # link's carrier columns. One carrier partitions the window; a
        # multi-column ``ForeignObject`` has no single partition expression, so
        # it stays unwindowable (spec-033 Decision 4: an underivable partition
        # leaves the relation unplanned for per-parent resolution) while its
        # list prefetch still attaches on every carrier.
        parent_join_columns = _carrier_attnames(field)
        if len(parent_join_columns) == 1:
            partition = parent_join_columns[0]
        lateral_shape = LateralJoinShape.DIRECT_FK
        # The child-side link (a reverse rel descriptor's ``.field``), kept only
        # when it is one column the correlated strategies can join and cast on.
        link = read_attr(field, "field", None)
        if is_single_column_foreign_key(link):
            parent_link_field = link
    else:
        parent_join_columns = _forward_join_columns(field)
        lateral_shape = LateralJoinShape.UNSUPPORTED
    return RelationJoinDescriptor(
        kind=kind,
        windowable=windowable and partition is not None,
        partition_expr=partition,
        parent_join_columns=parent_join_columns,
        lateral_shape=lateral_shape,
        parent_link_field=parent_link_field,
        through_child_field=through_child_field,
        content_type_column=content_type_column,
    )

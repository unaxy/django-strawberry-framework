"""``FieldMeta`` - precomputed Django field metadata for the optimizer walker.

A ``DjangoType`` builds its canonical ``DjangoTypeDefinition.field_map``
at class creation. Consumers reuse its snapshots when a registered
definition supplies them. For an unregistered model, the walker builds
the same snapshot shape from Django descriptors. Callers read attributes
absent from the snapshot, such as the forward M2M reverse query name,
from the Django descriptor that owns them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from django_strawberry_framework.utils._narrowing import (
    optional_instance,
    read_attr,
)
from django_strawberry_framework.utils.relations import (
    RelationLink,
    instance_accessor,
    is_many_side_relation_kind,
    is_row_key_column,
    is_source_carried_relation_kind,
    relation_bool,
    relation_kind,
    relation_link,
    relation_name,
)

if TYPE_CHECKING:
    from django.db import models

    from django_strawberry_framework.utils.relations import RelationKind
    from django_strawberry_framework.utils.typing import ModelField


@dataclass(frozen=True, slots=True)
class FieldMeta:
    """Lightweight snapshot of a Django field's optimizer-relevant attributes.

    Attributes:
        name: The Django field's ``name`` as declared, in any letter case; the
            key of ``DjangoTypeDefinition.field_map``.
        is_relation: Whether the field is a relation.
        many_to_many: ``True`` for M2M fields.
        one_to_many: Django's flag for reverse FK and forward
            ``GenericRelation`` descriptors.
        one_to_one: ``True`` for OneToOne fields (forward or reverse).
        nullable: ``False`` for many-side relations, including forward
            ``GenericRelation``. ``True`` for reverse one-to-one, where the
            related row may be absent. Other fields, including scalars,
            follow Django's ``null`` flag and default to ``False`` when the
            descriptor omits it. Schema finalization and consumer annotations
            determine the published GraphQL shape.
        related_model: The target model class for relations, or ``None``.
        attname: Django's Python attribute for a stored value, such as
            ``category_id`` for a foreign key or ``title`` for a scalar.
            A non-concrete or many-to-many relation leaves it unset.
            The FK-id stub uses it to check and read the instance attribute.
        target_pk_name: The related model's primary-key field name,
            including a composite key field's name, or ``None`` for an
            unresolved target.
        fk_id_elision_eligible: Whether a forward single relation can
            satisfy an id-only child selection from the source row's
            local FK column without loading the related object. This is
            false for many-side relations, reverse relations, non-PK
            ``to_field`` relations, unresolved targets, and composite
            primary keys.
        link_carrier_attnames: Django attribute names of the link carriers.
            For a forward single relation or reverse ``GenericRel``, the source
            row carries them. A one-column ``ForeignObject`` can carry
            ``("p_id",)`` even though the raw descriptor's ``attname`` is the
            relation name. For a reverse FK or reverse one-to-one, the
            related row carries them, one per link field. Other shapes
            store ``()`` here.
        link_target_attnames: Django attribute names of the columns those
            carriers reference, in link order. For a forward single relation
            or reverse ``GenericRel``, they belong to the related row.
            For a reverse FK or reverse one-to-one, they belong to the source
            row. A multi-column ``ForeignObject`` retains all link targets
            here even though Django's ``target_field`` has no single target.
        source_target_attnames: When a link targets the source row, the
            Django attribute names of the non-primary-key columns it targets.
            This covers reverse FK, reverse one-to-one, M2M through its
            source-side FK in either direction, and forward ``GenericRelation``.
            Primary-key columns are already loaded. Source-carried links
            and links targeting only the source key store ``()`` here.
        auto_created: Django's auto-created flag. ``True`` for reverse
            descriptors and concrete MTI parent links.
        accessor_name: The attribute name relation rows are reached
            through on a model INSTANCE
            (``django_strawberry_framework/utils/relations.py::instance_accessor``).
            Diverges from ``name`` (the query name) for a reverse relation
            declared without ``related_name`` (query name ``"book"`` vs
            accessor ``"book_set"``) or with a ``related_query_name`` that
            differs from it; the optimizer's prefetch lookups and the
            strictness cache probes consume this slot because
            ``FieldMeta`` carries no ``get_accessor_name`` to ask live.
            ``None`` only on hand-built instances; ``from_django_field`` always
            populates it.
        concrete: Whether the field stores a column on the source model.
            Distinguishes a concrete auto-created MTI parent link from a
            non-concrete reverse ``OneToOneRel`` when this snapshot is
            reclassified by ``relation_kind``.
        content_type_field_name: For a ``contenttypes`` ``GenericRelation``,
            the name of the child model's content-type FK
            (``getattr(field, "content_type_field_name", None)``); ``None``
            for every other field shape. Populated so ``relation_kind`` sees
            the same ``"generic"`` classification whether it is handed the raw
            ``GenericRelation`` or this ``FieldMeta`` snapshot of it (the
            duck-typed detector reads non-``None`` slots, not ``hasattr``).
        object_id_field_name: For a ``GenericRelation``, the name of the child
            model's object-id column (``getattr(field, "object_id_field_name",
            None)``); ``None`` otherwise. The optimizer partitions the
            windowed prefetch by this column's attname.

    """

    name: str
    is_relation: bool = False
    many_to_many: bool = False
    one_to_many: bool = False
    one_to_one: bool = False
    nullable: bool = False
    related_model: type[models.Model] | None = None
    attname: str | None = None
    target_pk_name: str | None = None
    fk_id_elision_eligible: bool = False
    link_carrier_attnames: tuple[str, ...] = ()
    link_target_attnames: tuple[str, ...] = ()
    source_target_attnames: tuple[str, ...] = ()
    auto_created: bool = False
    accessor_name: str | None = None
    concrete: bool = False
    content_type_field_name: str | None = None
    object_id_field_name: str | None = None

    @property
    def relation_kind(self) -> RelationKind:
        """Classify this relation for optimizer traversal."""
        return relation_kind(self)

    @property
    def is_many_side(self) -> bool:
        """Return whether this relation has many-side cardinality."""
        return is_many_side_relation_kind(self.relation_kind)

    @property
    def source_link_attnames(self) -> tuple[str, ...]:
        """Return source-row attribute names the walker keeps in the projection.

        Joins, prefetch attachment and per-row traversal can read these links.
        Source-carried relations use their carrier columns. Other relations
        use the non-primary-key columns the link targets on the source row.
        An empty tuple means the relation needs no extra source columns.
        """
        if is_source_carried_relation_kind(self.relation_kind):
            return self.link_carrier_attnames
        return self.source_target_attnames

    @classmethod
    def from_django_field(cls, field: ModelField) -> FieldMeta:
        """Build a ``FieldMeta`` from a Django field descriptor.

        Read the guaranteed ``field.is_relation`` and ``field.name`` attributes
        before deriving relation metadata. Relation-shape reads use defaults
        where attributes vary across Django field descriptors. Nullability follows
        relation cardinality, and the same field supplies link columns, the instance
        accessor, and FK-id elision metadata.
        """
        is_relation = bool(field.is_relation)
        field_name = field.name
        kind = relation_kind(field)
        link = relation_link(field) if is_relation else RelationLink()
        # A source-carried link's target column (a forward relation's, a reverse
        # ``GenericRel``'s related pk) comes from the link itself: Django's
        # single-target ``target_field`` accessor raises on a multi-column
        # ``ForeignObject``, which has no single target column (``None`` here).
        # Other shapes use Django's ``target_field`` where available.
        target_field: object
        if is_source_carried_relation_kind(kind) and link.targets:
            target_field = link.targets[0] if len(link.targets) == 1 else None
        else:
            target_field = read_attr(field, "target_field", None)
        # Trusted, not checked: a Django relation's ``related_model`` is a model class,
        # or ``None`` for a relation with no single target model.
        related_model = cast("type[models.Model] | None", read_attr(field, "related_model", None))
        target_pk_name = _target_pk_name(related_model)
        target_field_name = optional_instance(read_attr(target_field, "name", None), str)
        is_m2m = relation_bool(field, "many_to_many")
        is_o2m = relation_bool(field, "one_to_many")
        is_o2o = relation_bool(field, "one_to_one")
        attname = optional_instance(read_attr(field, "attname", None), str)
        auto_created = relation_bool(field, "auto_created")
        concrete = relation_bool(field, "concrete")
        # Django stamps ``attname`` with the RELATION NAME on fields that store
        # no column of their own. Django 6.1 does that while carrying
        # ``concrete = False`` (forward ``ManyToManyField``, ``GenericRelation``,
        # ``GenericForeignKey`` via ``set_attributes_from_name``). Django 5.2
        # reports the same forward M2M as ``concrete = True`` with
        # ``attname == name``, so ``concrete is False`` alone misses the floor.
        # Keep stored instance attributes for FK-id reads. The walker
        # projects the link columns through ``source_link_attnames``.
        if is_relation and (getattr(field, "concrete", None) is False or is_m2m):
            attname = None
        content_type_field_name = relation_name(field, "content_type_field_name")
        object_id_field_name = relation_name(field, "object_id_field_name")

        # Cardinality-gated nullable rule - see ``nullable`` field docstring above for the full rationale.
        if is_many_side_relation_kind(kind):
            nullable = False
        elif kind == "reverse_one_to_one":
            nullable = True
        else:
            nullable = relation_bool(field, "null")

        # A source-carried relation's carriers (a forward single relation's, a
        # reverse ``GenericRel``'s ``object_id``) sit on the source row; every other
        # link (reverse FK / one-to-one, M2M through its through table's source
        # FK, ``GenericRelation``) targets the source row instead. Every ``.only()``
        # projection loads the primary key, so only the other target columns need
        # projecting.
        link_carrier_attnames: tuple[str, ...] = ()
        link_target_attnames: tuple[str, ...] = ()
        source_target_attnames: tuple[str, ...] = ()
        source_carried = is_source_carried_relation_kind(kind)
        if source_carried or kind in ("reverse_many_to_one", "reverse_one_to_one"):
            link_carrier_attnames = link.carrier_attnames
            link_target_attnames = link.target_attnames
        if not source_carried:
            source_target_attnames = tuple(
                target.attname for target in link.targets if not is_row_key_column(target)
            )

        accessor_name = instance_accessor(field)

        return cls(
            name=field_name,
            is_relation=is_relation,
            many_to_many=is_m2m,
            one_to_many=is_o2m,
            one_to_one=is_o2o,
            nullable=nullable,
            related_model=related_model,
            attname=attname,
            target_pk_name=target_pk_name,
            fk_id_elision_eligible=(
                attname is not None
                and related_model is not None
                and target_pk_name is not None
                and target_field_name == target_pk_name
                and kind == "forward_single"
                # A composite target pk is a tuple the single-column ``attname`` cannot
                # match, so elision fails closed for it.
                and not related_model._meta.is_composite_pk
            ),
            link_carrier_attnames=link_carrier_attnames,
            link_target_attnames=link_target_attnames,
            source_target_attnames=source_target_attnames,
            auto_created=auto_created,
            accessor_name=accessor_name,
            concrete=concrete,
            content_type_field_name=content_type_field_name,
            object_id_field_name=object_id_field_name,
        )


def _target_pk_name(model: type[models.Model] | None) -> str | None:
    """Return the model's primary-key field name, including a composite key.

    An unresolved target returns ``None``.
    """
    if model is None:
        return None
    return model._meta.pk.name

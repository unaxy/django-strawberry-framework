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
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, cast

from django.db import models

from django_strawberry_framework.optimizer.predicates import _enforces_reference
from django_strawberry_framework.utils._narrowing import (
    is_concrete_field,
    optional_instance,
    read_attr,
    require,
)
from django_strawberry_framework.utils.relations import (
    RelationLink,
    holds_row_primary_key,
    instance_accessor,
    is_many_side_relation_kind,
    is_model_class,
    is_source_carried_relation_kind,
    relation_bool,
    relation_kind,
    relation_link,
    relation_name,
)

if TYPE_CHECKING:
    from django_strawberry_framework.utils.relations import RelationKind
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField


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
            ``to_field`` relations, unresolved targets, composite primary
            keys, and keys the database does not enforce
            (``optimizer/predicates.py::_enforces_reference``), whose stored
            value may name no row.
        link_carrier_attnames: Django attribute names of the link carriers
            the source row holds, for a forward single relation or reverse
            ``GenericRel``. A one-column ``ForeignObject`` can carry
            ``("p_id",)`` even though the raw descriptor's ``attname`` is the
            relation name, and a ``GenericForeignKey`` carries its content-type
            key and object-id columns. Other shapes store ``()`` here.
        source_target_attnames: When a link targets the source row, the
            Django attribute names of the columns it targets that the row does
            not load as its own key. This covers reverse FK, reverse one-to-one,
            M2M through its source-side FK in either direction, and forward
            ``GenericRelation``. The key of a parent the row reaches through a
            parent link that is no key of the model holding it (a multi-table
            child's second parent, for the child and its own children) is listed.
            Source-carried links and links targeting only the source key store
            ``()`` here.
        joinable: ``False`` for a relation naming no target model (a ``GenericForeignKey``),
            for a reverse one-to-one whose JOIN Django does not answer with the related
            row's own columns (``_joins_own_columns``), and for the parent link of a
            multi-table child, which ``select_related`` never follows.
        prefetchable: ``False`` for a relation Django's prefetch matches by another
            key than its link's (``_loads_as_key``). Its rows are read per parent.
        auto_created: Django's auto-created flag. ``True`` for reverse
            descriptors and concrete MTI parent links.
        accessor_name: The attribute name relation rows are reached
            through on a model INSTANCE
            (``django_strawberry_framework/utils/relations.py::instance_accessor``).
            Diverges from ``name`` (the query name) for a reverse FK or M2M
            declared without ``related_name`` (query name ``"book"`` vs
            accessor ``"book_set"``) or a reverse relation with a
            ``related_query_name`` that differs from it; the optimizer's
            prefetch lookups and the strictness cache probes consume this slot
            because ``FieldMeta`` carries no ``get_accessor_name`` to ask live.
            ``None`` only on hand-built instances; ``from_django_field`` always
            populates it.
        concrete: Django's flag of that name, which Django 5.2 also sets on
            a forward M2M that stores no column. Distinguishes an auto-created
            MTI parent link from a reverse ``OneToOneRel`` when this snapshot
            is classified by ``relation_kind``.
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
        link_table: The table Django's prefetch reads a many-to-many row's
            parent from, by its bare name; ``None`` for every other relation.
        relation_kind: The kind the slots above classify as
            (``django_strawberry_framework/utils/relations.py::relation_kind``),
            computed at construction because the walker reads it several times
            per relation; ``dataclasses.replace`` classifies the replacement.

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
    source_target_attnames: tuple[str, ...] = ()
    joinable: bool = True
    prefetchable: bool = True
    auto_created: bool = False
    accessor_name: str | None = None
    concrete: bool = False
    content_type_field_name: str | None = None
    object_id_field_name: str | None = None
    link_table: str | None = None
    relation_kind: RelationKind = dataclass_field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Store the kind the constructor's flags classify as."""
        object.__setattr__(self, "relation_kind", relation_kind(self))

    @property
    def is_many_side(self) -> bool:
        """Return whether this relation has many-side cardinality."""
        return is_many_side_relation_kind(self.relation_kind)

    @property
    def source_link_attnames(self) -> tuple[str, ...]:
        """Return source-row attribute names the walker keeps in the projection.

        Joins, prefetch attachment and per-row traversal can read these links.
        Source-carried relations use their carrier columns. Other relations
        use ``source_target_attnames``.
        An empty tuple means the relation needs no extra source columns.
        """
        if is_source_carried_relation_kind(self.relation_kind):
            return self.link_carrier_attnames
        return self.source_target_attnames

    @classmethod
    def from_django_field(
        cls,
        field: ModelField,
        model: type[models.Model] | None = None,
    ) -> FieldMeta:
        """Build a ``FieldMeta`` from a Django field descriptor.

        Read the guaranteed ``field.is_relation`` and ``field.name`` attributes
        before deriving relation metadata. Relation-shape reads use defaults
        where attributes vary across Django field descriptors. Nullability follows
        relation cardinality, and the same field supplies link columns, the instance
        accessor, and FK-id elision metadata. ``model`` is the model whose rows the
        relation is read from, which for an inherited relation is the child; omitted,
        the rows are those of ``field.model``.
        """
        is_relation = bool(field.is_relation)
        kind = relation_kind(field)
        link = relation_link(field) if is_relation else RelationLink()
        # Trusted, not checked: a Django relation's ``related_model`` is a model class,
        # or ``None`` for a relation with no single target model.
        related_model = cast("type[models.Model] | None", read_attr(field, "related_model", None))
        is_m2m = relation_bool(field, "many_to_many")
        attname = optional_instance(read_attr(field, "attname", None), str)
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

        # Cardinality-gated nullable rule - see ``nullable`` field docstring above for the full rationale.
        nullable = not is_many_side_relation_kind(kind) and (
            kind == "reverse_one_to_one" or relation_bool(field, "null")
        )

        # A source-carried relation's carriers (a forward single relation's, a
        # ``GenericForeignKey``'s content-type and object-id columns, a reverse
        # ``GenericRel``'s ``object_id``) sit on the source row; every other
        # link (reverse FK / one-to-one, M2M through its through table's source
        # FK, ``GenericRelation``) targets the source row instead. Every ``.only()``
        # projection loads the row's own key, so only the other target columns need
        # projecting.
        source_carried = is_source_carried_relation_kind(kind)
        # The key columns Django reads the row's own key for, though they hold another.
        misread = [
            column
            for column in (link.carriers if source_carried else link.targets)
            if column.primary_key
            and _loads_as_key(column, model or field.model)
            and not holds_row_primary_key(column, model or field.model)
        ]

        return cls(
            name=field.name,
            is_relation=is_relation,
            many_to_many=is_m2m,
            one_to_many=relation_bool(field, "one_to_many"),
            one_to_one=relation_bool(field, "one_to_one"),
            nullable=nullable,
            related_model=related_model,
            attname=attname,
            target_pk_name=related_model._meta.pk.name if related_model is not None else None,
            link_table=link.carriers[0].model._meta.db_table if is_m2m and link.carriers else None,
            fk_id_elision_eligible=(
                attname is not None
                and related_model is not None
                and link.targets == (related_model._meta.pk,)
                and kind == "forward_single"
                # A composite target pk is a tuple the single-column ``attname`` cannot
                # match, so elision fails closed for it.
                and not related_model._meta.is_composite_pk
                # A key the database does not enforce may name no row, which the join
                # answers as absent and a stub would answer with the stored value.
                and _enforces_reference(field)
            ),
            link_carrier_attnames=(
                (link.carrier_attnames or _generic_key_attnames(field, model))
                if source_carried
                else ()
            ),
            source_target_attnames=tuple(
                target.attname
                for target in (() if source_carried else link.targets)
                if target in misread or not _loads_as_key(target, model or field.model)
            ),
            joinable=related_model is not None
            and (
                _joins_own_columns(link, related_model, model or field.model)
                if kind == "reverse_one_to_one"
                else not relation_bool(field, "one_to_one")
                or field.name not in _parent_links(field.model)
            ),
            # Django reads a many-to-many link's columns by name, and a generic relation's
            # rows by the row's own key whichever model declares it.
            prefetchable=is_m2m or kind == "generic" or not misread,
            auto_created=relation_bool(field, "auto_created"),
            accessor_name=instance_accessor(field),
            concrete=relation_bool(field, "concrete"),
            content_type_field_name=relation_name(field, "content_type_field_name"),
            object_id_field_name=relation_name(field, "object_id_field_name"),
        )


def _generic_key_attnames(field: object, model: type[models.Model] | None) -> tuple[str, ...]:
    """Return the source-row columns a ``GenericForeignKey`` is read through, else ``()``.

    A ``GenericForeignKey`` (duck-typed by its ``ct_field`` / ``fk_field`` names, as
    everywhere in the package) carries no column pairs (``utils/relations.py::relation_link``),
    yet Django reads two columns off each source row to fetch or prefetch it: its content-type
    key, by that key field's attname, and its object-id column, which ``fk_field`` names.
    """
    ct_field = read_attr(field, "ct_field", None)
    fk_field = read_attr(field, "fk_field", None)
    if not (isinstance(ct_field, str) and isinstance(fk_field, str)):
        return ()
    owner = require(model or read_attr(field, "model", None), is_model_class)
    return (require(owner._meta.get_field(ct_field), is_concrete_field).attname, fk_field)


def _joins_own_columns(
    link: RelationLink,
    related: type[models.Model],
    row: type[models.Model],
) -> bool:
    """Return whether Django's JOIN of a reverse one-to-one answers the related row's own columns.

    ``select_related`` never reads a column ``related`` inherits from a model ``row`` also is or
    inherits from (``SQLCompiler.get_default_columns``). It copies those columns off the source row
    when ``related`` is a subclass of ``row`` (``SQLCompiler.get_related_selections``), which is right
    along the parent link, where both rows are one object, and another object's values along any other
    one-to-one. For any other ``related`` it leaves them deferred, one query per row.
    """
    if not any(issubclass(row, parent) for parent in related._meta.all_parents):
        return True
    return issubclass(related, row) and link.carriers[0].name in _parent_links(related)


def _parent_links(model: type[models.Model]) -> set[str]:
    """Name the links Django reads ``model``'s parents by: a field flagged ``parent_link`` may be none.

    Names, since ``parents`` can hold an abstract base's own copy of a field.
    """
    return {field.name for field in model._meta.parents.values() if field is not None}


def _loads_as_key(column: ConcreteField, model: type[models.Model]) -> bool:
    """Return whether Django reads link ``column`` off a ``model`` row as the row's own key.

    ``ForeignObject.get_instance_value_for_fields`` does for each column of that key, and for
    another primary-key column when the first parent link towards its model is a key, whatever
    the links behind it are: off a row of ``Grand(Multi)``, ``Multi(Place, Other)``, it answers
    ``Place``'s key for ``Other``'s. It is asked with a row whose every column holds its own name.
    """
    row = models.Model.__new__(model)
    vars(row).update((field.attname, field.attname) for field in model._meta.concrete_fields)
    read: tuple[object, ...] = models.ForeignObject.get_instance_value_for_fields(row, (column,))
    return column in model._meta.pk_fields or read != (column.attname,)

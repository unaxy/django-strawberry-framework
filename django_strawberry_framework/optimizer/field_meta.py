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
)

if TYPE_CHECKING:
    from django_strawberry_framework.utils.relations import RelationKind
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField


@dataclass(frozen=True, slots=True)
class FieldMeta:
    """Lightweight snapshot of a Django field's optimizer-relevant attributes.

    Attributes:
        name: Django's case-preserving field name, the key of
            ``DjangoTypeDefinition.field_map``. For a reverse relation this
            is the query name, which Django may derive.
        is_relation: Whether the field is a relation.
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
        target_pk_attname: The ``attname`` of the related model's primary key
            (``patron_id`` for a one-to-one key), or ``None`` for an
            unresolved target.
        fk_id_elision_eligible: Whether a forward single relation can
            satisfy an id-only child selection from the source row's
            local FK column without loading the related object. This is
            false for many-side relations, reverse relations, non-PK
            ``to_field`` relations, unresolved targets, composite primary
            keys, and keys the database does not enforce
            (``optimizer/predicates.py::_enforces_reference``), whose stored
            value may name no row.
        source_link_attnames: Django attribute names of the source-row columns the walker
            keeps loaded, since a join, a prefetch attachment or a per-row traversal reads
            them. A forward single relation and a reverse ``GenericRel`` list the link's
            carriers, which the source row holds: a one-column ``ForeignObject`` can carry
            ``("p_id",)`` even though the raw descriptor's ``attname`` is the relation name,
            and a ``GenericForeignKey`` carries its content-type key and object-id columns.
            Any other link targets the source row (reverse FK, reverse one-to-one, M2M
            through its source-side FK in either direction, forward ``GenericRelation``) and
            lists the columns it targets that the row does not load as its own key. The key
            of a parent the row reaches through a parent link that is no key of the model
            holding it (a multi-table child's second parent, for the child and its own
            children) is listed. Empty when the source key is enough.
        joinable: ``False`` for a relation naming no target model (a ``GenericForeignKey``),
            for a reverse one-to-one whose JOIN Django does not answer with the related
            row's own columns (``_joins_own_columns``), and for the parent link of a
            multi-table child, which ``select_related`` never follows.
        prefetchable: ``False`` for a relation Django's prefetch matches by another
            key than its link's (``_loads_as_key``). Its rows are read per parent.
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
        link_table: The table Django's prefetch reads a many-to-many row's
            parent from, by its bare name; ``None`` for every other relation.
        relation_kind: The kind ``utils/relations.py::relation_kind`` gives the Django
            field, stored because the walker reads it several times per relation.
        consumer_assigned: Whether the field is in the type's ``consumer_assigned_*_fields``: a
            relation the consumer's own resolver answers, or a column assigned a
            ``strawberry.field``. ``DjangoType.__init_subclass__`` decides it, not Django's
            field, so it is ``False`` for a model with no type.

    """

    name: str
    is_relation: bool = False
    one_to_one: bool = False
    nullable: bool = False
    related_model: type[models.Model] | None = None
    attname: str | None = None
    target_pk_attname: str | None = None
    fk_id_elision_eligible: bool = False
    source_link_attnames: tuple[str, ...] = ()
    joinable: bool = True
    prefetchable: bool = True
    accessor_name: str | None = None
    link_table: str | None = None
    relation_kind: RelationKind = "forward_single"
    consumer_assigned: bool = False

    @property
    def is_many_side(self) -> bool:
        """Whether this relation has many-side cardinality."""
        return is_many_side_relation_kind(self.relation_kind)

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

        # A source-carried relation's carriers (a forward single relation's, a
        # ``GenericForeignKey``'s content-type and object-id columns, a reverse
        # ``GenericRel``'s ``object_id``) sit on the source row; every other
        # link (reverse FK / one-to-one, M2M through its through table's source
        # FK, ``GenericRelation``) targets the source row instead. Every ``.only()``
        # projection loads the row's own key, so only the other target columns need
        # projecting.
        source_carried = is_source_carried_relation_kind(kind)
        columns = link.carriers if source_carried else link.targets
        # The key columns Django reads the row's own key for, though they hold another.
        misread = [
            column
            for column in columns
            if column.primary_key
            and _loads_as_key(column, model or field.model)
            and not holds_row_primary_key(column, model or field.model)
        ]

        return cls(
            name=field.name,
            is_relation=is_relation,
            one_to_one=relation_bool(field, "one_to_one"),
            # Django's own flag, which every reverse descriptor answers ``True``.
            nullable=relation_bool(field, "null") and not is_many_side_relation_kind(kind),
            related_model=related_model,
            attname=attname,
            target_pk_attname=related_model._meta.pk.attname
            if related_model is not None
            else None,
            link_table=link.carriers[0].model._meta.db_table if is_m2m and link.carriers else None,
            fk_id_elision_eligible=(
                related_model is not None
                and link.targets == (related_model._meta.pk,)
                # A composite target pk is a tuple the single-column ``attname`` cannot
                # match, so elision fails closed for it.
                and not related_model._meta.is_composite_pk
                # A key the database does not enforce may name no row, which the join
                # answers as absent and a stub would answer with the stored value.
                and _enforces_reference(field)
            ),
            source_link_attnames=tuple(
                column.attname
                for column in columns
                if source_carried
                or column in misread
                or not _loads_as_key(column, model or field.model)
            )
            or _generic_key_attnames(field, model),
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
            accessor_name=instance_accessor(field),
            relation_kind=kind,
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

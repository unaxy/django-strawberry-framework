"""FieldMeta tests for precomputed relation metadata used by optimizer planning.

``FieldMeta.from_django_field``, definition-backed field maps, and cached
walker metadata have no wire shape. Relation SQL on shipped types is
``examples/fakeshop/test_query/test_library_api.py``.
"""

import copy
from collections.abc import Iterable
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.glossary.models import GlossaryCategory, GlossaryTerm
from apps.library.models import (
    Book,
    Branch,
    Genre,
    LendingDesk,
    MembershipCard,
    OpenVenue,
    Patron,
    PatronProfile,
    RepairTicket,
    TaggedItem,
    Venue,
)
from apps.products.models import Category, Item
from django.db import connection, models
from django.test.utils import CaptureQueriesContext, isolate_apps

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.optimizer import field_meta
from django_strawberry_framework.optimizer.field_meta import FieldMeta
from django_strawberry_framework.optimizer.selections import PYTHON_NAME_ATTR
from django_strawberry_framework.optimizer.walker import _resolve_field_map, plan_optimizations
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import pickle_roundtrip
from tests._relation_fixtures import RpCompositeParent

from ._link_models import (
    LnkAnnex,
    LnkBooth,
    LnkBoth,
    LnkColumnChild,
    LnkGrand,
    LnkHall,
    LnkKiosk,
    LnkOwnKey,
    LnkOwnKeyChild,
    LnkPairChild,
    LnkParent,
    LnkRight,
    LnkRightNote,
    LnkSite,
    LnkSlugChild,
    LnkTag,
    add_grandchildren,
    add_linked_sites,
    grandchild_tables,
    second_link_tables,
)

if TYPE_CHECKING:
    from django_strawberry_framework.utils.typing import ModelField


def _as_field(stand_in: object) -> "ModelField":
    """Hand a duck-typed field descriptor to the stamp that takes a Django field."""
    # basedpyright: a stand-in field carrying only the slots the code under test reads;
    # FieldMeta.from_django_field types the parameter as a Django field
    return stand_in  # pyright: ignore[reportReturnType]


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# ---------------------------------------------------------------------------
# FieldMeta.from_django_field
# ---------------------------------------------------------------------------


def test_from_django_field_scalar() -> None:
    """Scalar fields produce a FieldMeta with is_relation=False."""
    name_field = Category._meta.get_field("name")
    fm = FieldMeta.from_django_field(name_field)
    assert fm.name == "name"
    assert fm.is_relation is False
    assert fm.many_to_many is False
    assert fm.nullable is False
    assert fm.related_model is None
    assert fm.target_pk_name is None
    assert fm.fk_id_elision_eligible is False


def test_from_django_field_nullable_scalar() -> None:
    """Scalar ``null=True`` fields preserve effective nullable metadata."""
    subtitle_field = Book._meta.get_field("subtitle")
    fm = FieldMeta.from_django_field(subtitle_field)
    assert fm.name == "subtitle"
    assert fm.is_relation is False
    assert fm.nullable is True


def test_from_django_field_forward_fk() -> None:
    """Forward FK produces is_relation=True with attname and related_model."""
    cat_field = Item._meta.get_field("category")
    fm = FieldMeta.from_django_field(cat_field)
    assert fm.name == "category"
    assert fm.is_relation is True
    assert fm.related_model is Category
    assert fm.attname == "category_id"
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is True
    assert fm.many_to_many is False
    assert fm.one_to_many is False
    assert fm.nullable is False


def test_from_django_field_reverse_fk() -> None:
    """Reverse FK (one_to_many) is detected correctly."""
    # Category.items is the reverse side of Item.category
    items_field = None
    for f in Category._meta.get_fields():
        if f.name == "items":
            items_field = f
            break
    assert items_field is not None
    fm = FieldMeta.from_django_field(items_field)
    assert fm.is_relation is True
    assert fm.one_to_many is True
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is False
    # Many-side metadata forces false even though Django's reverse
    # descriptor has ``null=True``.
    assert fm.nullable is False
    assert fm.link_table is None
    # ``related_name="items"`` makes the accessor coincide with the name;
    # the no-``related_name`` divergence is pinned in the test below.
    assert fm.accessor_name == "items"


def test_from_django_field_populates_accessor_name_for_unnamed_reverse_fk() -> None:
    """``accessor_name`` carries ``get_accessor_name()`` when it diverges from ``name``.

    ``apps/library/models.py::RepairTicket.venue`` declares no ``related_name``,
    so the reverse relation on ``Venue`` exposes the related QUERY name
    ``repairticket`` as ``field.name`` and ``repairticket_set`` as the
    instance attribute.
    ``FieldMeta`` is a frozen snapshot that cannot answer
    ``get_accessor_name()`` live, so the builder precomputes the accessor
    for the optimizer's prefetch lookups and the strictness cache probes.
    """
    rel = Venue._meta.get_field("repairticket")
    assert rel.name == "repairticket"
    assert rel.related_model is RepairTicket
    fm = FieldMeta.from_django_field(rel)
    assert fm.name == "repairticket"
    assert fm.accessor_name == "repairticket_set"


def test_from_django_field_reverse_many_to_many() -> None:
    """Stamp reverse M2M as many-to-many with ``nullable=False``."""
    reverse_m2m_field = None
    for f in Genre._meta.get_fields():
        if f.is_relation and getattr(f, "many_to_many", False) and f.related_model is Book:
            reverse_m2m_field = f
            break
    assert reverse_m2m_field is not None
    fm = FieldMeta.from_django_field(reverse_m2m_field)
    assert fm.is_relation is True
    assert fm.many_to_many is True
    assert fm.related_model is Book
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is False
    assert fm.link_table == "library_book_genres"
    assert fm.nullable is False


def test_from_django_field_many_to_many() -> None:
    """M2M forward field sets many_to_many=True, is_relation=True, related_model."""
    genres_field = Book._meta.get_field("genres")
    fm = FieldMeta.from_django_field(genres_field)
    assert fm.name == "genres"
    assert fm.is_relation is True
    assert fm.many_to_many is True
    assert fm.related_model is Genre
    assert fm.one_to_many is False
    assert fm.one_to_one is False
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is False
    assert fm.link_table == "library_book_genres"
    # Forward M2M also gets the forced many-side nullability value.
    assert fm.nullable is False


def test_from_django_field_non_column_relations_stamp_attname_none() -> None:
    """Relations that store no column stamp ``attname=None``.

    Django fills ``attname`` with the RELATION NAME on a forward
    ``ManyToManyField``, a ``GenericRelation``, and a ``GenericForeignKey``
    (``set_attributes_from_name`` runs on every named field). Django 6.1
    also sets ``concrete = False`` on those shapes; Django 5.2 reports a
    forward M2M as ``concrete = True`` with the same relation name.
    Stamped ``attname`` supplies the stored instance attribute used for FK-id
    reads. The walker's projection gets its connector names from the link.
    """
    gfk = next(
        field
        for field in TaggedItem._meta.get_fields()
        if field.__class__.__name__ == "GenericForeignKey"
    )
    assert FieldMeta.from_django_field(Book._meta.get_field("genres")).attname is None
    assert FieldMeta.from_django_field(Branch._meta.get_field("tags")).attname is None
    assert FieldMeta.from_django_field(gfk).attname is None
    # An FK and a scalar keep their stored instance attributes.
    assert FieldMeta.from_django_field(Item._meta.get_field("category")).attname == "category_id"
    assert FieldMeta.from_django_field(Item._meta.get_field("name")).attname == "name"


def test_from_django_field_duck_typed_double_keeps_attname_without_concrete() -> None:
    """A non-M2M descriptor that omits ``concrete`` keeps its attname.

    The gate drops a poisoned attname when the field POSITIVELY declares
    ``concrete = False`` or ``many_to_many`` (Django 5.2 forward M2M is
    concrete). Resolver test doubles recorded in a type's ``field_map`` carry
    ``attname`` without a ``concrete`` attribute and must keep it, or the FK-id stub builder
    (``_build_fk_id_stub``) would silently stop firing for them.
    """
    double = SimpleNamespace(
        name="author",
        is_relation=True,
        attname="author_id",
        related_model=Category,
        target_field=SimpleNamespace(name="id", attname="id"),
    )
    fm = FieldMeta.from_django_field(_as_field(double))
    assert fm.attname == "author_id"


def test_from_django_field_django_52_m2m_shape_stamps_attname_none() -> None:
    """Django 5.2 forward M2M is ``concrete=True`` with ``attname == name``.

    The ``concrete is False`` arm (Django 6.1's real M2M / generic shapes)
    does not fire here; ``many_to_many`` is what drops the poisoned value
    so this shape cannot depend on a floor Django to be tested.
    """
    double = SimpleNamespace(
        name="genres",
        is_relation=True,
        many_to_many=True,
        concrete=True,
        attname="genres",
        related_model=Genre,
    )
    fm = FieldMeta.from_django_field(_as_field(double))
    assert fm.attname is None
    assert fm.many_to_many is True


def test_from_django_field_generic_relation() -> None:
    """A ``GenericRelation`` populates the content-type / object-id slots and classifies generic.

    The duck-typed detector reads the two slots as non-``None`` (never
    ``hasattr``, since a slotted ``FieldMeta`` always carries them), so the
    snapshot must classify identically to the raw ``GenericRelation`` -
    ``"generic"``, many-side.
    """
    tags_field = Branch._meta.get_field("tags")
    fm = FieldMeta.from_django_field(tags_field)
    assert fm.name == "tags"
    assert fm.is_relation is True
    assert fm.related_model is TaggedItem
    assert fm.content_type_field_name == "content_type"
    assert fm.object_id_field_name == "object_id"
    assert fm.relation_kind == "generic"
    assert fm.is_many_side is True
    # A non-generic field leaves both slots ``None`` (the fallback the detector
    # must NOT read as generic).
    assert FieldMeta.from_django_field(Book._meta.get_field("genres")).object_id_field_name is None


def test_from_django_field_one_to_one() -> None:
    """Forward OneToOne sets one_to_one=True with attname and target pk."""
    patron_field = MembershipCard._meta.get_field("patron")
    fm = FieldMeta.from_django_field(patron_field)
    assert fm.name == "patron"
    assert fm.is_relation is True
    assert fm.one_to_one is True
    assert fm.related_model is Patron
    assert fm.attname == "patron_id"
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is True
    # Forward OneToOne (``MembershipCard.patron``) declares no ``null=True``,
    # so the rule falls through both clauses (not reverse_one_to_one + no
    # ``field.null``) and yields ``False``.  Pairs with
    # ``test_from_django_field_reverse_one_to_one_is_nullable`` for the
    # short-circuit side of the same expression.
    assert fm.nullable is False


def test_from_django_field_reverse_one_to_one_is_nullable() -> None:
    """Reverse OneToOne is effectively nullable because the related row may not exist."""
    card_field = Patron._meta.get_field("card")
    fm = FieldMeta.from_django_field(card_field)
    assert fm.name == "card"
    assert fm.is_relation is True
    assert fm.one_to_one is True
    assert fm.auto_created is True
    assert fm.target_pk_name == "id"
    assert fm.fk_id_elision_eligible is False
    assert fm.nullable is True


def test_field_meta_is_frozen() -> None:
    """FieldMeta instances are immutable."""
    fm = FieldMeta(name="test")
    with pytest.raises((AttributeError, TypeError)):
        # basedpyright: the write to the frozen dataclass field is the mutation under test; the
        # checker rejects assignment to a frozen field
        fm.name = "other"  # pyright: ignore[reportAttributeAccessIssue]


def test_field_meta_slots_hashing_and_copy() -> None:
    """FieldMeta is slotted, hashable, and supports copy/deepcopy/pickle."""
    fm = FieldMeta(
        name="category",
        is_relation=True,
        related_model=Category,
        attname="category_id",
        target_pk_name="id",
        fk_id_elision_eligible=True,
    )
    assert not hasattr(fm, "__dict__")
    assert hasattr(fm, "__slots__")

    # Hashable and equality
    fm_same = FieldMeta(
        name="category",
        is_relation=True,
        related_model=Category,
        attname="category_id",
        target_pk_name="id",
        fk_id_elision_eligible=True,
    )
    assert fm == fm_same
    assert hash(fm) == hash(fm_same)
    assert len({fm, fm_same}) == 1

    # Copy and pickle
    copied = copy.copy(fm)
    deep_copied = copy.deepcopy(fm)
    pickled = pickle_roundtrip(fm)
    assert copied == fm
    assert deep_copied == fm
    assert pickled == fm


def test_fk_id_elision_edge_cases() -> None:
    """FK elision correctly checks non-PK to_field and composite primary keys."""
    # Standard FK: elision eligible
    cat_field = Item._meta.get_field("category")
    fm = FieldMeta.from_django_field(cat_field)
    assert fm.fk_id_elision_eligible is True

    # Non-PK to_field: not eligible
    fm_to_field = FieldMeta.from_django_field(PatronProfile._meta.get_field("favorite_genre"))
    assert fm_to_field.target_pk_name == "id"
    assert fm_to_field.fk_id_elision_eligible is False

    # Composite PK target (``tests/_relation_fixtures.py::RpCompositeParent``): not eligible
    assert RpCompositeParent._meta.is_composite_pk is True

    # basedpyright: a plain forward FK to a composite-pk target does not exist in Django (system
    # check fields.E347), so the duck FK is the only way to reach the composite-pk guard;
    # FieldMeta.from_django_field types the parameter as a Django field
    fake_comp_fk = SimpleNamespace(
        name="comp_rel",
        is_relation=True,
        many_to_many=False,
        one_to_many=False,
        one_to_one=False,
        attname="comp_rel_id",
        related_model=RpCompositeParent,
        target_field=SimpleNamespace(name="id", attname="id"),
    )
    fm_comp = FieldMeta.from_django_field(_as_field(fake_comp_fk))
    assert fm_comp.fk_id_elision_eligible is False


def test_is_many_side_pins_every_relation_kind() -> None:
    """``is_many_side`` is ``True`` for many-side kinds and ``False`` otherwise.

    Pins the delegation to ``utils.relations.is_many_side_relation_kind`` for
    every value of ``RelationKind`` directly, rather than indirectly via the
    ``nullable`` short-circuits exercised by the ``from_django_field`` cases.
    """
    forward_m2m = FieldMeta(name="forward_m2m", is_relation=True, many_to_many=True)
    reverse_fk = FieldMeta(
        name="reverse_fk",
        is_relation=True,
        one_to_many=True,
        auto_created=True,
    )
    reverse_o2o = FieldMeta(
        name="reverse_o2o",
        is_relation=True,
        one_to_one=True,
        auto_created=True,
    )
    forward_single = FieldMeta(name="forward_single", is_relation=True)
    reverse_generic = FieldMeta(name="reverse_generic", is_relation=True, auto_created=True)
    generic = FieldMeta(
        name="generic",
        is_relation=True,
        one_to_many=True,
        content_type_field_name="content_type",
        object_id_field_name="object_id",
    )

    assert forward_m2m.relation_kind == "many"
    assert forward_m2m.is_many_side is True

    assert reverse_fk.relation_kind == "reverse_many_to_one"
    assert reverse_fk.is_many_side is True

    assert reverse_o2o.relation_kind == "reverse_one_to_one"
    assert reverse_o2o.is_many_side is False

    assert forward_single.relation_kind == "forward_single"
    assert forward_single.is_many_side is False

    assert reverse_generic.relation_kind == "reverse_generic"
    assert reverse_generic.is_many_side is False

    assert generic.relation_kind == "generic"
    assert generic.is_many_side is True


def test_relation_kind_is_classified_once_per_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reads reuse the kind stored at construction; a replacement classifies its own flags."""
    forward = FieldMeta.from_django_field(Item._meta.get_field("category"))
    reverse = replace(forward, one_to_many=True)
    monkeypatch.setattr(field_meta, "relation_kind", pytest.fail)
    assert (forward.relation_kind, forward.is_many_side) == ("forward_single", False)
    assert forward.source_link_attnames == ("category_id",)
    assert (reverse.relation_kind, reverse.is_many_side) == ("reverse_many_to_one", True)


# ---------------------------------------------------------------------------
# DjangoTypeDefinition.field_map on DjangoType
# ---------------------------------------------------------------------------


def test_definition_field_map_populated() -> None:
    """definition.field_map is populated after DjangoType subclass creation."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    definition = registry.get_definition(CategoryType)

    assert definition is not None
    field_map = definition.field_map
    assert "id" in field_map
    assert "name" in field_map
    assert isinstance(field_map["id"], FieldMeta)


def test_definition_field_map_contains_relations() -> None:
    """Relation fields appear in the map with correct metadata."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    assert registry.get(Category) is CategoryType

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    definition = registry.get_definition(ItemType)

    assert definition is not None
    field_map = definition.field_map
    assert "category" in field_map
    cat_meta = field_map["category"]
    assert cat_meta.is_relation is True
    assert cat_meta.related_model is Category


def test_definition_field_map_respects_fields_filter() -> None:
    """Only Meta.fields-selected fields appear in the map."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id",)

    definition = registry.get_definition(CategoryType)

    assert definition is not None
    field_map = definition.field_map
    assert "id" in field_map
    assert "name" not in field_map


# ---------------------------------------------------------------------------
# Walker uses the cached map
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_walker_plan_never_projects_non_column_relation_names() -> None:
    """``plan.only_fields`` carries no non-column relation names.

    The unregistered fallback stamps the same ``FieldMeta`` shape as a
    registered definition. The walker projects ``source_link_attnames``:
    ``genres`` and ``tags`` need no extra source column, while a forward FK
    retains its connector.
    """

    def sel(name: str, children: Iterable[SimpleNamespace] = ()) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            directives={},
            selections=list(children),
            arguments=None,
            alias=None,
            **{PYTHON_NAME_ATTR: name},
        )

    m2m_plan = plan_optimizations([sel("genres", [sel("id"), sel("name")])], Book, None)
    assert "genres" not in m2m_plan.only_fields
    assert len(m2m_plan.prefetch_related) == 1

    generic_plan = plan_optimizations([sel("tags", [sel("id")])], Branch, None)
    assert "tags" not in generic_plan.only_fields
    assert len(generic_plan.prefetch_related) == 1

    forward_plan = plan_optimizations([sel("category", [sel("id"), sel("name")])], Item, None)
    assert "category_id" in forward_plan.only_fields
    assert "category" in forward_plan.select_related


def test_registered_field_map_reuses_the_canonical_metadata() -> None:
    """A registered map is the canonical object with the same selected metadata as fallback."""
    _, fallback_definition, fallback = _resolve_field_map(Item)
    assert fallback_definition is None

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    finalize_django_types()
    type_cls, definition, registered = _resolve_field_map(Item)
    assert type_cls is ItemType
    assert registry.get(Category) is CategoryType
    assert definition is not None
    assert registered is definition.field_map
    selected = ("id", "name", "category")
    assert {name: registered[name] for name in selected} == {
        name: fallback[name] for name in selected
    }


def test_unregistered_field_map_reads_a_second_parent_key_off_the_child_row() -> None:
    """The unregistered fallback map stamps the key a multi-table child reaches through a non-key link.

    ``LnkBoth`` reaches ``LnkRight`` through ``lnkright_ptr``, which is not its own key, so the
    reverse FK and reverse M2M onto ``LnkRight`` read ``right_key`` off each child row; on
    ``LnkRight`` itself that key is the row's own and nothing is stamped.
    """
    type_cls, definition, child_map = _resolve_field_map(LnkBoth)
    assert type_cls is None
    assert definition is None
    assert child_map["notes"].source_link_attnames == ("right_key",)
    assert child_map["tags"].source_link_attnames == ("right_key",)
    _, _, parent_map = _resolve_field_map(LnkRight)
    assert parent_map["notes"].source_link_attnames == ()
    assert parent_map["tags"].source_link_attnames == ()


# ---------------------------------------------------------------------------
# Multi-table-inheritance auto-created parent link (forward, concrete, non-null)
# ---------------------------------------------------------------------------


def test_from_django_field_mti_parent_link_is_forward_single_and_non_null() -> None:
    """The concrete auto-created MTI link stays forward, required, and elidable."""
    parent_link = LendingDesk._meta.pk
    assert parent_link.name == "venue_ptr"
    assert parent_link.one_to_one is True
    assert parent_link.auto_created is True
    assert parent_link.concrete is True

    fm = FieldMeta.from_django_field(parent_link)
    assert fm.is_relation is True
    assert fm.one_to_one is True
    assert fm.auto_created is True
    assert fm.concrete is True
    assert fm.related_model is Venue
    assert fm.relation_kind == "forward_single"
    assert fm.is_many_side is False
    assert fm.nullable is False
    assert fm.fk_id_elision_eligible is True


# ---------------------------------------------------------------------------
# Walker unregistered fallback stamps FieldMeta
# ---------------------------------------------------------------------------


def test_resolve_field_map_unregistered_stamps_field_meta_under_raw_name() -> None:
    """Unregistered fallback is ``dict[str, FieldMeta]`` keyed by raw ``f.name``."""
    type_cls, definition, field_map = _resolve_field_map(Item)
    assert type_cls is None
    assert definition is None
    assert set(field_map) == {f.name for f in Item._meta.get_fields()}
    assert all(isinstance(value, FieldMeta) for value in field_map.values())
    cat = field_map["category"]
    assert cat.name == "category"
    assert cat.is_relation is True
    assert cat.related_model is Category
    assert cat.fk_id_elision_eligible is True
    assert cat.target_pk_name == "id"


def test_mti_child_type_renders_parent_link_non_null() -> None:
    """A DjangoType exposes the MTI parent link as required in the SDL."""

    class VenueNode(DjangoType):
        class Meta:
            model = Venue
            fields = ("id", "name")

    assert registry.get(Venue) is VenueNode

    class LendingDeskNode(DjangoType):
        class Meta:
            model = LendingDesk
            fields = ("venue_ptr", "window_count")

    @strawberry.type
    class Query:
        @strawberry.field
        def desk(self) -> LendingDeskNode:
            raise NotImplementedError

    finalize_django_types()
    sdl = str(strawberry.Schema(query=Query))

    assert "venuePtr: VenueNode!" in sdl


def test_from_django_field_many_side_nullability_short_circuits() -> None:
    """Many-side relations force nullable=False regardless of descriptor null attribute."""
    # Duck-typed GenericRelation with null=True
    generic_with_null = SimpleNamespace(
        name="comments",
        is_relation=True,
        content_type_field_name="content_type",
        object_id_field_name="object_id",
        null=True,
    )
    fm_generic = FieldMeta.from_django_field(_as_field(generic_with_null))
    assert fm_generic.relation_kind == "generic"
    assert fm_generic.is_many_side is True
    assert fm_generic.nullable is False

    # Duck-typed M2M with null=True
    m2m_with_null = SimpleNamespace(
        name="members",
        is_relation=True,
        many_to_many=True,
        null=True,
    )
    fm_m2m = FieldMeta.from_django_field(_as_field(m2m_with_null))
    assert fm_m2m.relation_kind == "many"
    assert fm_m2m.is_many_side is True
    assert fm_m2m.nullable is False

    # Duck-typed reverse FK with null=True
    reverse_fk_with_null = SimpleNamespace(
        name="items",
        is_relation=True,
        one_to_many=True,
        auto_created=True,
        null=True,
    )
    fm_rev_fk = FieldMeta.from_django_field(_as_field(reverse_fk_with_null))
    assert fm_rev_fk.relation_kind == "reverse_many_to_one"
    assert fm_rev_fk.is_many_side is True
    assert fm_rev_fk.nullable is False


_LINK_COLUMN_ROWS = {
    "two_column_fo": ("LnkParent", "pair_children", ("tenant", "code")),
    "one_column_fo": ("LnkParent", "column_children", ()),
    "to_field_fk": ("LnkParent", "slug_children", ("slug",)),
    "composite_pk": ("RpCompositeParent", "children", ()),
    "plain_fk": ("Category", "items", ()),
}


@pytest.mark.parametrize("row", list(_LINK_COLUMN_ROWS), ids=list(_LINK_COLUMN_ROWS))
def test_from_django_field_stamps_reverse_link_columns(row: str) -> None:
    """Stamp non-key source targets, and no source carriers, for reverse links.

    The rows cover reverse FKs and ``ForeignObject`` links. The source
    projection includes only targets beyond its already-loaded key,
    including when that key is composite.
    """
    owner, field_name, targets = _LINK_COLUMN_ROWS[row]
    model = {
        "LnkParent": LnkParent,
        "RpCompositeParent": RpCompositeParent,
        "Category": Category,
    }[owner]
    meta = FieldMeta.from_django_field(model._meta.get_field(field_name))
    assert meta.link_carrier_attnames == ()
    assert meta.source_target_attnames == targets
    assert meta.source_link_attnames == targets


@pytest.mark.parametrize(
    ("owner", "field_name", "carriers"),
    [
        ("Item", "category", ("category_id",)),
        ("LnkColumnChild", "parent", ("p_id",)),
        ("LnkSlugChild", "parent", ("parent_id",)),
    ],
    ids=["fk", "one_column_fo", "to_field_fk"],
)
def test_from_django_field_stamps_forward_link_carriers(
    owner: str,
    field_name: str,
    carriers: tuple[str, ...],
) -> None:
    """Read forward carriers from the link.

    A conventional FK's carrier can match its ``attname``. A one-column
    ``ForeignObject`` descriptor uses its relation name as the raw
    ``attname``, while the link supplies ``p_id`` for the projection.
    """
    model = {"Item": Item, "LnkColumnChild": LnkColumnChild, "LnkSlugChild": LnkSlugChild}[owner]
    meta = FieldMeta.from_django_field(model._meta.get_field(field_name))
    assert meta.link_carrier_attnames == carriers
    assert meta.source_target_attnames == ()
    assert meta.source_link_attnames == carriers


def test_from_django_field_stamps_generic_foreign_key_carriers() -> None:
    """A ``GenericForeignKey`` carries its content-type key and object-id columns.

    It has no column pairs of its own, but Django reads both columns off the source row to
    fetch or prefetch it, so the projection keeps them.
    """
    meta = FieldMeta.from_django_field(TaggedItem._meta.get_field("content_object"))
    assert meta.relation_kind == "forward_single"
    assert meta.link_carrier_attnames == ("content_type_id", "object_id")
    assert meta.source_link_attnames == ("content_type_id", "object_id")
    assert meta.joinable is False


def test_from_django_field_multi_column_forward_foreign_object_has_no_single_target() -> None:
    """Keep both link carriers without a single-target lookup.

    The link supplies both source carriers. FK-id elision stays disabled.
    """
    meta = FieldMeta.from_django_field(LnkPairChild._meta.get_field("parent"))
    assert meta.relation_kind == "forward_single"
    assert meta.attname is None
    assert meta.fk_id_elision_eligible is False
    assert meta.link_carrier_attnames == ("p_tenant", "p_code")
    assert meta.source_link_attnames == ("p_tenant", "p_code")


@pytest.mark.parametrize(
    ("owner", "field_name", "source_targets"),
    [
        ("LnkParent", "tags", ("slug",)),
        ("LnkTag", "parents", ("code",)),
        ("Book", "genres", ()),
        ("Genre", "books", ()),
        ("GlossaryTerm", "categories", ()),
        ("GlossaryCategory", "terms", ()),
    ],
    ids=[
        "forward_to_field_through",
        "reverse_to_field_through",
        "forward_auto_through",
        "reverse_auto_through",
        "forward_pk_custom_through",
        "reverse_pk_custom_through",
    ],
)
def test_from_django_field_stamps_m2m_through_source_targets(
    owner: str,
    field_name: str,
    source_targets: tuple[str, ...],
) -> None:
    """An M2M hop's source row carries the non-pk column its through table's source FK targets.

    Auto-created and pk-targeted custom through tables target the source pk, so
    they stamp nothing and their projections stay unchanged.
    """
    model = {
        "LnkParent": LnkParent,
        "LnkTag": LnkTag,
        "Book": Book,
        "Genre": Genre,
        "GlossaryTerm": GlossaryTerm,
        "GlossaryCategory": GlossaryCategory,
    }[owner]
    meta = FieldMeta.from_django_field(model._meta.get_field(field_name))
    assert meta.link_carrier_attnames == ()
    assert meta.source_target_attnames == source_targets
    assert meta.source_link_attnames == source_targets


def _related_columns(
    rows: models.QuerySet[models.Model],
    accessor: str,
    related: type[models.Model],
) -> list[dict[str, object]]:
    """Every column of the related row each of ``rows`` reaches through ``accessor``."""
    attnames = [field.attname for field in related._meta.concrete_fields]
    reached = [read_attr(row, accessor) for row in rows]
    return [{name: read_attr(one, name) for name in attnames} for one in reached]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "row",
        "name",
        "related",
        "joinable",
    ),
    [
        pytest.param(LnkSite, "lnkhall", LnkHall, True, id="parent-link"),
        pytest.param(LnkSite, "booth", LnkBooth, True, id="parent-link-off-an-abstract-base"),
        pytest.param(LnkSite, "twin_hall", LnkHall, False, id="second-link"),
        pytest.param(LnkSite, "far_annex", LnkAnnex, False, id="grandparent"),
        pytest.param(LnkHall, "lnkannex", LnkAnnex, True, id="second-level-parent-link"),
        pytest.param(LnkHall, "kiosk", LnkKiosk, False, id="sibling"),
    ],
)
def test_joinable_is_what_djangos_own_join_answers(
    row: type[models.Model],
    name: str,
    related: type[models.Model],
    *,
    joinable: bool,
) -> None:
    """``joinable`` holds exactly where plain ``select_related`` reads the related row in full.

    Django's JOIN of the other links answers with another row's columns or loads them per row,
    so a Django whose JOIN reads them right fails here and the prefetch can go.
    """
    with second_link_tables(connection):
        add_linked_sites(range(2))
        linked = row._default_manager.filter(**{f"{name}__isnull": False})
        expected = _related_columns(linked, name, related)
        with CaptureQueriesContext(connection) as captured:
            joined = _related_columns(linked.select_related(name), name, related)
    assert len(expected) >= 2
    assert (joined == expected and len(captured) == 1) is joinable
    assert FieldMeta.from_django_field(row._meta.get_field(name), row).joinable is joinable


@pytest.mark.parametrize(
    ("row", "name", "joinable"),
    [
        pytest.param(OpenVenue, "lendingdesk", False, id="parent-link-off-a-proxy"),
        pytest.param(LnkHall, "twin", True, id="forward"),
        pytest.param(LnkAnnex, "lnkhall_ptr", False, id="forward-parent-link"),
        pytest.param(LnkBooth, "site", False, id="forward-parent-link-off-an-abstract-base"),
        pytest.param(Patron, "card", True, id="unrelated-models"),
    ],
)
def test_joinable_off_the_shared_columns(
    row: type[models.Model],
    name: str,
    *,
    joinable: bool,
) -> None:
    """A forward relation and unrelated models join; a parent link and a proxy's child never do."""
    assert FieldMeta.from_django_field(row._meta.get_field(name), row).joinable is joinable


def _related_keys(rows: models.QuerySet[models.Model], accessor: str) -> list[list[object]] | None:
    """The keys of the rows each of ``rows`` reaches; ``None`` where Django's prefetch finds no parent."""
    try:
        reached = [read_attr(row, accessor) for row in rows]
    except KeyError:
        return None
    return [
        [
            read_attr(one, "pk")
            for one in (value.all() if isinstance(value, models.Manager) else [value])
        ]
        for value in reached
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("row", "name", "prefetchable"),
    [
        pytest.param(LnkBoth, "notes", True, id="second-parent"),
        pytest.param(LnkBoth, "kin", True, id="second-parent-one-to-one"),
        pytest.param(LnkGrand, "notes", False, id="behind-a-key-link"),
        pytest.param(LnkGrand, "kin", False, id="behind-a-key-link-one-to-one"),
        pytest.param(LnkGrand, "tags", True, id="behind-a-key-link-many-to-many"),
        pytest.param(LnkOwnKey, "left_notes", True, id="beside-its-own-key"),
        pytest.param(LnkOwnKeyChild, "left_notes", False, id="behind-an-own-key"),
        pytest.param(LnkRightNote, "right", True, id="forward"),
    ],
)
def test_prefetchable_is_what_djangos_own_prefetch_answers(
    row: type[models.Model],
    name: str,
    *,
    prefetchable: bool,
) -> None:
    """``prefetchable`` holds exactly where plain ``prefetch_related`` finds each row's own relatives.

    The link columns the plan projects are the ones the per-row read asks for: over a row
    loaded with its key and them alone, it answers in one query of its own. A Django whose prefetch
    reads the key behind the first parent link fails here, and the per-row read can go.
    """
    meta = FieldMeta.from_django_field(row._meta.get_field(name), row)
    with grandchild_tables(connection):
        add_grandchildren(range(3))
        rows = row._default_manager.order_by("pk")
        expected = _related_keys(rows, name)
        prefetched = _related_keys(rows.prefetch_related(name), name)
        with CaptureQueriesContext(connection) as captured:
            projected = _related_keys(rows.only("pk", *meta.source_link_attnames), name)
    assert expected is not None
    assert [len(keys) for keys in expected] == [1, 1, 1]
    assert (prefetched == expected) is prefetchable
    assert meta.prefetchable is prefetchable
    assert projected == expected
    assert len(captured) == 1 + len(expected)


@pytest.mark.parametrize(
    ("row", "name"),
    [
        pytest.param(LnkBooth, "twin_hall", id="parent-link-off-an-abstract-base"),
        pytest.param(OpenVenue, "lendingdesk", id="proxy"),
        pytest.param(RpCompositeParent, "children", id="composite-key"),
        pytest.param(Branch, "tags", id="generic"),
        pytest.param(TaggedItem, "content_object", id="generic-foreign-key"),
        pytest.param(LnkPairChild, "parent", id="two-columns"),
    ],
)
def test_prefetchable_where_the_row_holds_the_link(row: type[models.Model], name: str) -> None:
    """A key the row stores under another name, and a link that is no key, are matched right."""
    assert FieldMeta.from_django_field(row._meta.get_field(name), row).prefetchable


@isolate_apps("apps.library")
def test_prefetchable_where_two_parents_share_a_parent() -> None:
    """Both parents' links end at one ``Piece`` key, so a grandchild's own key is the second's too."""

    class LibraryRow(models.Model):
        class Meta:
            abstract = True
            app_label = "library"

    class Piece(LibraryRow):
        pass

    class Article(Piece):
        article_piece: models.OneToOneField[Piece, Piece] = models.OneToOneField(
            Piece,
            on_delete=models.CASCADE,
            parent_link=True,
        )

    class Volume(Piece):
        volume_piece: models.OneToOneField[Piece, Piece] = models.OneToOneField(
            Piece,
            on_delete=models.CASCADE,
            parent_link=True,
        )

    class Review(Volume, Article):
        pass

    class LongReview(Review):
        pass

    class Remark(LibraryRow):
        article: models.ForeignKey[Article, Article] = models.ForeignKey(
            Article,
            on_delete=models.CASCADE,
            related_name="remarks",
        )

    meta = FieldMeta.from_django_field(LongReview._meta.get_field("remarks"), LongReview)
    assert meta.prefetchable
    assert meta.source_target_attnames == ()
    assert Remark._meta.get_field("article").related_model is Article

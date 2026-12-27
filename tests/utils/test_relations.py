"""Relation utility tests for kinds, many-side detection, and instance accessors.

``classify_path`` / ``_walk_lookup_expr`` are construction-time taxonomy.
Traversal on the wire is ``examples/fakeshop/test_query/test_library_api.py``.
"""

import gc
import sys
import typing
import weakref
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from apps.glossary.models import TimeStampedModel
from apps.kanban.models import Decision
from apps.library.models import (
    Book,
    Branch,
    Genre,
    KioskFault,
    LendingDesk,
    Loan,
    MembershipCard,
    OpenVenue,
    Patron,
    PatronProfile,
    ProxyBranch,
    RepairTicket,
    SelfServeDesk,
    Shelf,
    TaggedItem,
    Venue,
)
from apps.library.models import Branch as _Branch
from apps.library.models import Shelf as _Shelf
from apps.scalars.models import ScalarSpecimen
from django.apps import AppConfig, apps
from django.apps.registry import Apps
from django.contrib.admin.utils import lookup_spawns_duplicates
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.db.models import Model, QuerySet, TextField
from django.db.models.fields.json import KeyTransformExact, KeyTransformIContains
from django.db.models.fields.related_lookups import RelatedExact, RelatedIn, RelatedIsNull
from django.db.models.functions import Lower
from django.db.models.lookups import Exact, IContains, Lookup
from django.test.utils import isolate_apps, register_lookup

from django_strawberry_framework import (
    DjangoMutation,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import (
    ConfigurationError,
    DjangoStrawberryFrameworkError,
    LookupValidationError,
    PathResolutionError,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from django_strawberry_framework.optimizer.field_meta import FieldMeta
from django_strawberry_framework.utils import relations as relations_module
from django_strawberry_framework.utils._narrowing import call_method, read_attr
from django_strawberry_framework.utils.relations import (
    ClassifiedPath,
    RelationKind,
    RelationPathHop,
    _classify_path_cached,
    _is_traversable_relation,
    _walk_lookup_expr,
    carrier_backed_link,
    choice_key_field,
    classify_path,
    descendant_relation_path,
    field_by_attribute,
    field_name_paths,
    field_named_path,
    generated_column,
    generated_column_source,
    holds_row_primary_key,
    instance_accessor,
    is_forward_many_to_many,
    is_forward_single_relation,
    is_many_side_relation_kind,
    is_row_key_column,
    is_single_column_foreign_key,
    is_source_carried_relation_kind,
    is_stored_column,
    leading_relation_hops,
    m2m_through_link_fields,
    non_pk_forward_link,
    non_pk_relation_key_attname,
    order_column_paths,
    path_traverses_to_many,
    relation_bool,
    relation_kind,
    relation_link,
    relation_path_fields,
    relation_path_target,
    require_relation_path,
    respell_relation_path,
    reverse_relation_by_accessor,
    row_key_names,
    stored_value_link,
    written_model_field,
)
from tests._relation_fixtures import (
    RpCompositeChild,
    RpCompositeParent,
    RpGenericHolder,
    RpGenericTag,
)
from tests.optimizer._link_models import (
    LnkBooth,
    LnkColumnChild,
    LnkGrand,
    LnkOwnKeyChild,
    LnkPairChild,
    LnkParent,
    LnkSlugChild,
    LnkSlugObjectChild,
    LnkTag,
)
from tests.optimizer._spelling_models import SpBadge, SpCard, SpParent

if TYPE_CHECKING:
    from django_strawberry_framework.utils.relations import RelationSpelling
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField


@pytest.mark.parametrize(
    (
        "many_to_many",
        "one_to_many",
        "one_to_one",
        "auto_created",
        "expected",
    ),
    [
        pytest.param(True, False, False, False, "many", id="many_to_many"),
        # A ``one_to_many`` shape that is no ``GenericRelation`` is a reverse FK.
        pytest.param(False, True, False, False, "reverse_many_to_one", id="one_to_many"),
        # The reverse-FK descriptor (Django ``ManyToOneRel``) is also ``auto_created``.
        pytest.param(
            False,
            True,
            False,
            True,
            "reverse_many_to_one",
            id="auto_created_one_to_many",
        ),
        pytest.param(False, False, True, False, "forward_single", id="forward_one_to_one"),
    ],
)
def test_relation_kind_classifies_relation_flags(
    *,
    many_to_many: bool,
    one_to_many: bool,
    one_to_one: bool,
    auto_created: bool,
    expected: str,
) -> None:
    """``relation_kind`` reads the cardinality flags; ``auto_created`` alone moves no verdict."""
    field = SimpleNamespace(
        many_to_many=many_to_many,
        one_to_many=one_to_many,
        one_to_one=one_to_one,
        auto_created=auto_created,
    )

    assert relation_kind(field) == expected


@pytest.mark.parametrize(
    ("content_type_field_name", "object_id_field_name", "expected"),
    [
        pytest.param("content_type", "object_id", "generic", id="generic_relation"),
        pytest.param(None, None, "reverse_many_to_one", id="none_valued_slots"),
    ],
)
def test_relation_kind_classifies_generic_relation(
    content_type_field_name: str | None,
    object_id_field_name: str | None,
    expected: str,
) -> None:
    """Non-``None`` generic slots classify as ``"generic"`` BEFORE the ``one_to_many`` arm.

    A ``GenericRelation`` is detected duck-typed by its ``content_type_field_name`` /
    ``object_id_field_name`` slots. ``FieldMeta`` is a slotted dataclass that always
    carries both slots defaulted to ``None``, so the detector reads
    ``getattr(...) is not None``, not ``hasattr``: otherwise every ``FieldMeta``
    snapshot would misclassify as ``"generic"``.
    """
    field = SimpleNamespace(
        many_to_many=False,
        one_to_many=True,
        one_to_one=False,
        auto_created=False,
        content_type_field_name=content_type_field_name,
        object_id_field_name=object_id_field_name,
    )

    assert relation_kind(field) == expected


def test_relation_kind_generic_is_in_literal() -> None:
    """The ``RelationKind`` alias enumerates ``"generic"``."""
    assert "generic" in typing.get_args(RelationKind)


def test_relation_kind_reverse_many_to_one_is_in_literal() -> None:
    """The ``RelationKind`` alias enumerates ``"reverse_many_to_one"``.

    ``relation_kind`` returns this value for a reverse foreign key, so the
    alias that types its return must list it.
    """
    assert "reverse_many_to_one" in typing.get_args(RelationKind)


def test_is_many_side_relation_kind_matches_list_valued_shapes() -> None:
    assert is_many_side_relation_kind("many") is True
    assert is_many_side_relation_kind("reverse_many_to_one") is True
    assert is_many_side_relation_kind("generic") is True
    assert is_many_side_relation_kind("reverse_one_to_one") is False
    assert is_many_side_relation_kind("forward_single") is False
    assert is_many_side_relation_kind("reverse_generic") is False
    assert is_many_side_relation_kind(None) is False


def test_is_source_carried_relation_kind_matches_the_kinds_whose_carriers_sit_on_the_source() -> (
    None
):
    """A forward single relation and a reverse ``GenericRel`` carry their link on the source row."""
    assert is_source_carried_relation_kind("forward_single") is True
    assert is_source_carried_relation_kind("reverse_generic") is True
    assert is_source_carried_relation_kind("reverse_one_to_one") is False
    assert is_source_carried_relation_kind("reverse_many_to_one") is False
    assert is_source_carried_relation_kind("many") is False
    assert is_source_carried_relation_kind("generic") is False
    assert is_source_carried_relation_kind(None) is False


def test_relation_kind_classifies_a_visible_reverse_generic_rel_as_reverse_generic() -> None:
    """The reverse ``GenericRel`` a ``related_query_name`` makes visible is its own kind.

    It reports none of the cardinality flags and is ``auto_created`` without being
    ``concrete``, so it is neither a forward single relation (no forward-edge predicate
    claims it) nor many-valued: a path through it is a single-valued hop, and its
    ``FieldMeta`` snapshot classifies the same, carrying the ``object_id`` link column
    that sits on the generic-key row.
    """
    field = RpGenericTag._meta.get_field("holder")
    snapshot = FieldMeta.from_django_field(field)

    assert relation_kind(field) == "reverse_generic"
    assert "reverse_generic" in typing.get_args(RelationKind)
    assert is_forward_single_relation(field) is False
    assert snapshot.relation_kind == "reverse_generic"
    assert snapshot.is_many_side is False
    assert snapshot.link_carrier_attnames == ("object_id",)
    assert snapshot.source_link_attnames == ("object_id",)
    hop = classify_path(RpGenericTag, "holder__title").hops[0]
    assert (hop.kind, hop.many_side, hop.target_model) == (
        "reverse_generic",
        False,
        RpGenericHolder,
    )
    assert path_traverses_to_many(RpGenericTag, "holder__title") is False


@pytest.mark.parametrize(
    ("concrete", "expected"),
    [
        pytest.param(False, "reverse_one_to_one", id="reverse_one_to_one"),
        # An auto-created MTI parent link is concrete and forward.
        pytest.param(True, "forward_single", id="concrete_mti_parent_link"),
    ],
)
def test_relation_kind_classifies_auto_created_one_to_one_by_concreteness(
    *,
    concrete: bool,
    expected: str,
) -> None:
    """An ``auto_created`` one-to-one is a reverse accessor unless it is ``concrete``."""
    field = SimpleNamespace(
        many_to_many=False,
        one_to_many=False,
        one_to_one=True,
        auto_created=True,
        concrete=concrete,
    )

    assert relation_kind(field) == expected


def test_is_forward_many_to_many_stock_book_genres() -> None:
    """Library ``Book.genres`` is a forward writable M2M; reverse is not."""
    assert is_forward_many_to_many(Book._meta.get_field("genres")) is True
    assert is_forward_many_to_many(Genre._meta.get_field("books")) is False


def test_instance_accessor_uses_get_accessor_name_for_reverse_relations() -> None:
    """A reverse rel's instance attribute is ``get_accessor_name()``, not ``name``.

    For a reverse FK declared without ``related_name``, Django's
    ``ForeignObjectRel.name`` is the related QUERY name (``"book"``) while the
    instance attribute is ``"book_set"``.
    """
    rel = SimpleNamespace(name="book", get_accessor_name=lambda: "book_set")
    assert instance_accessor(rel) == "book_set"


def test_instance_accessor_falls_back_to_name_for_forward_fields() -> None:
    """Forward fields have no ``get_accessor_name``; ``name`` IS the attribute."""
    field = SimpleNamespace(name="genres")
    assert instance_accessor(field) == "genres"


def test_instance_accessor_prefers_precomputed_field_meta_slot() -> None:
    """A ``FieldMeta``-style ``accessor_name`` slot wins over any live lookup.

    ``FieldMeta`` cannot answer ``get_accessor_name()`` (it is a frozen
    snapshot), so the builders precompute the accessor into ``accessor_name``
    and this helper reads it first - the optimizer walker passes ``FieldMeta``
    values, not raw descriptors.
    """
    meta_like = SimpleNamespace(
        name="book",
        accessor_name="book_set",
        get_accessor_name=lambda: "WRONG-not-consulted",
    )
    assert instance_accessor(meta_like) == "book_set"


@pytest.mark.parametrize(
    (
        "model",
        "path",
        "source",
        "expected",
    ),
    [
        (
            SpParent,
            "cards",
            "query",
            "card",
        ),
        (
            SpParent,
            "card",
            "accessor",
            "cards",
        ),
        (
            SpParent,
            "cards__genres",
            "query",
            "card__genres",
        ),
        (
            SpParent,
            "card__genres__cards",
            "accessor",
            "cards__genres__cards",
        ),
        (
            SpCard,
            "parent__card",
            "accessor",
            "parent__cards",
        ),
        (
            SpParent,
            "badge",
            "query",
            "badge",
        ),
        (
            SpParent,
            "badge",
            "accessor",
            "badge",
        ),
        (
            Genre,
            "books",
            "query",
            "books",
        ),
        (
            Book,
            "genres",
            "accessor",
            "genres",
        ),
    ],
)
def test_respell_relation_path_translates_each_hop(
    model: type[Model],
    path: str,
    source: "RelationSpelling",
    expected: str,
) -> None:
    """Each hop is spelled in the other vocabulary through Django's relation metadata.

    ``SpParent.card`` is a reverse one-to-one declared ``related_name="card",
    related_query_name="cards"``: its query name answers ``select_related`` and
    ``only()``, its accessor ``prefetch_related``. A forward hop (``genres``,
    ``parent``, ``category``) and a reverse relation whose two names coincide
    (``badge``, ``books``) are spelled the same both ways.
    """
    assert respell_relation_path(model, path, source=source) == expected


@pytest.mark.parametrize(
    ("model", "path", "source"),
    [
        (SpParent, "card", "query"),
        (SpParent, "cards", "accessor"),
        (SpParent, "nope", "query"),
        (SpParent, "code", "query"),
        (SpCard, "parent_id", "query"),
        (SpCard, "genres__nope", "accessor"),
        (TaggedItem, "content_object", "query"),
        (SpBadge, "parent__card__name", "accessor"),
    ],
)
def test_respell_relation_path_answers_none_for_a_path_it_cannot_spell(
    model: type[Model],
    path: str,
    source: "RelationSpelling",
) -> None:
    """A path whose hops are not all relations in the given spelling has no translation.

    The accessor of ``SpParent.card`` is no query name and its query name no
    accessor; an unknown name, a column, a foreign key's ``attname``, a
    ``GenericForeignKey`` (no related model) and a trailing column all stop the
    walk, and the caller compares the path as written.
    """
    assert respell_relation_path(model, path, source=source) is None


_respell_apps = Apps([AppConfig("test_relations_respell", sys.modules[__name__])])


class _RsParent(models.Model):
    """A parent where ``cards`` is the query name of one relation and the accessor of another.

    Django's relation check ``fields.E305`` refuses the pair, so only a project
    that silences it can hold it; the models live in the private
    ``_respell_apps`` registry, so the system checks never see them and no test
    creates their tables (only model metadata is read).
    """

    name: "models.TextField[str, str]" = models.TextField()
    friends: "models.ManyToManyField[_RsParent, models.Model]" = models.ManyToManyField("self")

    class Meta:
        app_label = "test_relations_respell"
        apps = _respell_apps


class _RsCard(models.Model):
    """Reached as ``parent.card``, queried as ``cards``."""

    parent: "models.OneToOneField[_RsParent, _RsParent]" = models.OneToOneField(
        _RsParent,
        on_delete=models.CASCADE,
        related_name="card",
        related_query_name="cards",
    )

    class Meta:
        app_label = "test_relations_respell"
        apps = _respell_apps


class _RsSleeve(models.Model):
    """Reached as ``parent.cards``, queried as ``sleeves``."""

    parent: "models.ForeignKey[_RsParent, _RsParent]" = models.ForeignKey(
        _RsParent,
        on_delete=models.CASCADE,
        related_name="cards",
        related_query_name="sleeves",
    )

    class Meta:
        app_label = "test_relations_respell"
        apps = _respell_apps


def test_respell_relation_path_reads_a_shared_name_in_the_spelling_it_is_given() -> None:
    """``cards`` names ``_RsCard`` as a query name and ``_RsSleeve`` as an accessor.

    The translation never guesses: the spelling a path arrives in picks the
    relation, and ``reverse_relation_by_accessor`` answers only by accessor.
    """
    card_rel = _RsParent._meta.get_field("cards")
    assert card_rel.related_model is _RsCard
    assert respell_relation_path(_RsParent, "cards", source="query") == "card"
    assert respell_relation_path(_RsParent, "cards", source="accessor") == "sleeves"
    assert respell_relation_path(_RsParent, "sleeves", source="query") == "cards"
    assert respell_relation_path(_RsParent, "card", source="accessor") == "cards"
    sleeve_rel = reverse_relation_by_accessor(_RsParent, "cards")
    assert sleeve_rel is not None
    assert sleeve_rel.related_model is _RsSleeve
    assert reverse_relation_by_accessor(_RsParent, "sleeves") is None


def test_field_by_attribute_reads_a_reverse_relation_by_its_accessor_only() -> None:
    """An instance attribute name: a reverse accessor, a field name or ``attname``, nothing else.

    ``cards`` is ``_RsCard``'s query name and ``_RsSleeve``'s accessor, so it names the sleeves;
    ``sleeves`` (a query name only) names nothing, as does ``pk``.
    """
    sleeve_rel = field_by_attribute(_RsParent, "cards")
    assert sleeve_rel is not None
    assert sleeve_rel.related_model is _RsSleeve
    card_rel = field_by_attribute(_RsParent, "card")
    assert card_rel is not None
    assert card_rel.related_model is _RsCard
    assert field_by_attribute(_RsParent, "sleeves") is None
    assert field_by_attribute(_RsParent, "name") is _RsParent._meta.get_field("name")
    venue = RepairTicket._meta.get_field("venue")
    assert field_by_attribute(RepairTicket, "venue_id") is venue
    assert field_by_attribute(RepairTicket, "pk") is None
    assert field_by_attribute(RepairTicket, "nope") is None


def test_respell_relation_path_answers_none_for_a_relation_without_an_accessor() -> None:
    """A symmetrical many-to-many on ``self`` has a reverse relation and no accessor.

    Django's ``ManyToManyRel.get_accessor_name()`` answers ``None`` for it, so
    the query-spelled path has no accessor spelling.
    """
    hidden = next(
        field
        for field in _RsParent._meta.get_fields(include_hidden=True)
        if isinstance(field, models.ManyToManyRel) and field.related_model is _RsParent
    )
    assert hidden.get_accessor_name() is None
    assert respell_relation_path(_RsParent, hidden.name, source="query") is None


# ---------------------------------------------------------------------------
# classify_path: strict, immutable model-path classification.
# ---------------------------------------------------------------------------


def test_classify_path_local_scalar_has_no_hops() -> None:
    """A local column classifies to zero hops with the concrete field as terminal."""
    plan = classify_path(Book, "title")

    assert isinstance(plan, ClassifiedPath)
    assert plan.model is Book
    assert plan.path == "title"
    assert plan.hops == ()
    assert plan.terminal is Book._meta.get_field("title")
    assert plan.first_many_index is None


def test_classify_path_forward_fk_chain_is_row_preserving() -> None:
    """A forward FK chain yields forward_single hops and no many boundary."""
    plan = classify_path(Book, "shelf__branch__name")

    assert [hop.segment for hop in plan.hops] == ["shelf", "branch"]
    assert [hop.kind for hop in plan.hops] == ["forward_single", "forward_single"]
    assert [hop.many_side for hop in plan.hops] == [False, False]

    assert [hop.target_model for hop in plan.hops] == [_Shelf, _Branch]
    assert plan.terminal is _Branch._meta.get_field("name")
    assert plan.first_many_index is None


def test_classify_path_accepts_pk_alias_mid_and_tail() -> None:
    """``pk`` resolves to the model's pk field as a scalar terminal after a FK hop."""
    plan = classify_path(Book, "shelf__pk")

    assert [hop.segment for hop in plan.hops] == ["shelf"]
    assert plan.terminal is _Shelf._meta.pk
    assert plan.first_many_index is None

    deep = classify_path(Book, "shelf__branch__pk")
    assert [hop.segment for hop in deep.hops] == ["shelf", "branch"]
    assert deep.terminal is Branch._meta.pk


def test_classify_path_reverse_fk_is_first_many() -> None:
    """A leading reverse FK is the first many-side boundary."""
    plan = classify_path(Book, "loans__note")

    (hop,) = plan.hops
    assert hop.segment == "loans"
    assert hop.kind == "reverse_many_to_one"
    assert hop.target_model is Loan
    assert hop.many_side is True
    assert plan.first_many_index == 0
    assert plan.terminal is Loan._meta.get_field("note")


def test_classify_path_forward_m2m_is_first_many() -> None:
    """A forward M2M is a many-side hop even where its PathInfo expansion is mixed."""
    plan = classify_path(Book, "genres__name")

    (hop,) = plan.hops
    assert hop.segment == "genres"
    assert hop.kind == "many"
    assert hop.target_model is Genre
    assert hop.many_side is True
    assert plan.first_many_index == 0
    assert plan.terminal is Genre._meta.get_field("name")


def test_classify_path_reverse_m2m_is_first_many() -> None:
    """The reverse side of an M2M is also many-side."""
    plan = classify_path(Genre, "books__title")

    (hop,) = plan.hops
    assert hop.segment == "books"
    assert hop.kind == "many"
    assert hop.target_model is Book
    assert hop.many_side is True
    assert plan.first_many_index == 0


def test_classify_path_generic_relation_is_many_side() -> None:
    """A ``GenericRelation`` is a traversable many-side hop classified ``generic``."""
    plan = classify_path(Branch, "tags__tag")

    (hop,) = plan.hops
    assert hop.segment == "tags"
    assert hop.kind == "generic"
    assert hop.target_model is TaggedItem
    assert hop.many_side is True
    assert plan.first_many_index == 0
    assert plan.terminal is TaggedItem._meta.get_field("tag")


def test_classify_path_reverse_o2o_is_row_preserving() -> None:
    """A reverse O2O is single-valued: reverse_one_to_one, no many boundary."""
    plan = classify_path(Patron, "card__barcode")

    (hop,) = plan.hops
    assert hop.segment == "card"
    assert hop.kind == "reverse_one_to_one"
    assert hop.target_model is MembershipCard
    assert hop.many_side is False
    assert plan.first_many_index is None
    assert plan.terminal is MembershipCard._meta.get_field("barcode")


def test_classify_path_named_reverse_fk_behind_to_one_prefix() -> None:
    """The named production category: a reverse FK behind a to-one prefix.

    ``Loan.book -> Book.loans -> Loan.patron -> Patron.email`` contains NO
    ``ManyToManyField``; the row-multiplying hop is the mid-path reverse FK, so
    ``first_many_index`` MUST be 1, not 0.
    """
    plan = classify_path(Loan, "book__loans__patron__email")

    assert [hop.segment for hop in plan.hops] == ["book", "loans", "patron"]
    assert [hop.kind for hop in plan.hops] == [
        "forward_single",
        "reverse_many_to_one",
        "forward_single",
    ]
    assert [hop.many_side for hop in plan.hops] == [False, True, False]
    assert [hop.target_model for hop in plan.hops] == [Book, Loan, Patron]
    assert plan.terminal is Patron._meta.get_field("email")
    assert plan.first_many_index == 1


_unique_reverse_apps = Apps([AppConfig("test_relations_unique_reverse", sys.modules[__name__])])


class _UrParent(models.Model):
    """A parent reached in reverse by one unique and one ordinary ``ForeignKey``.

    Fakeshop declares no ``ForeignKey(unique=True)``, so these models stand in for
    the unique-reverse hop. They live in the private ``_unique_reverse_apps``
    registry, whose one app config (this module) lets Django wire the reverse
    relations: no installed model gains a reverse relation, ``migrate`` and the
    system checks never see them, and no test creates their tables (only model
    metadata is read).
    """

    name: "models.TextField[str, str]" = models.TextField()

    class Meta:
        app_label = "test_relations_unique_reverse"
        apps = _unique_reverse_apps


class _UrUniqueChild(models.Model):
    """A child whose ``ForeignKey(unique=True)`` gives ``_UrParent`` a single-valued reverse."""

    note: "models.TextField[str, str]" = models.TextField()
    parent: "models.ForeignKey[_UrParent, _UrParent]" = models.ForeignKey(
        _UrParent,
        on_delete=models.CASCADE,
        unique=True,
        related_name="unique_children",
    )

    class Meta:
        app_label = "test_relations_unique_reverse"
        apps = _unique_reverse_apps


class _UrPlainChild(models.Model):
    """A child whose ordinary ``ForeignKey`` gives ``_UrParent`` a many-side reverse."""

    note: "models.TextField[str, str]" = models.TextField()
    parent: "models.ForeignKey[_UrParent, _UrParent]" = models.ForeignKey(
        _UrParent,
        on_delete=models.CASCADE,
        related_name="plain_children",
    )

    class Meta:
        app_label = "test_relations_unique_reverse"
        apps = _unique_reverse_apps


def test_classify_path_unique_reverse_fk_is_row_preserving() -> None:
    """The reverse hop of a ``ForeignKey(unique=True)`` is single-valued.

    ``classify_path`` reads many-ness from ``PathInfo.m2m`` (``not
    field.unique``), so ``_UrParent.unique_children`` keeps its
    ``reverse_many_to_one`` kind yet reports ``many_side`` ``False`` and no many
    boundary, and ``path_traverses_to_many`` answers ``False``: the
    deliberate divergence from a ``relation_kind`` walk documented on
    ``django_strawberry_framework/utils/relations.py::path_traverses_to_many``.
    """
    plan = classify_path(_UrParent, "unique_children__note")

    (hop,) = plan.hops
    assert hop.segment == "unique_children"
    assert hop.kind == "reverse_many_to_one"
    assert hop.target_model is _UrUniqueChild
    assert hop.many_side is False
    assert plan.first_many_index is None
    assert plan.terminal is _UrUniqueChild._meta.get_field("note")
    assert path_traverses_to_many(_UrParent, "unique_children__note") is False
    assert path_traverses_to_many(_UrParent, "unique_children") is False
    assert _segment_walk_traverses_to_many(_UrParent, "unique_children__note") is True


def test_classify_path_plain_reverse_fk_beside_unique_is_first_many() -> None:
    """An ordinary reverse FK on the same parent stays the first many-side boundary.

    The contrast row for the unique reverse hop: ``_UrParent.plain_children``
    has ``PathInfo.m2m`` ``True``, so ``classify_path`` reports ``many_side``
    ``True`` at index 0 and
    ``django_strawberry_framework/utils/relations.py::path_traverses_to_many``
    answers ``True``; uniqueness of the link alone flips the answer.
    """
    plan = classify_path(_UrParent, "plain_children__note")

    (hop,) = plan.hops
    assert hop.segment == "plain_children"
    assert hop.kind == "reverse_many_to_one"
    assert hop.target_model is _UrPlainChild
    assert hop.many_side is True
    assert plan.first_many_index == 0
    assert path_traverses_to_many(_UrParent, "plain_children__note") is True
    assert path_traverses_to_many(_UrParent, "plain_children") is True


def test_classify_path_relation_terminal_is_hop_and_terminal() -> None:
    """A relation reached at the final segment is both the last hop and the terminal."""
    plan = classify_path(Book, "genres")

    (hop,) = plan.hops
    genres_field = Book._meta.get_field("genres")
    assert hop.segment == "genres"
    assert hop.kind == "many"
    assert plan.terminal is genres_field
    assert plan.first_many_index == 0


def test_classify_path_self_referential_forward_chain_is_row_preserving() -> None:
    """A self-FK forward chain of differing depth stays row-preserving."""
    one = classify_path(Decision, "supersedes__question")
    assert [hop.segment for hop in one.hops] == ["supersedes"]
    assert one.hops[0].kind == "forward_single"
    assert one.hops[0].target_model is Decision
    assert one.first_many_index is None

    two = classify_path(Decision, "supersedes__supersedes__question")
    assert [hop.segment for hop in two.hops] == ["supersedes", "supersedes"]
    assert [hop.target_model for hop in two.hops] == [Decision, Decision]
    assert two.first_many_index is None
    assert two.terminal is Decision._meta.get_field("question")


def test_classify_path_self_referential_reverse_fk_is_many() -> None:
    """The reverse side of a self-FK is a many-side hop."""
    plan = classify_path(Decision, "superseded_by_set__question")

    (hop,) = plan.hops
    assert hop.segment == "superseded_by_set"
    assert hop.kind == "reverse_many_to_one"
    assert hop.target_model is Decision
    assert hop.many_side is True
    assert plan.first_many_index == 0


def test_classify_path_unresolvable_segment_raises() -> None:
    """A missing leading segment raises with model, path, and segment named."""
    with pytest.raises(PathResolutionError) as excinfo:
        classify_path(Book, "nonexistent__name")

    err = excinfo.value
    assert err.segment == "nonexistent"
    assert err.field_path == "nonexistent__name"
    assert err.model is Book
    message = str(err)
    assert "library.Book" in message
    assert "nonexistent__name" in message
    assert "nonexistent" in message


def test_classify_path_garbage_tail_after_scalar_raises() -> None:
    """A scalar segment followed by more path components raises."""
    with pytest.raises(PathResolutionError) as excinfo:
        classify_path(Book, "title__nonsense")

    assert excinfo.value.segment == "title"
    assert "title__nonsense" in str(excinfo.value)


def test_classify_path_forward_gfk_traversal_raises() -> None:
    """A forward ``GenericForeignKey`` mid-path raises (no ``path_infos``)."""
    with pytest.raises(PathResolutionError) as excinfo:
        classify_path(TaggedItem, "content_object__x")

    assert excinfo.value.segment == "content_object"
    assert "library.TaggedItem" in str(excinfo.value)


def test_classify_path_bare_forward_gfk_raises() -> None:
    """A bare forward ``GenericForeignKey`` is neither scalar nor traversable."""
    with pytest.raises(PathResolutionError) as excinfo:
        classify_path(TaggedItem, "content_object")

    assert excinfo.value.segment == "content_object"


def test_classify_path_non_string_path_raises_typed_path_error() -> None:
    """A non-string path is rejected through the path error contract before any split."""
    with pytest.raises(PathResolutionError):
        # basedpyright: the non-str path is the hostile input under test; classify_path types the
        # parameter as str
        classify_path(Book, object())  # pyright: ignore[reportArgumentType]


def test_path_resolution_error_is_configuration_family() -> None:
    """``PathResolutionError`` is catchable as ConfigurationError and the base."""
    err = PathResolutionError(Book, "loans__x", "x")
    assert isinstance(err, ConfigurationError)
    assert isinstance(err, DjangoStrawberryFrameworkError)


def test_relation_path_hop_and_classified_path_are_frozen() -> None:
    """The plan records are immutable frozen dataclasses."""
    hop = RelationPathHop(segment="s", kind="many", target_model=Book, many_side=True)
    with pytest.raises(FrozenInstanceError):
        # basedpyright: a write to the frozen dataclass is the rejected operation under test
        hop.segment = "other"  # pyright: ignore[reportAttributeAccessIssue]

    plan = classify_path(Book, "title")
    with pytest.raises(FrozenInstanceError):
        # basedpyright: a write to the frozen dataclass is the rejected operation under test
        plan.path = "other"  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize(
    ("model", "path"),
    [
        (Book, "title"),
        (Book, "shelf__branch__name"),
        (Book, "shelf__pk"),
        (Book, "loans__note"),
        (Book, "genres__name"),
        (Genre, "books__title"),
        (Branch, "tags__tag"),
        (Patron, "card__barcode"),
        (Loan, "book__loans__patron__email"),
        (Decision, "supersedes__supersedes__question"),
        (Decision, "superseded_by_set__question"),
        (_UrParent, "unique_children__note"),
        (_UrParent, "plain_children__note"),
    ],
)
def test_classify_path_first_many_matches_django_oracle(model: type[Model], path: str) -> None:
    """``first_many_index is not None`` matches Django's own duplicate oracle.

    ``lookup_spawns_duplicates`` is imported in the TEST ONLY - it must never
    appear in production code.
    """
    spawns = classify_path(model, path).first_many_index is not None
    assert spawns == lookup_spawns_duplicates(model._meta, path)


# ---------------------------------------------------------------------------
# _walk_lookup_expr: transform + lookup validation, separate from paths.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lookup_expr", "lookup_name"),
    [
        ("icontains", "IContains"),
        ("exact", "Exact"),
        ("in", "In"),
        ("isnull", "IsNull"),
        ("gte", "GreaterThanOrEqual"),
    ],
)
def test_walk_lookup_expr_plain_lookups_on_scalar(lookup_expr: str, lookup_name: str) -> None:
    """A plain final lookup on a scalar terminal resolves to its lookup class."""
    terminal = Book._meta.get_field("title")
    resolved = _walk_lookup_expr(terminal, lookup_expr).lookup
    assert resolved.__name__ == lookup_name


@pytest.mark.parametrize(
    ("lookup_expr", "expected"),
    [
        # ``date`` -> ``DateField``, ``year`` -> ``IntegerField``, then ``gte`` resolves
        # as the integer lookup against the year transform's output.
        pytest.param("date__year__gte", "YearGte", id="transform_chain_advances_output_field"),
        # ``date`` is a transform, not a lookup: Django treats a path ending on a
        # transform as an implicit ``exact`` on the transform output.
        pytest.param("date", "Exact", id="trailing_transform_implies_exact"),
    ],
)
def test_walk_lookup_expr_resolves_through_transforms(lookup_expr: str, expected: str) -> None:
    """A lookup path validates through each transform's output field.

    ``Decision.created_date`` is a ``DateTimeField``; the returned lookup class is
    the one resolved on the last transform's output.
    """
    terminal = Decision._meta.get_field("created_date")
    resolved = _walk_lookup_expr(terminal, lookup_expr).lookup
    assert resolved.__name__ == expected


def test_walk_lookup_expr_invalid_final_lookup_raises() -> None:
    """An unknown final lookup on a valid terminal raises with message content."""
    terminal = Book._meta.get_field("title")
    with pytest.raises(LookupValidationError) as excinfo:
        _walk_lookup_expr(terminal, "not_a_lookup")

    err = excinfo.value
    assert err.part == "not_a_lookup"
    assert err.lookup_expr == "not_a_lookup"
    assert err.terminal is terminal
    message = str(err)
    assert "not_a_lookup" in message
    assert "title" in message


def test_walk_lookup_expr_invalid_mid_chain_transform_raises() -> None:
    """An unresolvable non-final transform raises naming the offending part."""
    terminal = Decision._meta.get_field("created_date")
    with pytest.raises(LookupValidationError) as excinfo:
        _walk_lookup_expr(terminal, "bogus__gte")

    assert excinfo.value.part == "bogus"
    assert "bogus__gte" in str(excinfo.value)


@pytest.mark.parametrize(
    ("lookup_expr", "lookup_class"),
    [("isnull", RelatedIsNull), ("exact", RelatedExact), ("in", RelatedIn)],
)
def test_walk_lookup_expr_relation_descriptor_terminal(
    lookup_expr: str,
    lookup_class: type[Lookup[object]],
) -> None:
    """A relation-descriptor terminal resolves relation lookups (isnull/exact/in).

    A reverse-FK descriptor (``Book.loans`` -> ``ManyToOneRel``) answers
    ``get_lookup`` with the ``Related*`` lookup family.
    """
    terminal = Book._meta.get_field("loans")
    resolved = _walk_lookup_expr(terminal, lookup_expr).lookup
    assert resolved is lookup_class


def test_walk_lookup_expr_forward_m2m_terminal_isnull() -> None:
    """A forward M2M descriptor terminal resolves ``isnull`` to a lookup class."""
    terminal = Book._meta.get_field("genres")
    resolved = _walk_lookup_expr(terminal, "isnull").lookup
    assert resolved.__name__ == "IsNull"


def test_walk_lookup_expr_empty_expr_raises() -> None:
    """An empty lookup expression raises."""
    terminal = Book._meta.get_field("title")
    with pytest.raises(LookupValidationError) as excinfo:
        _walk_lookup_expr(terminal, "")

    assert excinfo.value.lookup_expr == ""


def test_walk_lookup_expr_empty_part_raises() -> None:
    """A trailing ``__`` (empty part) raises."""
    terminal = Book._meta.get_field("title")
    with pytest.raises(LookupValidationError) as excinfo:
        _walk_lookup_expr(terminal, "date__")

    assert excinfo.value.part == ""


def test_lookup_validation_error_is_configuration_family() -> None:
    """``LookupValidationError`` is catchable as ConfigurationError and the base."""
    err = LookupValidationError(Book._meta.get_field("title"), "x", "x")
    assert isinstance(err, ConfigurationError)
    assert isinstance(err, DjangoStrawberryFrameworkError)


def test_lookup_validation_error_labels_unnamed_terminal_by_type() -> None:
    """A terminal without a ``name`` falls back to its type name in the message."""
    err = LookupValidationError(object(), "x", "x")
    assert "object" in str(err)


# ---------------------------------------------------------------------------
# path_traverses_to_many: identical answers to the segment-walk oracle.
# ---------------------------------------------------------------------------


def _segment_walk_traverses_to_many(model: type[Model], field_path: str) -> bool:
    """The segment-by-segment walk, kept here as the compatibility oracle.

    Used ONLY to prove the ``classify_path``-based ``path_traverses_to_many``
    returns identical booleans across the hostile-path matrix below.
    """
    current: object = model
    for segment in field_path.split("__"):
        try:
            field = call_method(read_attr(current, "_meta"), "get_field", segment)
        except FieldDoesNotExist:
            return False
        if not getattr(field, "is_relation", False):
            return False
        if is_many_side_relation_kind(relation_kind(field)):
            return True
        related = read_attr(field, "related_model", None)
        if related is None:
            return False
        current = related
    return False


# Frozen expected answers: what the segment walk returns for each path.
_TRAVERSES_MATRIX = [
    # valid to-one / scalar -> False
    (Book, "title", False),
    (Book, "shelf__branch__name", False),
    (Book, "shelf__pk", False),
    (Patron, "card__barcode", False),
    (Decision, "supersedes__supersedes__question", False),
    (Book, "shelf__code", False),
    (Genre, "name", False),
    (Branch, "city", False),
    (Book, "shelf__branch", False),
    (Book, "shelf", False),
    (Patron, "card", False),
    # valid to-many -> True
    (Book, "loans__note", True),
    (Book, "genres__name", True),
    (Genre, "books__title", True),
    (Branch, "tags__tag", True),
    (Loan, "book__loans__patron__email", True),
    (Decision, "superseded_by_set__question", True),
    (Branch, "shelves__code", True),
    (Book, "genres", True),
    (Book, "loans", True),
    (Book, "shelf__branch__shelves__code", True),
    # unresolvable head -> False
    (Branch, "does_not_exist", False),
    (Book, "nonexistent__name", False),
    # garbage tail after scalar -> False
    (Book, "shelf__nope", False),
    (Book, "title__nonsense", False),
    # forward GenericForeignKey -> False (related_model is None)
    (TaggedItem, "content_object", False),
    (TaggedItem, "content_object__x", False),
    # many-then-garbage -> True (the relations before the garbage answer)
    (Book, "genres__nonexistent", True),
    (Book, "loans__nonexistent__x", True),
    (Book, "genres__name__icontains", True),
    (Loan, "book__genres__nonsense", True),
]


@pytest.mark.parametrize(("model", "path", "expected"), _TRAVERSES_MATRIX)
def test_path_traverses_to_many_matches_the_segment_walk(
    model: type[Model],
    path: str,
    *,
    expected: bool,
) -> None:
    """``path_traverses_to_many`` returns the frozen segment-walk answer for every path."""
    assert path_traverses_to_many(model, path) is expected
    # And it agrees with the segment walk executed live in-process.
    assert path_traverses_to_many(model, path) is _segment_walk_traverses_to_many(model, path)


def test_path_traverses_to_many_past_a_unique_reverse_fk_is_row_preserving() -> None:
    """A path that stops resolving past a unique reverse foreign key fans nothing out.

    ``classify_path`` refuses the tail, so the relations before it answer, each by
    ``PathInfo.m2m`` as on a path that resolves. The plain reverse key beside it fans out.
    """
    with pytest.raises(PathResolutionError):
        _ = classify_path(_UrParent, "unique_children__nonexistent")
    assert path_traverses_to_many(_UrParent, "unique_children__nonexistent") is False
    assert path_traverses_to_many(_UrParent, "plain_children__nonexistent") is True


def test_path_traverses_to_many_is_cached() -> None:
    """Repeated checks reuse the bounded metadata cache."""
    relations_module._path_traverses_to_many_cached.cache_clear()
    try:
        assert path_traverses_to_many(Branch, "shelves__code") is True
        assert path_traverses_to_many(Branch, "shelves__code") is True
        info = relations_module._path_traverses_to_many_cached.cache_info()
        assert info.misses == 1
        assert info.hits == 1
    finally:
        relations_module._path_traverses_to_many_cached.cache_clear()


def test_classify_path_cached_wrapper_shares_bounded_cache() -> None:
    """``_classify_path_cached`` caches the frozen plan keyed on model + path."""
    _classify_path_cached.cache_clear()
    try:
        first = _classify_path_cached(Book, "genres__name")
        second = _classify_path_cached(Book, "genres__name")
        assert first is second
        info = _classify_path_cached.cache_info()
        assert info.misses == 1
        assert info.hits == 1
    finally:
        _classify_path_cached.cache_clear()


def test_classify_path_public_returns_fresh_equal_plans() -> None:
    """The public classifier returns equal immutable metadata in a fresh plan each call."""
    first = classify_path(Book, "title")
    second = classify_path(Book, "title")
    # Uncached: a fresh frozen plan each call (equal but distinct objects).
    assert first == second
    assert first is not second


@pytest.mark.parametrize(
    ("model", "name", "expected"),
    [
        pytest.param(Book, "id", True, id="auto-key"),
        pytest.param(Book, "title", False, id="plain-column"),
        pytest.param(PatronProfile, "patron", True, id="one-to-one-key"),
        pytest.param(PatronProfile, "address_2", False, id="one-to-one-owner-column"),
        pytest.param(LendingDesk, "id", True, id="inherited-parent-key"),
        pytest.param(LendingDesk, "venue_ptr", True, id="parent-link"),
        pytest.param(LendingDesk, "window_count", False, id="child-column"),
        pytest.param(SelfServeDesk, "venue_ptr", True, id="grandparent-link"),
        pytest.param(SelfServeDesk, "lendingdesk_ptr", True, id="grandchild-link"),
        pytest.param(SelfServeDesk, "kiosk_code", False, id="grandchild-column"),
        pytest.param(RpCompositeParent, "tenant_id", True, id="composite-member"),
        pytest.param(RpCompositeParent, "code", True, id="composite-second-member"),
        pytest.param(RpCompositeParent, "pk", True, id="composite-key-field"),
        pytest.param(RpCompositeParent, "label", False, id="composite-owner-column"),
    ],
)
def test_is_row_key_column_names_every_column_of_a_primary_key(
    model: type[Model],
    name: str,
    *,
    expected: bool,
) -> None:
    """A column is a row key when it is the key itself or a member of a ``CompositePrimaryKey``.

    A composite member carries ``primary_key=False``, so the flag alone cannot name it; the
    key a multi-table child inherits and its parent links are keys of their own tables.
    """
    column = model._meta.get_field(name)
    assert isinstance(column, models.Field)
    assert is_row_key_column(column) is expected


@pytest.mark.parametrize(
    ("declaring", "name", "expected"),
    [
        pytest.param(Venue, "id", True, id="ancestor-key"),
        pytest.param(SelfServeDesk, "lendingdesk_ptr", False, id="descendant-link"),
        pytest.param(Book, "id", False, id="unrelated-key"),
    ],
)
def test_holds_row_primary_key_reads_only_the_keys_a_row_inherits(
    declaring: type[Model],
    name: str,
    *,
    expected: bool,
) -> None:
    """A ``LendingDesk`` row holds its ``Venue`` key, and no key of a model it does not derive from."""
    assert holds_row_primary_key(declaring._meta.get_field(name), LendingDesk) is expected


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        pytest.param(Book, ("id",), id="auto-key"),
        pytest.param(PatronProfile, ("patron",), id="one-to-one-key"),
        pytest.param(LendingDesk, ("id", "venue_ptr"), id="child"),
        pytest.param(SelfServeDesk, ("id", "venue_ptr", "lendingdesk_ptr"), id="grandchild"),
        pytest.param(LnkGrand, ("id", "lnkleft_ptr", "lnkboth_ptr"), id="two-parent-grandchild"),
        pytest.param(LnkOwnKeyChild, ("code", "lnkownkey_ptr"), id="own-key-grandchild"),
        pytest.param(LnkBooth, ("id", "site"), id="parent-link-off-an-abstract-base"),
        pytest.param(RpCompositeParent, ("pk",), id="composite-key"),
    ],
)
def test_row_key_names_lists_every_name_a_row_holds_its_key_under(
    model: type[Model],
    expected: tuple[str, ...],
) -> None:
    """A multi-table child holds its key under each parent link and the root's key name.

    A parent whose key a link on the way does not store, a second parent's or one beside a
    key of its own, is left out.
    """
    assert row_key_names(model) == expected


@pytest.mark.parametrize(
    ("model", "path", "expected"),
    [
        pytest.param(Book, "shelf_id", ("shelf",), id="column"),
        pytest.param(Book, "shelf__branch_id", ("shelf__branch",), id="crossed-column"),
        pytest.param(Book, "shelf__pk", ("shelf__id",), id="crossed-pk"),
        pytest.param(Book, "shelf_id__pk", ("shelf__id",), id="pk-past-a-column"),
        pytest.param(PatronProfile, "pk", ("patron",), id="one-to-one-key"),
        pytest.param(PatronProfile, "pk__pk", ("patron__id",), id="pk-past-a-key"),
        pytest.param(LendingDesk, "pk", ("id", "venue_ptr"), id="child"),
        pytest.param(RpCompositeParent, "pk", ("pk",), id="composite-key"),
        pytest.param(Book, "shelf__code", ("shelf__code",), id="own-names"),
        pytest.param(Book, "title__pk", ("title__pk",), id="pk-past-a-scalar"),
        pytest.param(Book, "unknown__pk", ("unknown__pk",), id="unknown-name"),
    ],
)
def test_field_name_paths_spells_each_segment_by_its_field_name(
    model: type[Model],
    path: str,
    expected: tuple[str, ...],
) -> None:
    """``pk`` and a relation's column read as the field they name; any other segment is kept."""
    assert field_name_paths(model, path) == expected


def test_the_model_root_answers_typed_or_lenient_at_every_helper() -> None:
    """The bare ``Model`` root carries no ``_meta``: strict helpers refuse typed, lenient ones answer empty.

    ``classify_path`` raises ``PathResolutionError`` and ``require_relation_path`` the
    ``ConfigurationError`` naming the offending segment, as they do for a segment no
    model carries; the lenient readers (``leading_relation_hops``,
    ``path_traverses_to_many``, ``relation_path_target``, ``respell_relation_path``,
    ``relation_path_fields``, ``reverse_relation_by_accessor``) answer their empty
    verdict, ``descendant_relation_path`` leaves the path as written (the root is an
    ancestor of every reached model), and the key readers answer no key at all.
    """
    with pytest.raises(PathResolutionError):
        _ = classify_path(Model, "id")
    with pytest.raises(PathResolutionError):
        _ = classify_path(Model, "pk")
    assert leading_relation_hops(Model, "id") == ()
    assert path_traverses_to_many(Model, "id") is False
    assert relation_path_target(Model, "id") is None
    with pytest.raises(ConfigurationError, match="not a relation"):
        _ = require_relation_path(("FilterSet", "RelatedFilter"), object, "hop", "id", Model)
    assert descendant_relation_path(Book, "shelf", Model) == "shelf"
    assert descendant_relation_path(Model, "shelf", Shelf) == "shelf"
    assert reverse_relation_by_accessor(Model, "book_set") is None
    assert respell_relation_path(Model, "id", source="query") is None
    assert relation_path_fields(Model, "id", source="query") == ()
    assert field_named_path(Model, "shelf__pk") == "shelf__pk"
    assert row_key_names(Model) == ()
    assert written_model_field(Model, "id") is None
    assert written_model_field(Model, "pk") is None
    assert choice_key_field(Model, None) is None
    assert choice_key_field(Model, "id") is None


def test_a_pk_less_abstract_model_keeps_its_pk_segment_and_names_no_key() -> None:
    """A pk-less abstract model names no key: ``pk`` segments stay as written, no key names answer.

    ``classify_path`` still answers a plan for ``pk`` (its terminal is ``None``, the
    one case the strict classifier admits, so an abstract base set can publish the
    ``pk`` path its concrete subclasses resolve), while the key readers that must
    name the key's field answer their empty verdict instead of reading a missing
    field's name.
    """
    assert classify_path(TimeStampedModel, "pk").terminal is None
    assert field_named_path(TimeStampedModel, "pk") == "pk"
    assert field_name_paths(TimeStampedModel, "pk") == ()
    assert row_key_names(TimeStampedModel) == ()
    assert written_model_field(TimeStampedModel, "pk") is None
    assert choice_key_field(TimeStampedModel, None) is None


def test_generated_column_source_answers_none_for_a_column_naming_no_field() -> None:
    """A bound column whose name its model carries no field for is no generated column."""
    title = Book._meta.get_field("title")
    assert isinstance(title, models.Field)
    ghost: ConcreteField = title.clone()
    ghost.model = Book
    ghost.name = "nope"
    assert generated_column_source(ghost) is None
    rooted: ConcreteField = title.clone()
    rooted.model = Model
    assert generated_column_source(rooted) is None


def test_relation_bool_none_value_falls_back_to_default() -> None:
    """A None-valued attribute in relation_bool adopts the provided default."""
    field_with_none = SimpleNamespace(flag=None)
    assert relation_bool(field_with_none, "flag", default=True) is True
    assert relation_bool(field_with_none, "flag", default=False) is False


def test_traversable_relation_probe_handles_a_false_flag() -> None:
    """A field whose relation flag is false is untraversable."""
    assert _is_traversable_relation(SimpleNamespace(is_relation=False)) is False


def test_lookup_validation_rejects_a_non_string_expression() -> None:
    """A non-string ``lookup_expr`` is a typed lookup error, rendered truthfully."""
    with pytest.raises(LookupValidationError) as excinfo:
        # basedpyright: the non-str lookup expression is the input under test;
        # _walk_lookup_expr types the parameter as str
        _walk_lookup_expr(Book._meta.get_field("title"), 123)  # pyright: ignore[reportArgumentType]
    assert str(excinfo.value) == (
        "Invalid lookup expression 123 for terminal title: part 123 is not a valid "
        "transform or lookup."
    )


def test_many_path_probe_rejects_a_non_string_path() -> None:
    """A non-string path is not many-side rather than an error out of the probe."""
    # basedpyright: the non-str path is the hostile input under test; path_traverses_to_many types
    # the parameter as str
    assert path_traverses_to_many(Book, 123) is False  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    (
        "owner",
        "field_name",
        "carriers",
        "targets",
    ),
    [
        (
            "LnkPairChild",
            "parent",
            ("p_tenant", "p_code"),
            ("tenant", "code"),
        ),
        (
            "LnkParent",
            "pair_children",
            ("p_tenant", "p_code"),
            ("tenant", "code"),
        ),
        (
            "LnkParent",
            "column_children",
            ("p_id",),
            ("id",),
        ),
        (
            "LnkParent",
            "slug_children",
            ("parent_id",),
            ("slug",),
        ),
        (
            "Book",
            "shelf",
            ("shelf_id",),
            ("id",),
        ),
        (
            "Patron",
            "card",
            ("patron_id",),
            ("id",),
        ),
        (
            "Branch",
            "tags",
            ("object_id",),
            ("id",),
        ),
        (
            "Book",
            "genres",
            ("book_id",),
            ("id",),
        ),
        (
            "Genre",
            "books",
            ("genre_id",),
            ("id",),
        ),
        (
            "LnkParent",
            "tags",
            ("parent_id",),
            ("slug",),
        ),
        (
            "LnkTag",
            "parents",
            ("tag_id",),
            ("code",),
        ),
        (
            "TaggedItem",
            "content_object",
            (),
            (),
        ),
        (
            "Book",
            "title",
            (),
            (),
        ),
    ],
    ids=[
        "forward_two_column_fo",
        "reverse_two_column_fo",
        "reverse_one_column_fo",
        "reverse_to_field_fk",
        "forward_fk",
        "reverse_o2o",
        "generic_relation",
        "forward_m2m",
        "reverse_m2m",
        "forward_to_field_through_m2m",
        "reverse_to_field_through_m2m",
        "generic_foreign_key",
        "non_relation",
    ],
)
def test_relation_link_reads_the_link_column_pairs(
    owner: str,
    field_name: str,
    carriers: tuple[str, ...],
    targets: tuple[str, ...],
) -> None:
    """``relation_link`` answers a link's carrier / target columns from either side.

    A forward link answers from itself, a reverse descriptor from its forward
    ``.field``, and an M2M hop in either direction from its through table's FK
    onto the source model; a ``GenericForeignKey`` and a non-relation carry no
    pairs.
    """
    model = {
        "LnkPairChild": LnkPairChild,
        "LnkParent": LnkParent,
        "LnkTag": LnkTag,
        "Book": Book,
        "Patron": Patron,
        "Branch": Branch,
        "Genre": Genre,
        "TaggedItem": TaggedItem,
    }[owner]
    link = relation_link(model._meta.get_field(field_name))
    assert link.carrier_attnames == carriers
    assert link.target_attnames == targets


@pytest.mark.parametrize(
    "double",
    [
        SimpleNamespace(local_related_fields=(), foreign_related_fields=()),
        SimpleNamespace(field=SimpleNamespace(local_related_fields=None)),
        SimpleNamespace(field=None),
    ],
    ids=["empty_sides", "reverse_link_without_pairs", "no_link"],
)
def test_relation_link_answers_empty_for_malformed_links(double: SimpleNamespace) -> None:
    """A link shape the reader cannot pair column-for-column answers no pairs."""
    link = relation_link(double)
    assert link.carriers == ()
    assert link.targets == ()


@pytest.mark.parametrize(
    ("owner", "field_name", "expected"),
    [
        ("Book", "shelf", True),
        ("MembershipCard", "patron", True),
        ("LnkSlugChild", "parent", True),
        ("LnkColumnChild", "parent", False),
        ("LnkPairChild", "parent", False),
        ("Patron", "card", False),
        ("Book", "genres", False),
        ("Branch", "tags", False),
        ("TaggedItem", "content_object", False),
    ],
    ids=[
        "fk",
        "o2o",
        "to_field_fk",
        "one_column_fo",
        "two_column_fo",
        "reverse_o2o",
        "m2m",
        "generic_relation",
        "generic_foreign_key",
    ],
)
def test_is_single_column_foreign_key(owner: str, field_name: str, *, expected: bool) -> None:
    """Only a forward ``ForeignKey`` / ``OneToOneField`` is a one-column link."""
    model = {
        "Book": Book,
        "MembershipCard": MembershipCard,
        "LnkSlugChild": LnkSlugChild,
        "LnkColumnChild": LnkColumnChild,
        "LnkPairChild": LnkPairChild,
        "Patron": Patron,
        "Branch": Branch,
        "TaggedItem": TaggedItem,
    }[owner]
    assert is_single_column_foreign_key(model._meta.get_field(field_name)) is expected


def _reverse_generic_relation() -> object:
    """Return the reverse ``GenericRel`` a ``GenericRelation`` adds to its generic-key model.

    A ``related_query_name`` makes the reverse descriptor visible in the
    generic-key model's ``_meta.get_fields()``; its link pairs read the
    ``object_id`` column against the holder's primary key.
    """
    return RpGenericTag._meta.get_field("holder")


@pytest.mark.parametrize(
    ("field", "carriers"),
    [
        (lambda: LnkPairChild._meta.get_field("parent"), ("p_tenant", "p_code")),
        (lambda: LnkColumnChild._meta.get_field("parent"), ("p_id",)),
        (lambda: LnkSlugChild._meta.get_field("parent"), None),
        (lambda: LnkParent._meta.get_field("pair_children"), None),
        (lambda: Branch._meta.get_field("tags"), None),
        (_reverse_generic_relation, None),
        (lambda: TaggedItem._meta.get_field("content_object"), None),
        (lambda: Book._meta.get_field("genres"), None),
        (lambda: Book._meta.get_field("title"), None),
    ],
    ids=[
        "two_column_fo",
        "one_column_fo",
        "to_field_fk",
        "reverse_fo",
        "generic_relation",
        "reverse_generic_relation",
        "generic_foreign_key",
        "m2m",
        "non_relation",
    ],
)
def test_carrier_backed_link_answers_only_a_forward_foreign_object(
    field: Callable[[], object],
    carriers: tuple[str, ...] | None,
) -> None:
    """Only a forward ``ForeignObject`` that is not a ``ForeignKey`` is carrier-backed.

    Its link is its carrier / target pairs. A ``ForeignKey`` has a column of its
    own, and a reverse descriptor (the reverse ``GenericRel`` included, although
    ``relation_link`` reads ``object_id`` pairs off it) belongs to the field on
    the other model.
    """
    link = carrier_backed_link(field())
    assert (None if link is None else link.carrier_attnames) == carriers


@pytest.mark.parametrize(
    ("field", "carriers"),
    [
        (lambda: LnkPairChild._meta.get_field("parent"), ("p_tenant", "p_code")),
        (lambda: LnkSlugObjectChild._meta.get_field("parent"), ("p_slug",)),
        (lambda: LnkSlugChild._meta.get_field("parent"), ("parent_id",)),
        (lambda: LnkColumnChild._meta.get_field("parent"), None),
        (lambda: RpCompositeChild._meta.get_field("parent"), ("parent_tenant_id", "parent_code")),
        (lambda: Book._meta.get_field("shelf"), None),
        (lambda: MembershipCard._meta.get_field("patron"), None),
        (lambda: LnkParent._meta.get_field("pair_children"), None),
        (lambda: TaggedItem._meta.get_field("content_object"), None),
        (lambda: Book._meta.get_field("genres"), None),
        (lambda: Book._meta.get_field("title"), None),
    ],
    ids=[
        "two_column_fo",
        "one_column_fo_non_pk",
        "to_field_fk",
        "one_column_fo_pk",
        "composite_pk_members_fo",
        "fk",
        "o2o",
        "reverse_fo",
        "generic_foreign_key",
        "m2m",
        "non_relation",
    ],
)
def test_non_pk_forward_link_answers_only_links_keyed_by_other_columns(
    field: Callable[[], object],
    carriers: tuple[str, ...] | None,
) -> None:
    """Only a forward single-valued link whose targets are not the related pk answers its pairs.

    Django trims ``<relation>__pk`` to the carrier column of a link onto the
    related pk, so only the others need a correlation of their own. A link over
    every member of a ``CompositePrimaryKey`` is one of the others: its targets are
    the members, never the single pk field, and Django keeps the join for
    ``<relation>__pk``.
    """
    link = non_pk_forward_link(field())
    assert (None if link is None else link.carrier_attnames) == carriers


def test_non_pk_forward_link_refuses_an_unresolved_related_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forward link names a resolved model; an unresolved ``"app.Model"`` string is a ``TypeError``."""
    field = LnkSlugChild._meta.get_field("parent")
    monkeypatch.setitem(vars(field), "related_model", "optimizer.LnkSlugParent")
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        non_pk_forward_link(field)


@pytest.mark.parametrize(
    ("field", "key"),
    [
        (lambda: LnkSlugChild._meta.get_field("parent"), "slug"),
        (lambda: LnkParent._meta.get_field("tags"), "code"),
        (lambda: Book._meta.get_field("shelf"), None),
        (lambda: MembershipCard._meta.get_field("patron"), None),
        (lambda: Book._meta.get_field("genres"), None),
        (lambda: LnkParent._meta.get_field("slug_children"), None),
        (lambda: Book._meta.get_field("title"), None),
    ],
    ids=[
        "to_field_fk",
        "to_field_through_m2m",
        "fk",
        "o2o",
        "m2m",
        "reverse_fk",
        "non_relation",
    ],
)
def test_non_pk_relation_key_attname_names_the_stored_column_only_when_not_the_pk(
    field: Callable[[], object],
    key: str | None,
) -> None:
    """A write through a relation stores the column its link references; only a non-pk one is named.

    The ``to_field`` FK stores the parent's ``slug``; the ``LnkParent.tags`` through row
    stores the tag's ``code`` (its target-side key's ``to_field``); a pk-keyed FK,
    OneToOne and auto-through M2M store the pk, and a reverse relation or a column
    writes no key.
    """
    assert non_pk_relation_key_attname(field()) == key


@pytest.mark.parametrize(
    ("model", "field_path", "expected"),
    [
        (LnkPairChild, "parent", ("p_tenant", "p_code")),
        (LnkColumnChild, "parent", ("p_id",)),
        (LnkParent, "pair_children__parent", ("pair_children__p_tenant", "pair_children__p_code")),
        (LnkSlugChild, "parent", ("parent",)),
        (LnkPairChild, "parent__label", ("parent__label",)),
        (LnkPairChild, "pk", ("pk",)),
        (Book, "shelf__branch", ("shelf__branch",)),
    ],
    ids=[
        "two_column_fo",
        "one_column_fo",
        "fo_behind_a_relation",
        "to_field_fk",
        "column_past_a_fo",
        "pk",
        "fk_chain",
    ],
)
def test_order_column_paths_expands_only_a_terminal_foreign_object(
    model: type[Model],
    field_path: str,
    expected: tuple[str, ...],
) -> None:
    """A path ending on a carrier-backed link orders by its carriers; any other path is itself.

    The carriers keep the relations the path crosses before the link, in link
    order.
    """
    terminal = classify_path(model, field_path).terminal
    assert order_column_paths(field_path, terminal) == expected


@pytest.mark.parametrize(
    "double",
    [
        SimpleNamespace(many_to_many=True, through=None, remote_field=None),
        SimpleNamespace(many_to_many=True, is_relation=True, through=Book),
    ],
    ids=["no_through_model", "no_path_infos"],
)
def test_m2m_through_link_answers_empty_without_a_through_link(double: SimpleNamespace) -> None:
    """An M2M hop whose through FKs do not resolve has no link pairs."""
    assert relation_link(double).carriers == ()
    assert m2m_through_link_fields(double) == (None, None)


@pytest.mark.parametrize(
    ("lookup_expr", "lookup_class"),
    [
        ("lower", Exact),
        ("lower__exact", Exact),
        ("lower__icontains", IContains),
        ("lower__lower__exact", Exact),
    ],
    ids=[
        "trailing-transform-implies-exact",
        "exact",
        "icontains",
        "chained-transforms",
    ],
)
def test_walk_lookup_expr_output_less_transform_resolves_through_the_column(
    lookup_expr: str,
    lookup_class: type[Lookup[object]],
) -> None:
    """A transform declaring no output field resolves its lookup as Django's ORM does.

    ``Lower`` takes its output field from the expression it wraps; the walk
    wraps the terminal's column, so ``Lower`` outputs a ``TextField`` and the
    next part resolves against it, exactly as ``title__<lookup_expr>`` compiles.
    """
    terminal = Book._meta.get_field("title")
    with register_lookup(TextField, Lower):
        resolved = _walk_lookup_expr(terminal, lookup_expr).lookup
    assert resolved is lookup_class


@pytest.mark.parametrize(
    ("lookup_expr", "part"),
    [("lower__bogus", "bogus"), ("lower__bogus__exact", "bogus")],
    ids=["final-part", "mid-chain-part"],
)
def test_walk_lookup_expr_unknown_part_after_output_less_transform_raises(
    lookup_expr: str,
    part: str,
) -> None:
    """A name the transform's resolved output field does not know is a typed rejection."""
    terminal = Book._meta.get_field("title")
    with register_lookup(TextField, Lower), pytest.raises(LookupValidationError) as excinfo:
        _walk_lookup_expr(terminal, lookup_expr)
    assert excinfo.value.part == part
    assert excinfo.value.lookup_expr == lookup_expr


@pytest.mark.parametrize(
    ("lookup_expr", "lookup_class"),
    [("a__b", KeyTransformExact), ("a__b__icontains", KeyTransformIContains)],
    ids=["trailing-key-implies-exact", "icontains"],
)
def test_walk_lookup_expr_nested_json_keys_resolve_key_transform_lookups(
    lookup_expr: str,
    lookup_class: type[Lookup[object]],
) -> None:
    """Nested ``JSONField`` keys validate to the key-transform lookup Django compiles.

    Each key is a ``KeyTransform`` whose output field is the ``JSONField`` its
    column carries, so the next key and the final lookup resolve against it.
    """
    terminal = ScalarSpecimen._meta.get_field("payload")
    assert _walk_lookup_expr(terminal, lookup_expr).lookup is lookup_class


@pytest.mark.parametrize(
    ("lookup_expr", "lookup_class"),
    [("exact", RelatedExact), ("isnull", RelatedIsNull)],
    ids=["exact", "isnull"],
)
def test_walk_lookup_expr_forward_fk_column_answers_related_lookups(
    lookup_expr: str,
    lookup_class: type[Lookup[object]],
) -> None:
    """A forward FK's column keeps the FK as its output field, so lookups stay relational.

    The column's output field is the terminal itself, never the target primary
    key, matching the column Django's ORM filters a relation through.
    """
    terminal = Book._meta.get_field("shelf")
    assert _walk_lookup_expr(terminal, lookup_expr).lookup is lookup_class


@pytest.mark.parametrize(
    ("field", "column"),
    [
        (lambda: Book._meta.pk, lambda: Book._meta.pk),
        (lambda: PatronProfile._meta.pk, lambda: Patron._meta.pk),
        (lambda: LendingDesk._meta.pk, lambda: Venue._meta.pk),
        (lambda: SelfServeDesk._meta.pk, lambda: Venue._meta.pk),
        (
            lambda: PatronProfile._meta.get_field("favorite_genre"),
            lambda: Genre._meta.get_field("name"),
        ),
        (lambda: Patron._meta.get_field("profile"), lambda: Patron._meta.get_field("profile")),
        (lambda: RpCompositeParent._meta.pk, lambda: RpCompositeParent._meta.pk),
    ],
    ids=[
        "plain_pk",
        "one_to_one_pk",
        "parent_link",
        "grandchild_parent_link_chain",
        "to_field_column",
        "reverse_relation",
        "composite_pk",
    ],
)
def test_stored_value_link_follows_each_key_to_the_column_storing_its_value(
    field: "Callable[[], ModelField]",
    column: Callable[[], object],
) -> None:
    """A key resolves to the first non-key column down its chain; anything else is itself."""
    assert stored_value_link(field())[0] is column()


_stored_column_apps = Apps([AppConfig("test_relations_stored_column", sys.modules[__name__])])


class _ScGenerated(models.Model):
    """A model with a generated column over a plain integer one.

    It lives in the private ``_stored_column_apps`` registry: ``migrate`` and the
    system checks never see it, and no test creates its table (only model metadata
    is read).
    """

    seats: "models.IntegerField[float | int | str, int]" = models.IntegerField()
    # Unannotated: django-stubs declares ``GeneratedField`` without type parameters, so it
    # has no field generic to spell.
    double_seats = models.GeneratedField(
        expression=models.F("seats") * 2,
        output_field=models.IntegerField(),
        db_persist=True,
    )

    class Meta:
        app_label = "test_relations_stored_column"
        apps = _stored_column_apps


def _every_field(model: type[Model]) -> list[object]:
    """Every field ``model`` carries: forward, reverse (hidden included) and private."""
    meta = model._meta
    found: list[object] = []
    for field in [*meta.get_fields(include_hidden=True), *meta.private_fields]:
        if not any(field is seen for seen in found):
            found.append(field)
    return found


#: Every model an installed app's ``models`` module declares (with the through models Django
#: creates for them), a fixed population whatever test modules have been imported.
_INSTALLED_MODELS = sorted(
    (
        model
        for model in apps.get_models(include_auto_created=True)
        if model.__module__.rpartition(".")[2] == "models"
        and not model.__module__.startswith("tests.")
    ),
    key=lambda model: model._meta.label,
)


@pytest.mark.parametrize(
    "model",
    _INSTALLED_MODELS,
    ids=[model._meta.label for model in _INSTALLED_MODELS],
)
def test_is_stored_column_is_membership_of_the_model_concrete_fields(model: type[Model]) -> None:
    """``is_stored_column`` answers Django's ``Options.concrete_fields`` of the querying model.

    Over every field of every installed model, read from the model that carries it (an
    inherited field included): a column of the model's rows, and nothing else.
    """
    misread = [
        field
        for field in _every_field(model)
        if is_stored_column(field)
        is not any(field is column for column in model._meta.concrete_fields)
    ]
    assert misread == []


@pytest.mark.parametrize(
    ("model", "stored"),
    [
        (
            RpGenericTag,
            [
                "content_type",
                "id",
                "name",
                "object_id",
            ],
        ),
        (RpGenericHolder, ["id", "title"]),
        (RpCompositeParent, ["code", "label", "tenant_id"]),
        (
            LnkPairChild,
            [
                "id",
                "name",
                "p_code",
                "p_tenant",
            ],
        ),
        (
            LnkParent,
            [
                "code",
                "id",
                "label",
                "slug",
                "tenant",
            ],
        ),
        (
            SelfServeDesk,
            [
                "id",
                "kiosk_code",
                "lead_ticket",
                "lendingdesk_ptr",
                "name",
                "opened_on",
                "venue_ptr",
                "window_count",
            ],
        ),
        (
            ProxyBranch,
            [
                "city",
                "id",
                "isil",
                "name",
            ],
        ),
        (_ScGenerated, ["double_seats", "id", "seats"]),
    ],
    ids=[
        "generic_key_and_visible_generic_rel",
        "generic_relation",
        "composite_pk",
        "foreign_object",
        "m2m_through",
        "multi_table_grandchild",
        "proxy",
        "generated_column",
    ],
)
def test_is_stored_column_keeps_only_the_columns_of_the_rows(
    model: type[Model],
    stored: list[str],
) -> None:
    """The edge shapes: only a column of the model's rows is a stored column.

    Not a ``GenericForeignKey`` or ``GenericRelation`` (or the reverse ``GenericRel`` one
    makes visible), a ``CompositePrimaryKey``, a column-less ``ForeignObject``, a
    many-to-many (with a through model or not, on every supported Django), or a reverse
    relation; the inherited columns and parent links of a multi-table child and a proxy's
    concrete columns are, and so is a generated column.
    """
    assert sorted(field.name for field in _every_field(model) if is_stored_column(field)) == stored


def _generated_model(label: str) -> type[Model]:
    """A model with a generated column, declared in a registry of its own that nothing keeps."""
    meta = type(
        "Meta",
        (),
        {"app_label": label, "apps": Apps([AppConfig(label, sys.modules[__name__])])},
    )
    return type(
        "_GcGenerated",
        (models.Model,),
        {
            "__module__": __name__,
            "seats": models.IntegerField(),
            "double_seats": models.GeneratedField(
                expression=models.F("seats") * 2,
                output_field=models.IntegerField(),
                db_persist=True,
            ),
            "Meta": meta,
        },
    )


def test_a_generated_column_lives_exactly_as_long_as_its_field() -> None:
    """Every read answers the one column filed on the field, which never outlives it.

    A model whose registry is discarded (a test's isolated app) is collected once its
    column was read; no package code runs for a model whose column is never read, so
    only the read is measured.
    """
    model = _generated_model("test_relations_generated_read")
    field = model._meta.get_field("double_seats")
    column = generated_column(field)
    assert column is not None
    assert column is generated_column(field)
    assert column.model is model
    del column
    reference = weakref.ref(model)
    del model, field
    _ = gc.collect()
    assert reference() is None


def test_unbound_transform_output_has_no_generated_column_source() -> None:
    """A transform's output field is concrete but has no model column to invert."""
    assert generated_column_source(models.IntegerField()) is None


_descendant_apps = Apps([AppConfig("test_relations_descendant", sys.modules[__name__])])


class _DrModel(models.Model):
    """Abstract root registering each model below in ``_descendant_apps``.

    Django resolves a model's ``Meta`` through its bases when it declares none, so the
    multi-table pair below inherits this one's ``app_label`` and ``apps``.
    """

    class Meta:
        abstract = True
        app_label = "test_relations_descendant"
        apps = _descendant_apps


class _DrBase(_DrModel):
    """A multi-table parent whose child hides its parent link's reverse relation."""

    name: "models.TextField[str, str]" = models.TextField()


class _DrHiddenChild(_DrBase):
    """Extends ``_DrBase`` through a parent link declared ``related_name="+"``."""

    base: "models.OneToOneField[_DrBase, _DrBase]" = models.OneToOneField(
        _DrBase,
        on_delete=models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="+",
    )


class _DrHolder(_DrModel):
    """Reaches ``_DrBase`` through ``base``."""

    base: "models.ForeignKey[_DrBase, _DrBase]" = models.ForeignKey(
        _DrBase,
        on_delete=models.CASCADE,
    )


@pytest.mark.parametrize(
    (
        "model",
        "relation_path",
        "target",
        "expected",
    ),
    [
        (
            RepairTicket,
            "venue",
            Venue,
            "venue",
        ),
        (
            RepairTicket,
            "venue",
            OpenVenue,
            "venue",
        ),
        (
            KioskFault,
            "kiosk",
            Venue,
            "kiosk",
        ),
        (
            KioskFault,
            "kiosk",
            LendingDesk,
            "kiosk",
        ),
        (
            RepairTicket,
            "venue",
            Book,
            "venue",
        ),
        (
            RepairTicket,
            "venue",
            LendingDesk,
            "venue__lendingdesk",
        ),
        (
            RepairTicket,
            "venue",
            SelfServeDesk,
            "venue__lendingdesk__selfservedesk",
        ),
        (
            KioskFault,
            "kiosk__lead_ticket__venue",
            SelfServeDesk,
            "kiosk__lead_ticket__venue__lendingdesk__selfservedesk",
        ),
        (
            RepairTicket,
            "code",
            SelfServeDesk,
            "code",
        ),
        (
            RepairTicket,
            "venue__name",
            SelfServeDesk,
            "venue__name",
        ),
        (
            _DrHolder,
            "base",
            _DrHiddenChild,
            "base",
        ),
    ],
    ids=[
        "reached-model",
        "proxy",
        "ancestor",
        "middle-ancestor",
        "unrelated",
        "one-level",
        "two-levels",
        "multi-segment-relation",
        "column",
        "past-a-column",
        "hidden-parent-link",
    ],
)
def test_descendant_relation_path_continues_down_the_parent_links_to_a_descendant(
    model: type[Model],
    relation_path: str,
    target: type[Model],
    expected: str,
) -> None:
    """A relation reaching a model ``target`` extends is continued down Django's parent links.

    ``Options.get_path_from_parent`` names each link as a query spells it. The model
    reached, a proxy of it, an ancestor of it and an unrelated model leave the path as
    it is, as do a path not made of relations alone and a parent link whose reverse
    relation is hidden (``related_name="+"``: Django names every hidden relation of a
    model ``'+'``, so no query names that link).
    """
    assert descendant_relation_path(model, relation_path, target) == expected


def _through_path_models(shape: str) -> tuple[type[Model], type[Model]]:
    """A many-to-many ``ThroughPathSource.targets`` over a ``ThroughPathLink`` of ``shape``.

    Declared inside ``isolate_apps``: ``multicolumn`` and ``composite-through`` link each
    endpoint by a two-column ``ForeignObject`` (the second with a ``CompositePrimaryKey``
    over the four carriers); ``repeated-remote`` and ``repeated-local`` link the target by
    a ``ForeignObject`` repeating a target or a carrier column; ``one-column-<side>`` links
    the ``<side>`` by a one-column ``ForeignObject``.
    """
    endpoints: dict[str, type[Model]] = {
        side: type(
            f"ThroughPath{side.title()}",
            (models.Model,),
            {
                "__module__": __name__,
                "name": models.CharField(max_length=40, unique=True),
                "key_a": models.IntegerField(),
                "key_b": models.IntegerField(),
                "Meta": type(
                    "Meta",
                    (),
                    {"app_label": "library", "unique_together": (("key_a", "key_b"),)},
                ),
            },
        )
        for side in ("source", "target")
    }

    def foreign_key(side: str) -> models.ForeignKey[Model, Model]:
        return models.ForeignKey(
            endpoints[side],
            to_field="name",
            related_name=f"{side}_links",
            on_delete=models.CASCADE,
        )

    attrs: dict[str, object] = {
        "__module__": __name__,
        "Meta": type("Meta", (), {"app_label": "library"}),
    }
    if shape in {"multicolumn", "composite-through"}:
        for side, endpoint in endpoints.items():
            attrs[f"{side}_a"] = models.IntegerField()
            attrs[f"{side}_b"] = models.IntegerField()
            attrs[side] = models.ForeignObject(
                endpoint,
                from_fields=(f"{side}_a", f"{side}_b"),
                to_fields=("key_a", "key_b"),
                related_name=f"{side}_links",
                on_delete=models.CASCADE,
            )
        if shape == "composite-through":
            attrs["pk"] = models.CompositePrimaryKey(
                "source_a",
                "source_b",
                "target_a",
                "target_b",
            )
    elif shape.startswith("repeated-"):
        remote = shape == "repeated-remote"
        attrs["source"] = foreign_key("source")
        attrs["first"] = models.IntegerField()
        attrs["second"] = models.IntegerField()
        attrs["target"] = models.ForeignObject(
            endpoints["target"],
            from_fields=("first", "second") if remote else ("first", "first"),
            to_fields=("id", "id") if remote else ("key_a", "key_b"),
            related_name="target_links",
            on_delete=models.CASCADE,
        )
    else:
        side = shape.removeprefix("one-column-")
        other = "target" if side == "source" else "source"
        attrs[other] = foreign_key(other)
        attrs[f"{side}_name"] = models.TextField()
        attrs[side] = models.ForeignObject(
            endpoints[side],
            from_fields=(f"{side}_name",),
            to_fields=("name",),
            related_name=f"{side}_links",
            on_delete=models.CASCADE,
        )
    link: type[Model] = type("ThroughPathLink", (models.Model,), attrs)
    endpoints["source"].add_to_class(
        "targets",
        models.ManyToManyField(endpoints["target"], through=link, related_name="sources"),
    )
    return endpoints["source"], endpoints["target"]


def _hide_the_hidden_row(_cls: type[DjangoType], rows: QuerySet[Model], _info: object) -> object:
    """A ``get_queryset`` hook hiding the row named ``hidden``."""
    return rows.exclude(name="hidden")


def _through_path_rows(model: type[Model], name: str, *, hides: bool) -> None:
    """Register a ``DjangoType`` over ``model``'s ``name`` column, hiding a row when ``hides``."""
    attrs: dict[str, object] = {"Meta": type("Meta", (), {"model": model, "fields": ("name",)})}
    if hides:
        attrs["get_queryset"] = classmethod(_hide_the_hidden_row)
    _ = type(name, (DjangoType,), attrs)


def _generated_through_key_filter(root: type[Model], endpoint: type[Model], relation: str) -> None:
    """Declare a set generating an ``exact`` filter on ``relation``."""
    del endpoint
    fields = {"name": ["exact"], relation: ["exact"]}
    meta = type("Meta", (), {"model": root, "fields": fields})
    _ = type("ThroughPathFilters", (FilterSet,), {"Meta": meta})


def _related_through_key_branch(root: type[Model], endpoint: type[Model], relation: str) -> None:
    """Declare a ``RelatedFilter`` branch over ``relation`` and read the set's filters."""
    child = type(
        "ThroughPathChild",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": endpoint, "fields": ["name"]})},
    )
    parent = type(
        "ThroughPathFilters",
        (FilterSet,),
        {
            "hop": RelatedFilter(child, field_name=relation),
            "Meta": type("Meta", (), {"model": root, "fields": ["name"]}),
        },
    )
    _ = parent.get_filters()


def _through_key_type(root: type[Model], endpoint: type[Model], relation: str) -> None:
    """Declare a ``DjangoType`` over ``root`` selecting ``relation``."""
    del endpoint
    meta = type("Meta", (), {"model": root, "fields": ("name", relation)})
    _ = type("ThroughPathRootRows", (DjangoType,), {"Meta": meta})


def _through_key_mutation(root: type[Model], endpoint: type[Model], relation: str) -> None:
    """Declare a create ``DjangoMutation`` over ``root`` writing ``relation`` and finalize."""
    del endpoint
    _through_path_rows(root, "ThroughPathRootNode", hides=False)
    meta = type(
        "Meta",
        (),
        {
            "model": root,
            "operation": "create",
            "fields": (
                "name",
                "key_a",
                "key_b",
                relation,
            ),
            "permission_classes": [],
        },
    )
    _ = type("CreateThroughPathRoot", (DjangoMutation,), {"Meta": meta})
    finalize_django_types()


_THROUGH_KEY_DECLARERS = {
    "generated": _generated_through_key_filter,
    "related": _related_through_key_branch,
    "type": _through_key_type,
    "mutation": _through_key_mutation,
}


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    (
        "shape",
        "direction",
        "surface",
        "key",
    ),
    [
        *(
            pytest.param(
                shape,
                direction,
                surface,
                "target" if direction == "reverse" else "source",
                id=f"{shape}-{direction}-{surface}",
            )
            for shape in ("multicolumn", "composite-through")
            for direction in ("forward", "reverse")
            for surface in ("generated", "type")
        ),
        pytest.param(
            "multicolumn",
            "forward",
            "mutation",
            "source",
            id="multicolumn-forward-mutation",
        ),
        pytest.param(
            "repeated-remote",
            "forward",
            "type",
            "target",
            id="repeated-remote-forward-type",
        ),
        pytest.param(
            "repeated-local",
            "forward",
            "type",
            "target",
            id="repeated-local-forward-type",
        ),
        *(
            pytest.param(
                shape,
                direction,
                surface,
                shape.removeprefix("one-column-"),
                id=f"{shape}-{direction}-{surface}",
            )
            for shape in ("one-column-target", "one-column-source")
            for direction, surface in (
                ("forward", "type"),
                ("reverse", "generated"),
                ("forward", "related"),
                ("forward", "mutation"),
            )
        ),
        pytest.param(
            "multicolumn",
            "reverse",
            "related",
            "target",
            id="multicolumn-reverse-related",
        ),
    ],
)
def test_a_through_key_that_is_no_foreign_key_is_refused_where_the_relation_is_declared(
    shape: str,
    direction: str,
    surface: str,
    key: str,
) -> None:
    """A ``ForeignObject`` through key: no generated key, type, branch or mutation input builds.

    ``django_strawberry_framework/utils/relations.py::m2m_through_link_fields`` refuses a
    through key that is no ``ForeignKey``, naming the relation and the key read first. The
    refusal is raised by the set's, type's or mutation's class creation, by ``get_filters()``
    or by ``finalize_django_types()``, before any schema or view exists, so no request
    expresses it; a walk over such a key refused while a request runs is
    ``examples/fakeshop/test_query/test_relation_key_overrides_api.py::test_a_walk_over_a_through_key_that_is_no_foreign_key_is_refused_when_it_runs``.
    """
    with isolate_apps("apps.library"):
        source, target = _through_path_models(shape)
        forward = (source, target, "targets")
        reverse = (target, source, "sources")
        root, endpoint, relation = {"forward": forward, "reverse": reverse}[direction]
        _through_path_rows(endpoint, "ThroughPathRows", hides=True)

        with pytest.raises(ConfigurationError) as raised:
            _THROUGH_KEY_DECLARERS[surface](root, endpoint, relation)

    assert str(raised.value) == (
        f"library.{root.__name__}.{relation}: through key library.ThroughPathLink.{key} is a "
        "ForeignObject, not a ForeignKey, and this relation joins, correlates or stores its "
        "through rows by ForeignKey. Declare each through key onto an endpoint as a ForeignKey."
    )

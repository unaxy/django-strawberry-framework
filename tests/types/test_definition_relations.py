"""DjangoTypeDefinition tests for related-target lookup, GraphQL naming, and Relay ID detection.

Three surfaces, all reached through a directly constructed or
registry-resolved ``DjangoTypeDefinition``:

- ``related_target_for``: the lookup used by the GlobalID filter's path
  walk and the nested optimizer's relation-target resolution. The tests
  cover ordinary relation directions, missing and unregistered targets,
  primary selection, memoization after finalization, and metadata errors.
- ``graphql_type_name``: the default declaration name and rejection of
  invalid GraphQL names or the reserved introspection prefix.
- custom Relay ID-resolver detection (``has_custom_id_resolver_for`` /
  ``_is_framework_relay_id_resolver``):
  memoization, the framework-default exemptions, ``relay.NodeID``
  placement, and a raising consumer ``resolve_id_attr`` propagating.

``Meta.name`` validation at type creation lives with its siblings in
``tests/types/test_base.py``. Live GraphQL names and primary relation targets
live in ``examples/fakeshop/test_query/test_library_api.py`` and
``examples/fakeshop/test_query/test_schema_composition_api.py``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import NoReturn, cast

import pytest
from apps.library.models import (
    Book,
    Branch,
    BranchNote,
    Edition,
    Genre,
    LendingDesk,
    Loan,
    MembershipCard,
    Patron,
    PatronProfile,
    ProxyBranch,
    RepairTicket,
    Shelf,
    TaggedItem,
    Venue,
)
from graphql import GraphQLError
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.definition import DjangoTypeDefinition

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def test_related_target_for_resolves_fk_m2m_and_reverse() -> None:
    """Forward FK, forward M2M, reverse FK, scalar, and missing-field cases."""

    class ShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code")

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    class LoanType(DjangoType):
        class Meta:
            model = Loan
            fields = ("id", "note")

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = (
                "id",
                "title",
                "shelf",
                "genres",
                "loans",
            )

    finalize_django_types()

    book_definition = BookType.__django_strawberry_definition__

    # Forward FK -> (ShelfDefinition, ForeignKey).
    shelf_pair = book_definition.related_target_for("shelf")
    assert shelf_pair is not None
    shelf_definition, shelf_field = shelf_pair
    assert shelf_definition is ShelfType.__django_strawberry_definition__
    assert shelf_field.name == "shelf"
    assert getattr(shelf_field, "many_to_one", False) is True

    # Forward M2M -> (GenreDefinition, ManyToManyField).
    genres_pair = book_definition.related_target_for("genres")
    assert genres_pair is not None
    genres_definition, genres_field = genres_pair
    assert genres_definition is GenreType.__django_strawberry_definition__
    assert genres_field.name == "genres"
    assert getattr(genres_field, "many_to_many", False) is True

    # Reverse FK via ``Loan.book = ForeignKey(Book, related_name="loans")``.
    loans_pair = book_definition.related_target_for("loans")
    assert loans_pair is not None
    loans_definition, loans_field = loans_pair
    assert loans_definition is LoanType.__django_strawberry_definition__
    # The reverse accessor's underlying meta-field is the ``ManyToOneRel``
    # / ``ForeignObject``-shaped reverse field; its ``related_model`` is
    # ``Loan`` (the source of the FK).
    assert loans_field.related_model is Loan

    # Scalar text field -> None (not a relation).
    assert book_definition.related_target_for("title") is None

    # Missing field -> None (FieldDoesNotExist caught).
    assert book_definition.related_target_for("nonexistent_field") is None


def test_related_target_for_resolves_one_to_one_relation() -> None:
    """Forward + reverse OneToOne both resolve via ``related_target_for``.

    Covers the canonical OneToOne pair declared in the fakeshop library
    app (``MembershipCard.patron`` ``OneToOneField`` with
    ``related_name="card"``). Both directions are exercised in the same
    test so the lookup's behavior on single-valued reverse relations is
    pinned alongside the FK / M2M variants above.
    """

    class PatronType(DjangoType):
        class Meta:
            model = Patron
            fields = ("id", "name")

    class MembershipCardType(DjangoType):
        class Meta:
            model = MembershipCard
            fields = ("id", "barcode", "patron")

    finalize_django_types()

    card_definition = MembershipCardType.__django_strawberry_definition__
    patron_definition = PatronType.__django_strawberry_definition__

    forward = card_definition.related_target_for("patron")
    assert forward is not None
    forward_definition, forward_field = forward
    assert forward_definition is patron_definition
    assert forward_field.related_model is Patron

    reverse = patron_definition.related_target_for("card")
    assert reverse is not None
    reverse_definition, reverse_field = reverse
    assert reverse_definition is card_definition
    assert reverse_field.related_model is MembershipCard


def test_related_target_for_returns_none_when_target_unregistered() -> None:
    """A relation whose target ``DjangoType`` was never registered resolves to ``None``."""

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")

    definition = BookType.__django_strawberry_definition__
    # No ShelfType registered; ``related_target_for("shelf")`` cannot
    # resolve a target definition and returns ``None`` (the defensive
    # registry-miss branch).
    assert definition.related_target_for("shelf") is None


def _malformed_definition(
    *,
    origin: type = object,
    model: object = Book,
    name: str | None = None,
) -> DjangoTypeDefinition:
    """Build a directly constructed definition carrying malformed metadata."""
    return DjangoTypeDefinition(
        origin=origin,
        # basedpyright: the malformed model callers pass is the hostile input under test;
        # DjangoTypeDefinition types it as type[Model]
        model=model,  # pyright: ignore[reportArgumentType]
        name=name,
        description=None,
        selected_fields=(),
        field_map={},
        optimizer_hints={},
        has_custom_get_queryset=False,
    )


class _UnreadableRelationFlag:
    @property
    def is_relation(self) -> NoReturn:
        raise RuntimeError("relation flag exploded")


class _UnreadableTarget:
    is_relation = True

    @property
    def related_model(self) -> NoReturn:
        raise RuntimeError("target exploded")


def _exploding_field(_name: str) -> object:
    raise RuntimeError("field exploded")


def _unreadable_relation_flag(_name: str) -> object:
    return _UnreadableRelationFlag()


def _unreadable_target(_name: str) -> object:
    return _UnreadableTarget()


@pytest.mark.parametrize(
    ("get_field", "message"),
    [
        (_exploding_field, "field exploded"),
        (_unreadable_relation_flag, "relation flag exploded"),
        (_unreadable_target, "target exploded"),
    ],
    ids=["get-field", "relation-flag", "related-model"],
)
def test_related_target_lookup_propagates_malformed_model_and_relation_metadata(
    get_field: Callable[[str], object],
    message: str,
) -> None:
    """Every unreadable step of the model's relation metadata propagates its own error."""
    definition = _malformed_definition(
        model=SimpleNamespace(_meta=SimpleNamespace(get_field=get_field)),
    )

    with pytest.raises(RuntimeError) as excinfo:
        _ = definition.related_target_for("relation")

    assert excinfo.type is RuntimeError
    assert str(excinfo.value) == message


def test_related_target_lookup_propagates_a_raising_registry_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A registry read that raises while resolving the target type propagates its own error."""
    target = object()
    field = SimpleNamespace(is_relation=True, related_model=target)

    def _relation_field(_name: str) -> object:
        return field

    def _exploding_get(_model: object) -> object:
        raise RuntimeError("get exploded")

    def _exploding_get_definition(_type_cls: object) -> object:
        raise RuntimeError("get_definition exploded")

    definition = _malformed_definition(
        model=SimpleNamespace(_meta=SimpleNamespace(get_field=_relation_field)),
    )
    monkeypatch.setattr(registry, "get", _exploding_get)
    with pytest.raises(RuntimeError, match="get exploded"):
        _ = definition.related_target_for("relation")

    target_type = object()

    def _target_type_get(_model: object) -> object:
        return target_type

    monkeypatch.setattr(registry, "get", _target_type_get)
    monkeypatch.setattr(registry, "get_definition", _exploding_get_definition)
    with pytest.raises(RuntimeError, match="get_definition exploded"):
        _ = definition.related_target_for("relation")


def test_graphql_type_name_falls_back_to_the_origin_class_name() -> None:
    """Without ``Meta.name`` the surface name is the origin class's declared name."""
    assert _malformed_definition(origin=Book).graphql_type_name == "Book"


def test_custom_id_detection_propagates_and_flags_consumer_relay_resolver() -> None:
    """A raising consumer ``resolve_id_attr`` propagates; a non-string return counts as custom."""

    class _RaisingNode(relay.Node):
        @classmethod
        @override
        def resolve_id_attr(cls) -> NoReturn:
            raise RuntimeError("resolver exploded")

    class _NonStringNode(relay.Node):
        @classmethod
        @override
        # basedpyright: deliberately a non-str id attribute, the hook result the resolver check refuses
        def resolve_id_attr(cls) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]
            return 123

    with pytest.raises(RuntimeError, match="resolver exploded"):
        _malformed_definition(origin=_RaisingNode).has_custom_id_resolver_for("id")
    assert _malformed_definition(origin=_NonStringNode).has_custom_id_resolver_for("id") is True


class _LoudStr(str):
    """A ``str`` whose own ``__str__`` is consumer code that must never run."""

    @override
    def __str__(self) -> str:
        raise RuntimeError("the subclass's own __str__ is never run")


_UNREADABLE_ID_ATTRS = [
    pytest.param(lambda: "id", False, id="pk-name"),
    pytest.param(lambda: "pk", False, id="pk-alias"),
    pytest.param(lambda: _LoudStr("id"), False, id="str-subclass-pk-name"),
    pytest.param(lambda: "slug", True, id="other-column"),
    pytest.param(lambda: "", True, id="empty"),
]


@pytest.mark.parametrize(("make_id_attr", "custom"), _UNREADABLE_ID_ATTRS)
def test_custom_id_detection_normalizes_the_resolve_id_attr_result_under_its_guard(
    make_id_attr: Callable[[], object],
    *,
    custom: bool,
) -> None:
    """A ``resolve_id_attr`` result naming the pk or ``pk`` is not custom; any other name is."""
    id_attr = make_id_attr()

    class _Node(relay.Node):
        @classmethod
        @override
        # basedpyright: the hook may answer any object; the id attribute is the guard's input
        def resolve_id_attr(cls) -> str:
            return cast("str", id_attr)

    assert _malformed_definition(origin=_Node).has_custom_id_resolver_for("id") is custom


def test_related_target_for_caches_resolved_pair_after_finalize() -> None:
    """A second post-finalize lookup for the same field hits the memo cache."""

    class ShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code")

    assert registry.get(Shelf) is ShelfType

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title", "shelf")

    finalize_django_types()
    book_definition = BookType.__django_strawberry_definition__

    first = book_definition.related_target_for("shelf")
    # Second call returns the SAME memoized pair via the post-finalize cache.
    second = book_definition.related_target_for("shelf")
    assert first is second
    assert first is not None


def test_has_custom_id_resolver_for_caches_mro_result() -> None:
    """Custom id resolver detection is memoized on the definition."""

    class BaseType:
        def resolve_id(self) -> str:
            return "custom"

    class BookType(DjangoType, BaseType):
        class Meta:
            model = Book
            fields = ("id", "title")

    definition = BookType.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("id") is True
    assert definition.has_custom_id_resolver_for("uuid") is False
    assert definition._custom_id_resolver_cache == {("id", False): True, ("uuid", False): False}


def test_has_custom_id_resolver_for_ignores_the_installed_strawberry_resolve_id() -> None:
    """The ``resolve_id`` finalize installs is Strawberry's own, not a consumer custom resolver."""

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    finalize_django_types()
    definition = BookType.__django_strawberry_definition__

    assert "resolve_id" in vars(BookType)
    assert definition.has_custom_id_resolver_for("id") is False
    assert definition._custom_id_resolver_cache == {("id", False): False}


def test_has_custom_id_resolver_for_ignores_inherited_relay_default() -> None:
    """Inherited Strawberry Relay ``resolve_id`` does not count as consumer custom."""

    class InheritedNode(relay.Node):
        pass

    assert "resolve_id" not in vars(InheritedNode)
    definition = _malformed_definition(origin=InheritedNode)

    assert definition.has_custom_id_resolver_for("id") is False
    assert definition._custom_id_resolver_cache == {("id", False): False}


def test_has_custom_id_resolver_for_detects_non_id_pk_resolver() -> None:
    """A ``resolve_<pk>`` override for a non-``id`` pk column counts as custom.

    Exercises the ``name != "resolve_id"`` short-circuit: any consumer marker
    other than the framework-exempted ``resolve_id`` is taken at face value.
    """

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")

        def resolve_uuid(self) -> str:
            return "custom"

    definition = BookType.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("uuid") is True
    assert definition._custom_id_resolver_cache == {("uuid", False): True}


def test_has_custom_id_resolver_for_flags_non_pk_node_id() -> None:
    """A ``relay.NodeID`` on a non-pk column makes pk-only FK-id elision unsafe.

    The GlobalID derives from the annotated column (``code``), which the FK-id
    stub does not populate, so the optimizer must treat it as customized even
    though no ``resolve_id`` override is present.
    """

    class BookType(DjangoType):
        title: relay.NodeID[str]

        class Meta:
            model = Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    finalize_django_types()
    definition = BookType.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("id") is True
    assert definition._custom_id_resolver_cache == {("id", False): True}


def test_has_custom_id_resolver_for_allows_pk_node_id() -> None:
    """A ``relay.NodeID`` on the pk column itself stays elision-eligible."""

    class BookType(DjangoType):
        id: relay.NodeID[int]

        class Meta:
            model = Book
            fields = ("id", "title")
            interfaces = (relay.Node,)

    finalize_django_types()
    definition = BookType.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("id") is False
    assert definition._custom_id_resolver_cache == {("id", False): False}


def _patron_profile_node_type(
    namespace_extra: dict[str, object] | None = None,
) -> type[DjangoType]:
    """Finalize a Relay ``PatronProfile`` type listing its one-to-one primary key ``patron``."""

    class PatronType(DjangoType):
        class Meta:
            model = Patron
            fields = ("id", "name")

    assert registry.get(Patron) is PatronType
    namespace: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {
                "model": PatronProfile,
                "fields": ("patron", "postal_code"),
                "interfaces": (relay.Node,),
            },
        ),
        **(namespace_extra or {}),
    }
    profile_type = type("PatronProfileType", (DjangoType,), namespace)
    assert issubclass(profile_type, DjangoType)
    finalize_django_types()
    return profile_type


def test_has_custom_id_resolver_for_skips_the_relation_resolver_of_a_relation_pk() -> None:
    """A listed one-to-one primary key's framework relation resolver is no id resolver.

    Listing ``patron`` installs the relation resolver under that name
    (``types/resolvers.py::_attach_generated_resolvers``); it builds the
    ``patron`` field, never the GlobalID, so a relation key does not count it.
    The same attribute still counts under a scalar key's reading, and the memo
    keeps the two answers apart.
    """
    profile_type = _patron_profile_node_type()
    definition = profile_type.__django_strawberry_definition__

    assert "patron" in vars(profile_type)
    assert definition.has_custom_id_resolver_for("patron", pk_is_relation=True) is False
    assert definition.has_custom_id_resolver_for("patron") is True
    assert definition._custom_id_resolver_cache == {
        ("patron", True): False,
        ("patron", False): True,
    }


def _patron_profile_postal_node_id(
    _cls: type[object],
    root: PatronProfile,
    *,
    info: object,
) -> str:
    """A consumer ``resolve_id`` reading ``postal_code``, a column the stored key does not carry."""
    del info
    return f"P-{root.postal_code}"


def test_has_custom_id_resolver_for_counts_resolve_id_on_a_relation_pk() -> None:
    """A consumer ``resolve_id`` on a type keyed by a relation still counts as custom."""
    profile_type = _patron_profile_node_type(
        {"resolve_id": classmethod(_patron_profile_postal_node_id)},
    )
    definition = profile_type.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("patron", pk_is_relation=True) is True


def test_has_custom_id_resolver_for_counts_a_scalar_pk_override() -> None:
    """A scalar key's ``resolve_<pk>`` counts as custom under the scalar-key reading."""

    class EditionType(DjangoType):
        class Meta:
            model = Edition
            fields = ("isbn_13", "imprint")
            interfaces = (relay.Node,)

        def resolve_isbn_13(self) -> str:
            return "custom"

    finalize_django_types()
    definition = EditionType.__django_strawberry_definition__

    assert definition.has_custom_id_resolver_for("isbn_13") is True
    assert definition.has_custom_id_resolver_for("isbn_13", pk_is_relation=False) is True
    assert definition._custom_id_resolver_cache == {("isbn_13", False): True}


def test_related_target_for_resolves_to_primary_when_two_types_share_target_model() -> None:
    """Two ``DjangoType``s registered for the same target model: the primary wins.

    Pins the contract relied upon at
    ``django_strawberry_framework/types/definition.py``
    ``DjangoTypeDefinition.related_target_for`` - the call site is
    ``target_type = registry.get(target_model)``, NOT a
    ``registry.primary_for(target_model) or registry.get(target_model)``
    chain. The single call is safe only because ``registry.get`` itself
    honors ``_primaries`` as its first return state; this test pins
    that end-to-end so a future change that breaks the primary-first
    rule in ``registry.get`` surfaces here before a relation's resolved
    target silently swings to the wrong type.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code")

    assert registry.get(Shelf) is ShelfType

    class AdminShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code")
            primary = True

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title", "shelf")

    finalize_django_types()

    book_definition = BookType.__django_strawberry_definition__
    pair = book_definition.related_target_for("shelf")
    assert pair is not None
    shelf_definition, _shelf_field = pair
    # The primary (``AdminShelfType``) wins over the non-primary sibling
    # (``ShelfType``) - ``registry.get(Shelf)`` returns ``AdminShelfType``
    # because ``_primaries[Shelf] is AdminShelfType``.
    assert shelf_definition is AdminShelfType.__django_strawberry_definition__


def test_related_target_for_returns_none_for_generic_foreign_key() -> None:
    """A ``GenericForeignKey`` is a relation with no ``related_model`` -> ``None``."""

    class TaggedItemType(DjangoType):
        class Meta:
            model = TaggedItem
            fields = ("id", "object_id")

    finalize_django_types()
    definition = TaggedItemType.__django_strawberry_definition__
    # ``content_object`` is a GFK: ``is_relation`` is True but
    # ``related_model`` is ``None`` -> the target-model guard returns ``None``.
    assert definition.related_target_for("content_object") is None


def test_graphql_type_name_rejects_invalid_graphql_names() -> None:
    """A name outside the GraphQL Name grammar fails with graphql-core's verdict as the cause."""
    definition = _malformed_definition(origin=Book, name="bad-name")
    with pytest.raises(ConfigurationError, match="valid GraphQL name") as exc_info:
        _ = definition.graphql_type_name
    assert isinstance(exc_info.value.__cause__, GraphQLError)


def test_graphql_type_name_rejects_the_introspection_prefix() -> None:
    """A grammatical name in the ``__`` namespace GraphQL reserves for introspection fails."""
    definition = _malformed_definition(origin=Book, name="__Book")
    with pytest.raises(ConfigurationError, match="valid GraphQL name") as exc_info:
        _ = definition.graphql_type_name
    assert exc_info.value.__cause__ is None


def test_definition_equality_ignores_memoization_caches() -> None:
    """Internal memoization caches do not participate in dataclass equality."""

    class DummyType:
        pass

    d1 = _malformed_definition(origin=DummyType)
    d2 = _malformed_definition(origin=DummyType)

    assert d1 == d2

    # Populate cache on d1
    assert d1.has_custom_id_resolver_for("id") is False
    assert d1._custom_id_resolver_cache == {("id", False): False}
    assert d2._custom_id_resolver_cache == {}

    # Dataclass equality ignores private cache fields
    assert d1 == d2

    # Cyclic caches also do not break equality
    fake_field = Book._meta.get_field("shelf")
    d1._related_target_cache["shelf"] = (d2, fake_field)
    d2._related_target_cache["shelf"] = (d1, fake_field)
    assert d1 == d2


def test_published_relation_target_accepts_concrete_secondary_for_proxy_fk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A proxy-targeted FK annotated to a concrete-model type publishes that type.

    ``BranchNote.branch`` targets ``ProxyBranch``; the registered target answers
    for the proxy, but the annotation names a secondary over ``Branch``. The two
    models share a table (``ProxyBranch._meta.concrete_model is Branch``), so the
    relation serves the annotated secondary's definition.
    """

    class BranchSecondaryType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name", "city")

    class ProxyBranchType(DjangoType):
        class Meta:
            model = ProxyBranch
            fields = ("id", "name", "city")

    class BranchNoteType(DjangoType):
        branch: BranchSecondaryType | None

        class Meta:
            model = BranchNote
            fields = ("id", "body", "branch")

    # This module runs under postponed annotations, so Strawberry resolves the
    # holder's string annotation against module globals at decoration.
    monkeypatch.setattr(
        sys.modules[__name__],
        "BranchSecondaryType",
        BranchSecondaryType,
        raising=False,
    )
    finalize_django_types()
    assert registry.get(ProxyBranch) is ProxyBranchType
    definition = BranchNoteType.__django_strawberry_definition__

    assert (
        definition.published_relation_target("branch")
        is BranchSecondaryType.__django_strawberry_definition__
    )


def test_published_relation_target_accepts_proxy_secondary_for_concrete_fk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A concrete FK annotated to a proxy-model type publishes that type.

    ``Shelf.branch`` targets ``Branch``; annotating it with a type over
    ``ProxyBranch`` names a secondary over the same table, so the published
    target is the proxy secondary, not the registered ``Branch`` primary.
    """

    class BranchPrimaryType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name", "city")
            primary = True

    class ProxyBranchSecondaryType(DjangoType):
        class Meta:
            model = ProxyBranch
            fields = ("id", "name", "city")

    class ShelfHolderType(DjangoType):
        branch: ProxyBranchSecondaryType | None

        class Meta:
            model = Shelf
            fields = ("id", "code", "branch")

    monkeypatch.setattr(
        sys.modules[__name__],
        "ProxyBranchSecondaryType",
        ProxyBranchSecondaryType,
        raising=False,
    )
    finalize_django_types()
    assert registry.get(Branch) is BranchPrimaryType
    definition = ShelfHolderType.__django_strawberry_definition__

    assert (
        definition.published_relation_target("branch")
        is ProxyBranchSecondaryType.__django_strawberry_definition__
    )


def test_published_relation_target_rejects_mti_child_secondary_for_parent_fk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An MTI child's type never answers for a parent-targeted FK.

    ``RepairTicket.venue`` targets ``Venue``; annotating it with a type over
    ``LendingDesk`` (the multi-table child) names a different table, so the
    relation keeps the registered ``Venue`` target.
    """

    class VenueType(DjangoType):
        class Meta:
            model = Venue
            fields = ("id", "name")
            primary = True

    class LendingDeskType(DjangoType):
        class Meta:
            model = LendingDesk
            fields = ("id", "name")

    class TicketHolderType(DjangoType):
        venue: LendingDeskType | None

        class Meta:
            model = RepairTicket
            fields = ("id", "code", "venue")

    monkeypatch.setattr(
        sys.modules[__name__],
        "LendingDeskType",
        LendingDeskType,
        raising=False,
    )
    finalize_django_types()
    definition = TicketHolderType.__django_strawberry_definition__

    assert definition.published_relation_target("venue") is (
        VenueType.__django_strawberry_definition__
    )

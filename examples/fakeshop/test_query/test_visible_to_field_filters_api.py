"""Native nullable to_field visibility, with raw PK and stored-name carriers distinguished.

Profile requests publish the actual generated relation key and authored
ModelChoiceFilter carriers. A saved Genre named as another Genre's primary key
makes comparing the stored name to a requested PK observably wrong. Hidden and
deleted targets remain distinct fixture causes of absent related rows.

The reverse stored-name request uses the supported ModelChoiceFilter name
carrier. The request names the stored key through the filter's own form field.
The plain reverse output deliberately preserves every Genre root while the
Meta-bound set controls visibility only on its re-entered target.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, NamedTuple

import pytest
import strawberry
from apps.library import models
from django.db import models as django_models
from django.db.models.lookups import Exact
from django.http import HttpRequest
from django.test.utils import register_lookup
from django_filters import CharFilter, ModelChoiceFilter
from graphql_client import JSONObject, RecordCompiledSql, SchemaMount, graphql_payload
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    FilterInput,
    FilterSet,
    GlobalIDFilter,
    GlobalIDMultipleChoiceFilter,
    RelatedFilter,
)
from django_strawberry_framework.registry import registry
from tests._idioms import published_where, root_table_sql, rows_filter_input, saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-visible-to-field/")
urlpatterns = _MOUNT.urlpatterns


def _post(schema: DjangoSchema, where: JSONObject, selection: str) -> JSONObject:
    query = f"query($where: {rows_filter_input(schema).name}!) {{ rows(filter: $where) {{ {selection} }} }}"
    with _MOUNT.serving(schema):
        return graphql_payload(
            query,
            variables={"where": where},
            url="/graphql-visible-to-field/",
        )


class _World(NamedTuple):
    """Saved Profile labels and the different raw identity/storage Genre columns."""

    genres: dict[str, models.Genre]
    profiles: dict[str, models.PatronProfile]


def _world() -> _World:
    opened = models.Genre.objects.create(name="open")
    secret = models.Genre.objects.create(name="secret")
    decoy = models.Genre.objects.create(name=str(saved_pk(opened)))
    gone = models.Genre.objects.create(name="gone")
    profiles: dict[str, models.PatronProfile] = {}
    for name, genre in [
        ("open", opened),
        ("secret", secret),
        ("none", gone),
        ("decoy", decoy),
    ]:
        patron = models.Patron.objects.create(name="patron-" + name, email=name + "@x")
        profiles[name] = models.PatronProfile.objects.create(
            patron=patron,
            favorite_genre=genre,
            postal_code=name,
        )
    # A genuinely missing former target uses the model's SET_NULL behavior,
    # without disabling constraints or constructing a dangling FK.
    gone.delete()
    profiles["none"].refresh_from_db(fields=["favorite_genre"])
    assert profiles["none"].favorite_genre is None
    return _World({"open": opened, "secret": secret, "decoy": decoy}, profiles)


def _profile_schema(*, declared: bool) -> DjangoSchema:
    class GenreChild(FilterSet):
        class Meta:
            model = models.Genre
            fields = {"name": ["exact", "isnull"]}

    class ProfileParent(FilterSet):
        if declared:
            favorite = RelatedFilter(GenreChild, field_name="favorite_genre")
        favored = ModelChoiceFilter(
            field_name="favorite_genre",
            queryset=models.Genre.objects.all(),
        )
        not_favored = ModelChoiceFilter(
            field_name="favorite_genre",
            queryset=models.Genre.objects.all(),
            exclude=True,
        )
        favorite_not_named = CharFilter(field_name="favorite_genre__name", exclude=True)

        class Meta:
            model = models.PatronProfile
            fields = {"favorite_genre": ["exact", "isnull"], "favorite_genre__name": ["isnull"]}

    class ScopedGenre(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)
            filterset_class = GenreChild

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: django_models.QuerySet[models.Genre],
            info: strawberry.Info[object, object],
        ) -> django_models.QuerySet[models.Genre]:
            del info
            return queryset.exclude(name__startswith="secret")

    class ProfileOutput(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)
            filterset_class = ProfileParent

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: Annotated[
                FilterInput[ProfileParent] | None,
                strawberry.argument(name="filter"),
            ] = None,
        ) -> django_models.QuerySet[models.PatronProfile]:
            queryset = models.PatronProfile.objects.order_by("pk")
            return queryset if where is None else ProfileParent.apply_sync(where, queryset, info)

        rows: django_models.QuerySet[models.PatronProfile] = strawberry.field(
            resolver=_rows,
            graphql_type=list[ProfileOutput],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        types=(ScopedGenre,),
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _profiles(world: _World, *names: str) -> JSONObject:
    return {"data": {"rows": [{"postalCode": world.profiles[name].postal_code} for name in names]}}


def _assert_profile_request_sql(sqls: Sequence[str]) -> None:
    root = root_table_sql(sqls, models.PatronProfile)
    assert len(root) == 1, sqls
    assert '"favorite_genre_id"' in root[0], root
    assert "EXISTS" in root[0].upper(), root
    assert "DISTINCT" not in root[0].upper(), root
    # A forward FK whose stored key is Genre.name may legitimately JOIN
    # Genre to compare its requested PK; the target is unique, so it cannot fan out.


_NULL_CASES = [
    "terminal-null",
    "key-null",
    "key-nonnull",
    "exclude-open",
    "exclude-secret",
]


@pytest.mark.django_db
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
@pytest.mark.parametrize("case", _NULL_CASES)
def test_nullable_to_field_columns_and_keys_use_the_hidden_absent_world(
    case: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    declared: bool,
) -> None:
    """Hidden and deleted targets count as absent; the visible numeric-name decoy stays nonnull."""
    world = _world()
    schema = _profile_schema(declared=declared)
    if case in {"terminal-null", "key-null", "key-nonnull"}:
        leaf = "favorite_genre_name" if case == "terminal-null" else "favorite_genre"
        null = case != "key-nonnull"
        where = published_where(schema, (leaf, "is_null"), null)
        names = ["secret", "none"] if null else ["open", "decoy"]
    else:
        name = "open" if case == "exclude-open" else "secret"
        where = published_where(schema, ("favorite_not_named", "exact"), name)
        names = (
            ["secret", "none", "decoy"]
            if name == "open"
            else [
                "open",
                "secret",
                "none",
                "decoy",
            ]
        )
    sqls = record_compiled_sql()
    assert _post(schema, where, "postalCode") == _profiles(world, *names)
    _assert_profile_request_sql(sqls)


@pytest.mark.django_db
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
@pytest.mark.parametrize("target", ["open", "secret"])
@pytest.mark.parametrize("carrier", ["generated", "model-choice", "excluding-choice"])
def test_to_field_raw_pk_and_model_choice_carriers_do_not_compare_the_stored_name(
    carrier: str,
    target: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    declared: bool,
) -> None:
    """Actual Genre PK input selects open, never the Profile whose stored Genre name equals that number."""
    world = _world()
    schema = _profile_schema(declared=declared)
    leaf = {
        "generated": "favorite_genre",
        "model-choice": "favored",
        "excluding-choice": "not_favored",
    }[carrier]
    if carrier == "excluding-choice":
        names = (
            ["secret", "none", "decoy"]
            if target == "open"
            else [
                "open",
                "secret",
                "none",
                "decoy",
            ]
        )
    else:
        names = ["open"] if target == "open" else []
    sqls = record_compiled_sql()
    where = published_where(schema, (leaf, "exact"), saved_pk(world.genres[target]))
    assert _post(schema, where, "postalCode") == _profiles(world, *names)
    _assert_profile_request_sql(sqls)


def _global_id_schema(*, over_patrons: bool) -> DjangoSchema:
    """Serve profiles, or their patrons, by sets declaring GlobalID filters over ``favorite_genre``."""

    class ProfileSet(FilterSet):
        liked = GlobalIDFilter(field_name="favorite_genre")
        liked_any = GlobalIDMultipleChoiceFilter(field_name="favorite_genre", lookup_expr="in")
        not_liked = GlobalIDFilter(field_name="favorite_genre", exclude=True)

        class Meta:
            model = models.PatronProfile
            fields = {"postal_code": ["exact"]}

    class PatronSet(FilterSet):
        profile = RelatedFilter(ProfileSet, field_name="profile")
        liked_across = GlobalIDFilter(field_name="profile__favorite_genre")

        class Meta:
            model = models.Patron
            fields = {"name": ["exact"]}

    class GenreNode(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)
            interfaces = (relay.Node,)

    class ProfileOutput(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)
            filterset_class = ProfileSet

    class PatronOutput(DjangoType):
        class Meta:
            model = models.Patron
            fields = ("name",)
            filterset_class = PatronSet

    def profile_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: Annotated[FilterInput[ProfileSet], strawberry.argument(name="filter")],
    ) -> django_models.QuerySet[models.PatronProfile]:
        del root
        queryset = models.PatronProfile.objects.order_by("pk")
        return ProfileSet.apply_sync(where, queryset, info)

    @strawberry.type
    class ProfileQuery:
        rows: django_models.QuerySet[models.PatronProfile] = strawberry.field(
            resolver=profile_rows,
            graphql_type=list[ProfileOutput],
        )

    def patron_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: Annotated[FilterInput[PatronSet], strawberry.argument(name="filter")],
    ) -> django_models.QuerySet[models.Patron]:
        del root
        queryset = models.Patron.objects.order_by("pk")
        return PatronSet.apply_sync(where, queryset, info)

    @strawberry.type
    class PatronQuery:
        rows: django_models.QuerySet[models.Patron] = strawberry.field(
            resolver=patron_rows,
            graphql_type=list[PatronOutput],
        )

    finalize_django_types()
    return DjangoSchema(
        query=PatronQuery if over_patrons else ProfileQuery,
        types=(GenreNode,),
        config=strawberry_config(),
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "names"),
    [
        (("liked", "exact"), ["open"]),
        (("liked_any", "in_"), ["open"]),
        (("not_liked", "exact"), ["secret", "none", "decoy"]),
        (("liked_across", "exact"), ["open"]),
        (("profile_liked", "exact"), ["open"]),
        (("profile", "liked", "exact"), ["open"]),
    ],
    ids=[
        "one",
        "list",
        "excluded",
        "across",
        "flat-copy",
        "nested",
    ],
)
def test_a_declared_global_id_over_a_to_field_key_compares_the_target_key(
    path: tuple[str, ...],
    names: list[str],
) -> None:
    """The id names Genre's primary key, never the profile whose stored genre name equals it."""
    world = _world()
    over_patrons = path[0] in {"liked_across", "profile_liked", "profile"}
    schema = _global_id_schema(over_patrons=over_patrons)
    sent = relay.to_base64("library.genre", saved_pk(world.genres["open"]))
    where = published_where(schema, path, [sent] if path[0] == "liked_any" else sent)
    label = "name" if over_patrons else "postalCode"
    prefix = "patron-" if over_patrons else ""
    assert _post(schema, where, label) == {
        "data": {"rows": [{label: prefix + name} for name in names]},
    }


def _same_key_set(relation: str) -> type[FilterSet]:
    """A set comparing the ids of ``relation`` with a project lookup, ``same_key``."""

    class ProfileSet(FilterSet):
        one = GlobalIDFilter(field_name=relation, lookup_expr="same_key")
        some = GlobalIDMultipleChoiceFilter(field_name=relation, lookup_expr="same_key")

        class Meta:
            model = models.PatronProfile
            fields = ()

    return ProfileSet


def _same_key_schema(filterset: type[FilterSet] | None) -> DjangoSchema:
    """Serve every profile through ``filterset``, or none, beside the Relay types its ids name."""

    class GenreNode(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)
            interfaces = (relay.Node,)

    class PatronNode(DjangoType):
        class Meta:
            model = models.Patron
            fields = ("name",)
            interfaces = (relay.Node,)

    class ProfileNode(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)
            interfaces = (relay.Node,)
            filterset_class = filterset

    @strawberry.type
    class Query:
        rows: DjangoConnection[ProfileNode] = DjangoConnectionField(ProfileNode)

    finalize_django_types()
    return DjangoSchema(query=Query, types=(GenreNode, PatronNode), config=strawberry_config())


def _same_key_rows(schema: DjangoSchema, leaf: str, sent: str) -> JSONObject:
    where = published_where(schema, (leaf, "same_key"), [sent] if leaf == "some" else sent)
    return _post(schema, where, "edges { node { postalCode } }")


@pytest.mark.django_db
@pytest.mark.parametrize("leaf", ["one", "some"])
def test_a_global_id_over_a_plain_key_answers_a_lookup_only_the_relation_registers(
    leaf: str,
) -> None:
    """The key stores the id itself, so the relation's own lookup compares it, unjoined."""
    world = _world()
    with register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"):
        schema = _same_key_schema(_same_key_set("patron"))
        patron = world.profiles["secret"].patron
        answered = _same_key_rows(
            schema,
            leaf,
            relay.to_base64("library.patron", saved_pk(patron)),
        )
    assert answered == {"data": {"rows": {"edges": [{"node": {"postalCode": "secret"}}]}}}


@pytest.mark.django_db
@pytest.mark.parametrize("leaf", ["one", "some"])
def test_a_global_id_over_a_to_field_key_compares_by_a_lookup_of_the_target_key(
    leaf: str,
) -> None:
    """Registered on the relation and on the id column alike, the lookup compares Genre's own id."""
    world = _world()
    with (
        register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"),
        register_lookup(django_models.AutoField, Exact, lookup_name="same_key"),
        register_lookup(django_models.BigAutoField, Exact, lookup_name="same_key"),
    ):
        schema = _same_key_schema(_same_key_set("favorite_genre"))
        answered = _same_key_rows(
            schema,
            leaf,
            relay.to_base64("library.genre", saved_pk(world.genres["open"])),
        )
    assert answered == {"data": {"rows": {"edges": [{"node": {"postalCode": "open"}}]}}}


@pytest.mark.django_db
def test_a_declared_global_id_over_a_two_column_link_compares_the_target_key() -> None:
    """A label's shelf is linked by branch and code, neither of which is the id."""

    class LabelSet(FilterSet):
        on = GlobalIDFilter(field_name="shelf")
        off = GlobalIDMultipleChoiceFilter(field_name="shelf", exclude=True)

        class Meta:
            model = models.ShelfLabel
            fields = ()

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            interfaces = (relay.Node,)

    class LabelNode(DjangoType):
        class Meta:
            model = models.ShelfLabel
            fields = ("text",)
            interfaces = (relay.Node,)
            filterset_class = LabelSet

    @strawberry.type
    class Query:
        rows: DjangoConnection[LabelNode] = DjangoConnectionField(LabelNode)

    finalize_django_types()
    schema = DjangoSchema(query=Query, types=(ShelfNode,), config=strawberry_config())
    branch = models.Branch.objects.create(name="north")
    shelves = [models.Shelf.objects.create(code=code, branch=branch) for code in ("A", "B")]
    for shelf in shelves:
        _ = models.ShelfLabel.objects.create(
            branch=branch,
            shelf_code=shelf.code,
            text=shelf.code,
        )
    sent = relay.to_base64("library.shelf", saved_pk(shelves[0]))
    answers = {
        leaf: _post(
            schema,
            published_where(schema, (leaf, "exact"), [sent] if leaf == "off" else sent),
            "edges { node { text } }",
        )
        for leaf in ("on", "off")
    }
    assert answers == {
        leaf: {"data": {"rows": {"edges": [{"node": {"text": text}}]}}}
        for leaf, text in (("on", "A"), ("off", "B"))
    }


@pytest.mark.django_db
def test_a_global_id_over_an_inherited_key_answers_a_lookup_of_that_column() -> None:
    """A desk's id is its venue's, so the venue's column is compared, not the link storing it."""

    class DeskSet(FilterSet):
        desk = GlobalIDFilter(field_name="id", lookup_expr="same_key")

        class Meta:
            model = models.LendingDesk
            fields = ()

    class DeskNode(DjangoType):
        class Meta:
            model = models.LendingDesk
            fields = ("name",)
            interfaces = (relay.Node,)
            filterset_class = DeskSet

    @strawberry.type
    class Query:
        rows: DjangoConnection[DeskNode] = DjangoConnectionField(DeskNode)

    asked, _ = (models.LendingDesk.objects.create(name=name) for name in ("front", "back"))
    with (
        register_lookup(django_models.AutoField, Exact, lookup_name="same_key"),
        register_lookup(django_models.BigAutoField, Exact, lookup_name="same_key"),
    ):
        finalize_django_types()
        schema = DjangoSchema(query=Query, config=strawberry_config())
        sent = relay.to_base64("library.lendingdesk", saved_pk(asked))
        where = published_where(schema, ("desk", "same_key"), sent)
        answered = _post(schema, where, "edges { node { name } }")
    assert answered == {"data": {"rows": {"edges": [{"node": {"name": "front"}}]}}}


@pytest.mark.parametrize("served", [True, False], ids=["served", "unserved"])
def test_a_global_id_lookup_the_target_key_does_not_register_is_refused_at_build(
    *,
    served: bool,
) -> None:
    """A ``to_field`` key stores no id, so a lookup only the relation knows compares none."""
    filterset = _same_key_set("favorite_genre")
    with register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"):
        if not served:
            _ = _same_key_schema(None)
        with pytest.raises(ConfigurationError) as refused:
            _ = _same_key_schema(filterset) if served else filterset.get_filters()
    assert (
        "GlobalIDFilter 'one' has field_name 'favorite_genre' and lookup_expr 'same_key', but "
        "Django resolves no transform or lookup 'same_key' on Genre.id"
    ) in str(refused.value)


def _advised_column(refusal: str) -> str:
    """The ``field_name`` a refusal says to spell, past the relation the filter names."""
    named = re.search(r"related column is named past it: field_name '(\w+)'", refusal)
    assert named is not None, refusal
    return named[1]


@pytest.mark.django_db
@pytest.mark.parametrize("served", [True, False], ids=["served", "unserved"])
@pytest.mark.parametrize("leaf", [GlobalIDFilter, GlobalIDMultipleChoiceFilter])
@pytest.mark.parametrize(
    ("field_name", "lookup_expr", "column"),
    [
        ("favorite_genre", "iexact", "favorite_genre__id"),
        ("patron", "profile__favorite_genre__iexact", "patron__profile__favorite_genre__id"),
    ],
    ids=["named", "crossed-onto"],
)
def test_a_global_id_filter_spelled_as_its_refusal_says_answers_the_rows_the_id_names(
    field_name: str,
    lookup_expr: str,
    column: str,
    leaf: type[GlobalIDFilter | GlobalIDMultipleChoiceFilter],
    *,
    served: bool,
) -> None:
    """The decoy's profile stores the asked id as its genre's name, so the stored column is wrong advice."""
    world = _world()

    def profile_set(path: str, lookup: str) -> type[FilterSet]:
        class ProfileSet(FilterSet):
            one = leaf(field_name=path, lookup_expr=lookup)

            class Meta:
                model = models.PatronProfile
                fields = ()

        return ProfileSet

    refused_set = profile_set(field_name, lookup_expr)
    if not served:
        _ = _same_key_schema(None)
    with pytest.raises(ConfigurationError) as refused:
        _ = _same_key_schema(refused_set) if served else refused_set.get_filters()
    refusal = str(refused.value)
    assert (
        "Django resolves no transform or lookup 'iexact' on PatronProfile.favorite_genre "
        f"(ForeignKey), and a {leaf.__name__} on a relation takes only the lookups the relation "
        "registers. Spell"
    ) in refusal
    assert "every request" not in refusal
    assert _advised_column(refusal) == column

    registry.clear()
    schema = _same_key_schema(profile_set(_advised_column(refusal), "iexact"))
    sent = relay.to_base64("library.genre", saved_pk(world.genres["open"]))
    where = published_where(
        schema,
        ("one", "i_exact"),
        [sent] if leaf is GlobalIDMultipleChoiceFilter else sent,
    )
    answered = _post(schema, where, "edges { node { postalCode } }")
    assert answered == {"data": {"rows": {"edges": [{"node": {"postalCode": "open"}}]}}}


def _shelf_labels() -> tuple[django_models.Model, django_models.Model]:
    """A label joined to its shelf by branch and code, and the shelf, beside another pair."""
    branch = models.Branch.objects.create(name="north")
    first, _ = (
        (
            models.ShelfLabel.objects.create(branch=branch, shelf_code=code, text=code),
            models.Shelf.objects.create(code=code, branch=branch),
        )
        for code in ("A", "B")
    )
    return first


def _kiosk_faults() -> tuple[django_models.Model, django_models.Model]:
    """A fault and its kiosk, whose key is its venue's two parent links up, beside another pair."""
    kiosks = [models.SelfServeDesk.objects.create(name=n, kiosk_code=n) for n in ("a", "b")]
    first, _ = (models.KioskFault.objects.create(kiosk=kiosk, note="n") for kiosk in kiosks)
    return first, kiosks[0]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("relation", "linked"),
    [("shelf", _shelf_labels), ("kiosk", _kiosk_faults)],
    ids=["two-column-link", "multi-table-child"],
)
def test_a_global_id_filter_over_a_link_naming_no_column_is_told_the_targets_key(
    relation: str,
    linked: Callable[[], tuple[django_models.Model, django_models.Model]],
) -> None:
    """Neither link compares one plain column, yet the id is compared with the key past it."""
    row, target = linked()

    def schema(field_name: str) -> DjangoSchema:
        class RowSet(FilterSet):
            one = GlobalIDFilter(field_name=field_name, lookup_expr="iexact")

            class Meta:
                model = type(row)
                fields = ()

        class TargetNode(DjangoType):
            class Meta:
                model = type(target)
                fields = ("id",)
                interfaces = (relay.Node,)

        class RowNode(DjangoType):
            class Meta:
                model = type(row)
                fields = ("id",)
                interfaces = (relay.Node,)
                filterset_class = RowSet

        @strawberry.type
        class Query:
            rows: DjangoConnection[RowNode] = DjangoConnectionField(RowNode)

        finalize_django_types()
        return DjangoSchema(query=Query, types=(TargetNode,), config=strawberry_config())

    with pytest.raises(ConfigurationError) as refused:
        _ = schema(relation)
    assert _advised_column(str(refused.value)) == f"{relation}__id"

    registry.clear()
    advised = schema(_advised_column(str(refused.value)))
    sent, expected = (
        relay.to_base64(instance._meta.label_lower, saved_pk(instance))
        for instance in (target, row)
    )
    answered = _post(
        advised,
        published_where(advised, ("one", "i_exact"), sent),
        "edges { node { id } }",
    )
    assert answered == {"data": {"rows": {"edges": [{"node": {"id": expected}}]}}}


@pytest.mark.django_db
def test_a_global_id_filter_building_its_own_predicate_keeps_a_lookup_the_target_key_lacks() -> (
    None
):
    """What a project's own predicate compares is its own, so the build does not judge it."""
    world = _world()

    class NamedFilter(GlobalIDMultipleChoiceFilter):
        @override
        def get_filter_predicate(self, v: object) -> dict[str, object]:
            return {"postal_code": "open"}

    class ProfileSet(FilterSet):
        some = NamedFilter(field_name="favorite_genre", lookup_expr="same_key")

        class Meta:
            model = models.PatronProfile
            fields = ()

    with register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"):
        schema = _same_key_schema(ProfileSet)
        sent = relay.to_base64("library.genre", saved_pk(world.genres["secret"]))
        answered = _same_key_rows(schema, "some", sent)
    assert answered == {"data": {"rows": {"edges": [{"node": {"postalCode": "open"}}]}}}


def _shelf_holding_schema(*, flat: bool) -> DjangoSchema:
    """Serve books through a set reaching ``ShelfSet.holds``, a reverse key's ``same_key``, by its shelf."""

    class ShelfSet(FilterSet):
        holds = GlobalIDFilter(field_name="books", lookup_expr="same_key")

        class Meta:
            model = models.Shelf
            fields = ()

    class BookSet(FilterSet):
        shelf = RelatedFilter(ShelfSet, field_name="shelf", flat=flat)

        class Meta:
            model = models.Book
            fields = ()

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            interfaces = (relay.Node,)
            filterset_class = ShelfSet

    class BookNode(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)
            filterset_class = BookSet

    @strawberry.type
    class Query:
        rows: DjangoConnection[BookNode] = DjangoConnectionField(BookNode)

    finalize_django_types()
    return DjangoSchema(query=Query, types=(ShelfNode,), config=strawberry_config())


def test_a_global_id_lookup_a_flat_copy_cannot_compare_is_refused_naming_its_declaration() -> None:
    """The reverse key answers it, but the copy a ``RelatedFilter`` publishes compares the id column."""
    with (
        register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"),
        pytest.raises(ConfigurationError) as refused,
    ):
        _ = _shelf_holding_schema(flat=True)
    message = str(refused.value)
    assert (
        "ShelfSet: GlobalIDFilter 'holds' has field_name 'books' and lookup_expr 'same_key', but "
        "Django resolves no transform or lookup 'same_key' on Book.id"
    ) in message
    assert (
        "the column its flat copy BookSet.shelf__holds compares, so every request naming that copy "
        "would be refused. RelatedFilter BookSet.shelf publishes the copy: declare it with "
        "flat=False to publish none, "
    ) in message
    assert "every request naming the filter" not in message


def test_a_global_id_lookup_a_copy_two_hops_away_cannot_compare_names_the_inner_related_filter() -> (
    None
):
    """The set declaring the ``RelatedFilter`` next to the filter publishes every copy of it."""

    class ShelfSet(FilterSet):
        holds = GlobalIDFilter(field_name="books", lookup_expr="same_key")

        class Meta:
            model = models.Shelf
            fields = ()

    class BookSet(FilterSet):
        shelf = RelatedFilter(ShelfSet, field_name="shelf")

        class Meta:
            model = models.Book
            fields = ()

    class LoanSet(FilterSet):
        book = RelatedFilter(BookSet, field_name="book")

        class Meta:
            model = models.Loan
            fields = ()

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            interfaces = (relay.Node,)

    class BookNode(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)

    class LoanNode(DjangoType):
        class Meta:
            model = models.Loan
            fields = ("note",)
            interfaces = (relay.Node,)
            filterset_class = LoanSet

    del ShelfNode, BookNode, LoanNode
    with (
        register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"),
        pytest.raises(ConfigurationError) as refused,
    ):
        finalize_django_types()
    assert (
        "its flat copy LoanSet.book__shelf__holds compares, so every request naming that copy "
        "would be refused. RelatedFilter BookSet.shelf publishes the copy: "
    ) in str(refused.value)


@pytest.mark.django_db
def test_a_global_id_lookup_only_a_flat_copy_cannot_compare_answers_without_the_copy() -> None:
    """``flat=False`` is the remedy the refusal names: the filter itself compares the reverse key."""
    branch = models.Branch.objects.create(name="north")
    books = [
        models.Book.objects.create(
            title=code,
            shelf=models.Shelf.objects.create(code=code, branch=branch),
        )
        for code in ("A", "B")
    ]
    with register_lookup(django_models.ForeignKey, Exact, lookup_name="same_key"):
        schema = _shelf_holding_schema(flat=False)
        sent = relay.to_base64("library.book", saved_pk(books[0]))
        where = published_where(schema, ("shelf", "holds", "same_key"), sent)
        answered = _post(schema, where, "edges { node { title } }")
    assert answered == {"data": {"rows": {"edges": [{"node": {"title": "A"}}]}}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "path"),
    [("patron", "favorite_genre"), ("favorite_genre", "patron__id")],
    ids=["onto", "off"],
)
def test_a_generated_key_moved_onto_or_off_a_to_field_key_compares_what_it_lands_on(
    key: str,
    path: str,
) -> None:
    """On the link the value is the genre's primary key, never its stored name; off it, the column's."""
    world = _world()
    asked = world.genres["open"] if key == "patron" else world.profiles["open"].patron

    class ProfileSet(FilterSet):
        class Meta:
            model = models.PatronProfile
            fields = {key: ["exact"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: django_models.QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            self.filters[key].field_name = path

    class ProfileOutput(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)
            filterset_class = ProfileSet

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: Annotated[FilterInput[ProfileSet], strawberry.argument(name="filter")],
    ) -> django_models.QuerySet[models.PatronProfile]:
        del root
        return ProfileSet.apply_sync(where, models.PatronProfile.objects.order_by("pk"), info)

    @strawberry.type
    class Query:
        rows: django_models.QuerySet[models.PatronProfile] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[ProfileOutput],
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    where = published_where(schema, (key, "exact"), saved_pk(asked))
    assert _post(schema, where, "postalCode") == _profiles(world, "open")


@pytest.mark.django_db
@pytest.mark.parametrize("leaf", ["one", "some"])
def test_a_declared_global_id_into_a_model_no_type_exposes_compares_the_stored_name(
    leaf: str,
) -> None:
    """With no Genre type to say what an id carries, it stands for the link's own column."""
    world = _world()

    class ProfileSet(FilterSet):
        one = GlobalIDFilter(field_name="favorite_genre")
        some = GlobalIDMultipleChoiceFilter(field_name="favorite_genre", lookup_expr="in")

        class Meta:
            model = models.PatronProfile
            fields = {"postal_code": ["exact"]}

    class ProfileOutput(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)
            filterset_class = ProfileSet

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: Annotated[FilterInput[ProfileSet], strawberry.argument(name="filter")],
    ) -> django_models.QuerySet[models.PatronProfile]:
        del root
        queryset = models.PatronProfile.objects.order_by("pk")
        return ProfileSet.apply_sync(where, queryset, info)

    @strawberry.type
    class Query:
        rows: django_models.QuerySet[models.PatronProfile] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[ProfileOutput],
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())

    def asked(node_id: object) -> JSONObject:
        sent = relay.to_base64("library.genre", str(node_id))
        path, value = ((leaf, "in_"), [sent]) if leaf == "some" else ((leaf, "exact"), sent)
        return _post(schema, published_where(schema, path, value), "postalCode")

    assert asked("open") == _profiles(world, "open")
    assert asked(saved_pk(world.genres["open"])) == _profiles(world, "decoy")


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["open", "secret"])
def test_reverse_to_field_name_carrier_scopes_targets_without_scoping_plain_roots(
    name: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The supported name carrier compares Genre.name while hidden roots remain separately observable."""
    world = _world()

    class GenreChild(FilterSet):
        class Meta:
            model = models.Genre
            fields = {"name": ["exact"]}

    class GenreParent(FilterSet):
        fans_favorite = RelatedFilter(GenreChild, field_name="favoring_profiles__favorite_genre")
        favored_as = ModelChoiceFilter(
            field_name="favoring_profiles__favorite_genre",
            queryset=models.Genre.objects.all(),
            to_field_name="name",
        )

        class Meta:
            model = models.Genre
            fields = {"name": ["exact"]}

    class PrimaryGenre(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)
            filterset_class = GenreChild
            primary = True

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: django_models.QuerySet[models.Genre],
            info: strawberry.Info[object, object],
        ) -> django_models.QuerySet[models.Genre]:
            del info
            return queryset.exclude(name__startswith="secret")

    class BoundGenre(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)
            filterset_class = GenreParent
            primary = False

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: django_models.QuerySet[models.Genre],
            info: strawberry.Info[object, object],
        ) -> django_models.QuerySet[models.Genre]:
            del info
            return queryset.exclude(name__startswith="secret")

    class PlainGenre(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            primary = False

    class PlainProfile(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: Annotated[
                FilterInput[GenreParent] | None,
                strawberry.argument(name="filter"),
            ] = None,
        ) -> django_models.QuerySet[models.Genre]:
            queryset = models.Genre.objects.order_by("pk")
            return queryset if where is None else GenreParent.apply_sync(where, queryset, info)

        rows: django_models.QuerySet[models.Genre] = strawberry.field(
            resolver=_rows,
            graphql_type=list[PlainGenre],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        types=(PrimaryGenre, BoundGenre, PlainProfile),
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )

    def expected(names: Sequence[str]) -> JSONObject:
        return {
            "data": {
                "rows": [
                    {"id": saved_pk(world.genres[key]), "name": world.genres[key].name}
                    for key in names
                ],
            },
        }

    # Plain consumer roots include the hidden Genre and numeric-name decoy.
    # Neither can vanish as an accidental substitute for target visibility.
    assert _post(schema, {}, "id name") == expected(["open", "secret", "decoy"])
    open_where = published_where(schema, ("favored_as", "exact"), world.genres["open"].name)
    assert _post(schema, open_where, "id name") == expected(["open"])
    sqls = record_compiled_sql()
    where = published_where(schema, ("favored_as", "exact"), world.genres[name].name)
    assert _post(schema, where, "id name") == expected(["open"] if name == "open" else [])
    # ModelChoiceField.clean performs its own Genre lookup. The explicit
    # ordered consumer query is the root scan, separate from that preparation.
    roots = [
        sql for sql in root_table_sql(sqls, models.Genre) if 'ORDER BY "library_genre"."id"' in sql
    ]
    assert len(roots) == 1, sqls
    assert "EXISTS" in roots[0].upper(), roots
    assert '"favorite_genre_id"' in roots[0], roots
    assert "DISTINCT" not in roots[0].upper(), roots

"""Live HTTP tests for writes that set a relation through the columns and key values it stores.

Each write is posted to this module's own mount over the link models of
``tests/optimizer/_link_models.py`` or a model declared in the test: no fakeshop mutation
writes a relation of these shapes.

- A ``ForeignObject`` has no input of its own: a model, form or serializer write sets it
  through its carrier columns. Carriers naming a parent the parent's ``get_queryset`` hides
  answer exactly as carriers naming no parent, one error per carrier sent; a partial update
  is read with the stored carriers it leaves alone, a serializer's injected carrier as its
  ``save()`` writes it, and a ``NULL`` carrier names no parent.
- A relation bound on a ``to_field`` column takes its target's id and stores the target's key
  column, for a foreign key and for a many-to-many's through rows.
- A raw relation id names its row by the key's value, not its spelling: a decimal written with
  other digits, an instant written in another offset or without one.
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple

import django
import pytest
import strawberry
from django import forms
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from form_rows import mutation_schema, stored_rows
from graphql_client import SchemaMount, captured_sql, table_reads
from strawberry import relay
from typing_extensions import Never, override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import ModelSerializerBase, model_tables, saved_pk
from tests.optimizer._link_models import (
    LnkColumnChild,
    LnkOptionalPairChild,
    LnkPairChild,
    LnkParent,
    LnkSlugChild,
    LnkTag,
    LnkTagging,
    link_fixture_tables,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from graphql_client import JSONObject

    from django_strawberry_framework import DjangoSchema

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = SchemaMount(__name__, "graphql-relation-key-writes/")
urlpatterns = _MOUNT.urlpatterns


def _invalid(field: str) -> dict[str, object]:
    """The relation error a write answers on ``field``, whatever its value named."""
    return {
        "field": field,
        "path": [field],
        "messages": [f"Invalid id for relation '{field}'."],
        "codes": ["invalid"],
    }


def _parent_type(hiding: str) -> type[DjangoType]:
    """The primary over ``LnkParent``; its ``get_queryset`` hides the parent labelled ``hiding``."""

    class LnkParentType(DjangoType):
        class Meta:
            model = LnkParent
            fields = ("id", "label")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: models.QuerySet[LnkParent],
            info: strawberry.Info,
            **kwargs: object,
        ) -> models.QuerySet[LnkParent]:
            return queryset.exclude(label=hiding)

    return LnkParentType


class _Writes(NamedTuple):
    """The ``create`` and ``update`` mutations over one child model, and the schema serving them."""

    schema: DjangoSchema
    child_type: type[DjangoType]
    mutations: Mapping[str, type[DjangoMutation]]

    def send(
        self,
        data: Mapping[str, object],
        row: models.Model | None = None,
        *,
        selected: str = "name",
    ) -> JSONObject:
        """Create a child from ``data``, or update ``row``; the node answers ``selected``."""
        operation = "create" if row is None else "update"
        input_class = self.mutations[operation]._input_class
        assert input_class is not None
        located = ("", "") if row is None else ("$id: ID!, ", "id: $id, ")
        query = (
            f"mutation({located[0]}$data: {input_class.__name__}!) "
            f"{{ {operation}({located[1]}data: $data) {{ node {{ {selected} }} "
            "errors { field path messages codes } } }"
        )
        variables: dict[str, object] = {"data": data}
        if row is not None:
            variables["id"] = global_id_for(self.child_type, saved_pk(row))
        return _MOUNT.payload(self.schema, query, variables)


def _serve(
    child_model: type[models.Model],
    source: Mapping[str, object] | None = None,
    base: type[DjangoMutation] = DjangoMutation,
    *,
    hiding: str = "",
    **attrs: object,
) -> _Writes:
    """Serve creates and updates of ``child_model`` declared over ``source`` on ``base``.

    Without a ``source`` they are model mutations naming no ``Meta.fields``. ``hiding`` labels
    the parent the parent primary hides; ``attrs`` join each mutation's body.
    """
    _ = _parent_type(hiding)
    child_meta = {"model": child_model, "fields": "__all__", "interfaces": (relay.Node,)}
    child_type = type("LnkChildType", (DjangoType,), {"Meta": type("Meta", (), child_meta)})
    mutations: dict[str, type[DjangoMutation]] = {}
    for operation in ("create", "update"):
        meta: dict[str, object] = {
            **(source or {"model": child_model}),
            "operation": operation,
            "permission_classes": [],
        }
        body = {"Meta": type("Meta", (), meta), **attrs}
        mutations[operation] = type(f"{operation.title()}Child", (base,), body)

    @strawberry.type
    class Mutation:
        create = DjangoMutationField(mutations["create"])
        update = DjangoMutationField(mutations["update"])

    finalize_django_types()
    return _Writes(mutation_schema(Mutation), child_type, mutations)


# ---------------------------------------------------------------------------
# A ``ForeignObject`` written through its carrier columns
# ---------------------------------------------------------------------------


class _PairChildForm(forms.ModelForm[LnkPairChild]):
    class Meta:
        model = LnkPairChild
        fields = ("p_tenant", "p_code", "name")


class _PairChildSerializer(ModelSerializerBase[LnkPairChild]):
    class Meta:
        model = LnkPairChild
        fields = (
            "id",
            "p_tenant",
            "p_code",
            "name",
        )


#: Each flavor's source over ``LnkPairChild`` (the model flavor names none) and its base.
_FLAVORS: dict[str, tuple[dict[str, object] | None, type[DjangoMutation]]] = {
    "model": (None, DjangoMutation),
    "form": ({"form_class": _PairChildForm}, DjangoModelFormMutation),
    "serializer": ({"serializer_class": _PairChildSerializer}, SerializerMutation),
}


def _pair(parent: LnkParent) -> dict[str, object]:
    """The two carriers of ``LnkPairChild`` naming ``parent``."""
    return {"pTenant": parent.tenant, "pCode": parent.code}


def _tenant(parent: LnkParent) -> dict[str, object]:
    """The one carrier a partial update sends beside a stored ``p_code``."""
    return {"pTenant": parent.tenant}


def _column(parent: LnkParent) -> dict[str, object]:
    """The single carrier of ``LnkColumnChild`` naming ``parent``."""
    return {"pId": saved_pk(parent)}


_LINK_COLUMNS: dict[type[models.Model], tuple[str, ...]] = {
    LnkPairChild: ("name", "p_tenant", "p_code"),
    LnkColumnChild: ("name", "p_id"),
}


@pytest.mark.parametrize(
    ("child_model", "carriers"),
    [(LnkPairChild, _pair), (LnkColumnChild, _column)],
    ids=["two-columns", "one-column"],
)
def test_a_model_write_sets_a_foreign_object_through_its_carriers(
    child_model: type[models.Model],
    carriers: Callable[[LnkParent], dict[str, object]],
) -> None:
    """A create and an update store the carriers sent, and the answered ``parent`` follows them.

    ``pa`` and ``pb`` share ``code="A"``, so the two-column create lands on ``pb`` only when
    both carriers are written.
    """
    columns = _LINK_COLUMNS[child_model]
    with link_fixture_tables(connection):
        writes = _serve(child_model)
        seeded = stored_rows(child_model, *columns)
        parents = {parent.label: parent for parent in LnkParent.objects.all()}

        created = writes.send(
            {"name": "new", **carriers(parents["pb"])},
            selected="id name parent { label }",
        )
        row = child_model._base_manager.get(name="new")
        after_create = stored_rows(child_model, *columns)
        moved = writes.send(carriers(parents["pc"]), row, selected="name parent { label }")
        after_update = stored_rows(child_model, *columns)

    node = {
        "id": global_id_for(writes.child_type, saved_pk(row)),
        "name": "new",
        "parent": {"label": "pb"},
    }
    assert created == {"data": {"create": {"node": node, "errors": []}}}
    assert after_create == [*seeded, ("new", *carriers(parents["pb"]).values())]
    assert moved == {
        "data": {"update": {"node": {"name": "new", "parent": {"label": "pc"}}, "errors": []}},
    }
    assert after_update == [*seeded, ("new", *carriers(parents["pc"]).values())]


@pytest.mark.parametrize(
    (
        "flavor",
        "child_model",
        "operation",
        "carriers",
    ),
    [
        pytest.param("model", LnkPairChild, "create", _pair, id="model-create"),
        pytest.param("model", LnkPairChild, "update", _tenant, id="model-partial-update"),
        pytest.param("model", LnkColumnChild, "create", _column, id="model-one-column-create"),
        pytest.param("model", LnkColumnChild, "update", _column, id="model-one-column-update"),
        pytest.param("form", LnkPairChild, "create", _pair, id="form-create"),
        pytest.param("form", LnkPairChild, "update", _tenant, id="form-partial-update"),
        pytest.param("serializer", LnkPairChild, "create", _pair, id="serializer-create"),
        pytest.param(
            "serializer",
            LnkPairChild,
            "update",
            _tenant,
            id="serializer-partial-update",
        ),
    ],
)
def test_carriers_naming_a_hidden_parent_answer_exactly_as_a_missing_one(
    flavor: str,
    child_model: type[models.Model],
    operation: str,
    carriers: Callable[[LnkParent], dict[str, object]],
) -> None:
    """Carriers completing a link to a hidden row and to no row get one byte-identical refusal.

    ``pb`` is hidden. The partial update sends ``pTenant`` alone, which with ``a1``'s stored
    ``p_code`` (``"A"``) names ``pb``, or no parent. The error keys to each carrier sent, the
    ones a client could fix, and nothing is written.
    """
    source, base = _FLAVORS[flavor]
    columns = _LINK_COLUMNS[child_model]
    with link_fixture_tables(connection):
        writes = _serve(child_model, source, base, hiding="pb")
        seeded = stored_rows(child_model, *columns)
        row = child_model._base_manager.get(name="a1") if operation == "update" else None
        named = {} if operation == "update" else {"name": "new"}
        absent = LnkParent(pk=1000, tenant=9, code="Z")
        hidden_carriers = carriers(LnkParent.objects.get(label="pb"))

        hidden = writes.send({**named, **hidden_carriers}, row)
        missing = writes.send({**named, **carriers(absent)}, row)
        kept = stored_rows(child_model, *columns)

    refusal = {"node": None, "errors": [_invalid(name) for name in hidden_carriers]}
    assert hidden == {"data": {operation: refusal}}
    assert missing == hidden
    assert kept == seeded


@pytest.mark.parametrize("flavor", list(_FLAVORS))
def test_a_partial_carrier_naming_a_visible_parent_is_written(flavor: str) -> None:
    """``pCode="B"`` beside ``a1``'s stored ``p_tenant`` (``1``) names the visible ``pc``."""
    source, base = _FLAVORS[flavor]
    with link_fixture_tables(connection):
        writes = _serve(LnkPairChild, source, base, hiding="pb")
        payload = writes.send({"pCode": "B"}, LnkPairChild.objects.get(name="a1"))
        stored = stored_rows(LnkPairChild, "name", "p_tenant", "p_code")

    assert payload == {"data": {"update": {"node": {"name": "a1"}, "errors": []}}}
    assert stored == [
        ("a1", 1, "B"),
        ("a2", 1, "A"),
        ("a3", 1, "A"),
        ("b1", 2, "A"),
    ]


@pytest.mark.parametrize("flavor", list(_FLAVORS))
def test_an_update_sending_no_carrier_never_reads_the_stored_link(flavor: str) -> None:
    """Renaming ``b1``, whose stored carriers name the hidden ``pb``, attaches nothing."""
    source, base = _FLAVORS[flavor]
    with link_fixture_tables(connection):
        writes = _serve(LnkPairChild, source, base, hiding="pb")
        row = LnkPairChild.objects.get(name="b1")
        with CaptureQueriesContext(connection) as captured:
            payload = writes.send({"name": "b9"}, row)
        stored = stored_rows(LnkPairChild, "name", "p_tenant", "p_code")

    assert payload == {"data": {"update": {"node": {"name": "b9"}, "errors": []}}}
    assert stored == [
        ("a1", 1, "A"),
        ("a2", 1, "A"),
        ("a3", 1, "A"),
        ("b9", 2, "A"),
    ]
    assert table_reads(captured_sql(captured), "products_lnkparent") == {"products_lnkparent": 0}


def test_a_null_carrier_names_no_parent_and_the_other_is_written() -> None:
    """``pTenant=2``, the hidden ``pb``'s tenant, beside a stored ``NULL`` ``p_code`` is no attach."""
    with link_fixture_tables(connection):
        writes = _serve(LnkOptionalPairChild, hiding="pb")
        payload = writes.send({"pTenant": 2}, LnkOptionalPairChild.objects.get(name="o3"))
        stored = stored_rows(LnkOptionalPairChild, "name", "p_tenant", "p_code")

    assert payload == {"data": {"update": {"node": {"name": "o3"}, "errors": []}}}
    assert stored == [
        ("o1", 1, "A"),
        ("o2", None, None),
        ("o3", 2, None),
        ("o4", 9, "Z"),
    ]


def _serve_injecting(tenant: int) -> _Writes:
    """Serializer writes taking ``pCode`` and injecting ``tenant`` as ``p_tenant``; ``pb`` is hidden."""

    def get_serializer_injected_data(
        self: SerializerMutation,
        info: object,
        *,
        data: object,
        hook_context: object,
    ) -> dict[str, object]:
        del self, info, data, hook_context
        return {"p_tenant": tenant}

    return _serve(
        LnkPairChild,
        {
            "serializer_class": _PairChildSerializer,
            "exclude": ("p_tenant",),
            "injected_fields": ("p_tenant",),
        },
        SerializerMutation,
        hiding="pb",
        get_serializer_injected_data=get_serializer_injected_data,
    )


@pytest.mark.parametrize("operation", ["create", "update"])
def test_an_injected_carrier_completing_a_hidden_link_refuses_the_carrier_sent(
    operation: str,
) -> None:
    """An injected ``p_tenant`` of ``2`` beside a sent ``pCode="A"`` names the hidden ``pb``.

    The error keys to ``pCode``, the one carrier the client sent. ``a1`` stores tenant ``1``,
    under which the same ``pCode`` would name the visible ``pa``.
    """
    with link_fixture_tables(connection):
        writes = _serve_injecting(2)
        seeded = stored_rows(LnkPairChild, "name", "p_tenant", "p_code")
        row = LnkPairChild.objects.get(name="a1") if operation == "update" else None
        payload = writes.send({"name": "new", "pCode": "A"}, row)
        kept = stored_rows(LnkPairChild, "name", "p_tenant", "p_code")

    assert payload == {"data": {operation: {"node": None, "errors": [_invalid("pCode")]}}}
    assert kept == seeded


def test_an_injected_carrier_is_read_over_the_one_the_row_stores() -> None:
    """Injecting tenant ``1`` while updating ``b1``, stored on the hidden ``pb``, attaches ``pa``."""
    with link_fixture_tables(connection):
        writes = _serve_injecting(1)
        payload = writes.send({"pCode": "A"}, LnkPairChild.objects.get(name="b1"))
        stored = stored_rows(LnkPairChild, "name", "p_tenant", "p_code")

    assert payload == {"data": {"update": {"node": {"name": "b1"}, "errors": []}}}
    assert stored == [
        ("a1", 1, "A"),
        ("a2", 1, "A"),
        ("a3", 1, "A"),
        ("b1", 1, "A"),
    ]


# ---------------------------------------------------------------------------
# A relation bound on a ``to_field`` column
# ---------------------------------------------------------------------------


def _key_pc_by_the_id_of_pa() -> dict[str, LnkParent]:
    """Store ``pa``'s id as ``pc``'s ``slug``, so ``pa``'s id written as a key would link ``pc``."""
    parents = {parent.label: parent for parent in LnkParent.objects.all()}
    parents["pc"].slug = str(saved_pk(parents["pa"]))
    parents["pc"].save()
    return parents


def _parent_id(parent: LnkParent) -> str:
    """The Relay id the served parent primary gives ``parent``."""
    primary = registry.get(LnkParent)
    assert primary is not None
    return global_id_for(primary, saved_pk(parent))


@pytest.mark.parametrize(
    ("operation", "name"),
    [("create", "new"), ("update", "b1")],
    ids=["create", "update"],
)
def test_a_to_field_relation_id_stores_the_key_of_the_row_it_names(
    operation: str,
    name: str,
) -> None:
    """``parentId`` names ``pa`` by its id; the row stores ``pa``'s ``slug``, never the id sent."""
    with link_fixture_tables(connection):
        parents = _key_pc_by_the_id_of_pa()
        writes = _serve(LnkSlugChild, {"model": LnkSlugChild, "fields": ("name", "parent")})
        row = LnkSlugChild.objects.get(name=name) if operation == "update" else None
        payload = writes.send(
            {"name": name, "parentId": _parent_id(parents["pa"])},
            row,
            selected="name parent { label }",
        )
        stored = LnkSlugChild.objects.filter(name=name).values_list("parent_id", flat=True)
        keys = list(stored)

    node = {"name": name, "parent": {"label": "pa"}}
    assert payload == {"data": {operation: {"node": node, "errors": []}}}
    assert keys == ["s-a"]


@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_to_field_relation_id_naming_a_hidden_row_answers_exactly_as_a_missing_one(
    operation: str,
) -> None:
    """The hidden ``pc``'s id and an id no parent has get one refusal, and nothing is written."""
    with link_fixture_tables(connection):
        parents = _key_pc_by_the_id_of_pa()
        writes = _serve(
            LnkSlugChild,
            {"model": LnkSlugChild, "fields": ("name", "parent")},
            hiding="pc",
        )
        seeded = stored_rows(LnkSlugChild, "name", "parent_id")
        row = LnkSlugChild.objects.get(name="b1") if operation == "update" else None

        hidden = writes.send({"name": "new", "parentId": _parent_id(parents["pc"])}, row)
        missing = writes.send({"name": "new", "parentId": _parent_id(LnkParent(pk=1000))}, row)
        kept = stored_rows(LnkSlugChild, "name", "parent_id")

    assert hidden == {"data": {operation: {"node": None, "errors": [_invalid("parentId")]}}}
    assert missing == hidden
    assert kept == seeded


def test_a_many_to_many_through_to_field_keys_stores_the_key_of_each_row_named() -> None:
    """``tags`` names tags by id; the replaced through rows store each tag's ``code``."""
    parent_type = _parent_type("")

    class LnkTagType(DjangoType):
        class Meta:
            model = LnkTag
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class UpdateParent(DjangoMutation):
        class Meta:
            model = LnkParent
            operation = "update"
            fields = ("tags",)
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_parent = DjangoMutationField(UpdateParent)

    finalize_django_types()
    schema = mutation_schema(Mutation)
    with link_fixture_tables(connection):
        tags = {tag.name: tag for tag in LnkTag.objects.all()}
        parent = LnkParent.objects.get(label="pb")
        payload = _MOUNT.payload(
            schema,
            "mutation($id: ID!, $data: LnkParentTagsPartialInput!) { updateParent(id: $id, "
            "data: $data) { node { label } errors { field path messages codes } } }",
            {
                "id": global_id_for(parent_type, saved_pk(parent)),
                "data": {
                    "tags": [global_id_for(LnkTagType, saved_pk(tags[n])) for n in ("t3", "t2")],
                },
            },
        )
        links = sorted(LnkTagging.objects.values_list("parent_id", "tag_id"))

    assert payload == {"data": {"updateParent": {"node": {"label": "pb"}, "errors": []}}}
    assert links == [
        ("s-a", "c-t1"),
        ("s-a", "c-t2"),
        ("s-a", "c-t3"),
        ("s-b", "c-t2"),
        ("s-b", "c-t3"),
    ]


# ---------------------------------------------------------------------------
# A raw relation id spelled another way than its row's key
# ---------------------------------------------------------------------------


def _create_owner_naming(
    key: models.Field[Never, object],
    stored: object,
    spelled: str,
) -> tuple[JSONObject, list[tuple[object, ...]]]:
    """Create an owner naming the row keyed ``stored`` as ``spelled`` by its FK and its M2M.

    ``key`` is the target's primary key column. Returns the payload and each owner stored,
    beside the keys its two relations hold.
    """

    def model(name: str, /, **columns: object) -> type[models.Model]:
        meta = type("Meta", (), {"app_label": "products", "managed": False})
        return type(name, (models.Model,), {"__module__": __name__, "Meta": meta, **columns})

    target = model("KeySpellingTarget", key=key)
    owner = model(
        "KeySpellingOwner",
        name=models.TextField(),
        target=models.ForeignKey(target, on_delete=models.CASCADE, null=True, related_name="+"),
        targets=models.ManyToManyField(target, related_name="+"),
    )
    owner_meta = type("Meta", (), {"model": owner, "fields": ("name",)})
    _ = type("OwnerType", (DjangoType,), {"Meta": owner_meta})
    meta: dict[str, object] = {
        "model": owner,
        "operation": "create",
        "fields": ("name", "target", "targets"),
        "permission_classes": [],
    }
    create = type("CreateOwner", (DjangoMutation,), {"Meta": type("Meta", (), meta)})

    @strawberry.type
    class Mutation:
        create_owner = DjangoMutationField(create)

    finalize_django_types()
    with model_tables(target, owner):
        _ = target._base_manager.create(pk=stored)
        payload = _MOUNT.payload(
            mutation_schema(Mutation),
            "mutation($data: KeySpellingOwnerInput!) { createOwner(data: $data) { "
            "result { name } errors { field path messages codes } } }",
            {"data": {"name": "owner", "targetId": spelled, "targets": [spelled]}},
        )
        owners = stored_rows(owner, "name", "target", "targets")
    return payload, owners


_OWNER_WRITTEN: dict[str, object] = {
    "data": {"createOwner": {"result": {"name": "owner"}, "errors": []}},
}


@pytest.mark.skipif(
    connection.vendor != "sqlite" or django.VERSION < (6, 1),
    reason="SQLite stores the value it is bound, read back from Django 6.1",
)
@pytest.mark.parametrize(
    ("stored", "spelled"),
    [
        pytest.param(Decimal("2.5"), "2.50", id="trailing-zero"),
        pytest.param(Decimal(7), "7.0", id="one-fractional-zero"),
        pytest.param(Decimal(7), "7.00", id="two-fractional-zeros"),
        pytest.param(Decimal(70), "7E+1", id="exponent"),
        pytest.param(Decimal(0), "0.00", id="zero"),
    ],
)
def test_a_relation_id_spelling_a_decimal_key_with_other_digits_links_its_row(
    stored: Decimal,
    spelled: str,
) -> None:
    """``2.50`` names the stored ``2.5`` through a foreign key and a many-to-many alike."""
    key = models.DecimalField(primary_key=True, max_digits=None, decimal_places=None)

    payload, owners = _create_owner_naming(key, stored, spelled)

    assert payload == _OWNER_WRITTEN
    assert owners == [("owner", stored, stored)]


def test_a_relation_id_spelling_an_instant_in_another_offset_links_its_row() -> None:
    """An instant written at ``+02:00`` names the row stored in UTC."""
    stored = datetime.datetime(2024, 1, 1, 8, tzinfo=datetime.timezone.utc)

    payload, owners = _create_owner_naming(
        models.DateTimeField(primary_key=True),
        stored,
        "2024-01-01T10:00:00+02:00",
    )

    assert payload == _OWNER_WRITTEN
    assert owners == [("owner", stored, stored)]


@override_settings(TIME_ZONE="America/New_York")
def test_a_naive_relation_id_links_the_row_at_that_wall_clock_in_the_default_zone() -> None:
    """A naive id is made aware in ``TIME_ZONE``, as Django's lookup binds it, without its warning.

    Read in UTC, the same wall clock would name another instant and be refused.
    """
    stored = datetime.datetime(2024, 1, 1, 8, tzinfo=zoneinfo.ZoneInfo("America/New_York"))

    payload, owners = _create_owner_naming(
        models.DateTimeField(primary_key=True),
        stored,
        "2024-01-01T08:00:00",
    )

    assert payload == _OWNER_WRITTEN
    assert owners == [("owner", stored, stored)]

"""Write-pipeline resolver tests.

Private checks cover constrained-field exclusion, lookup coercion and pinned
aliases, metadata-based field indexing, row-lock and visibility re-read seams,
exception identity, transaction lifetime and update field sets.

Consumer model mutation identities, relation overrides, M2M visibility and assignment
refusals, raw-pk existence with or without registered targets, error-field names, nullable
foreign-key clears and scalar fields ending in ``_id`` are exercised over HTTP in
``examples/fakeshop/test_query/test_model_mutation_flows_api.py``. A generated column's
absence from every flavor's write input lives in
``examples/fakeshop/test_query/test_library_generated_api.py``; the composite-key update
input in ``examples/fakeshop/test_query/test_mti_composite_relations_api.py``; a
``DoesNotExist`` escaping the write, a soft-delete ``delete()`` (its row vanishing before
the snapshot included) and the nullable-column explicit ``null`` in ``test_products_api.py``
/ ``test_library_api.py``. Other consumer writes live in
``examples/fakeshop/test_query/test_products_api.py``,
``examples/fakeshop/test_query/test_library_api.py`` and
``examples/fakeshop/test_query/test_uploads_api.py``; transaction rollback lives in
``examples/fakeshop/test_query/test_mutation_atomicity.py``. JSON defaults, naive datetimes
and JSON text preflight live in
``examples/fakeshop/test_query/test_scalars_mutation_api.py``. A decimal the database cannot
hold lives in ``examples/fakeshop/test_query/test_decimal_writes_api.py``. Relations written
through carrier columns, ``to_field`` keys and other spellings of a key live in
``examples/fakeshop/test_query/test_relation_key_writes_api.py``, and a relation target
hidden while its lock waited, and a read after an async write, in
``test_mutation_atomicity.py``. ``save()`` overrides, multi-table children, the rules a
partial update validates through an unprovided column and the dates a model ``clean()`` sets
live in ``examples/fakeshop/test_query/test_model_mutation_columns_api.py``. Fakeshop's
text-mapped duration and date checks are covered by
``examples/fakeshop/test_query/test_dated_entry_writes_api.py``.
"""

from __future__ import annotations

import contextlib
import datetime
import itertools
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeAlias, TypeVar
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products.services import seed_data
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, OperationalError, connection, models, transaction
from django.db.models import Model, QuerySet
from django.db.models.functions import Lower
from django.test.utils import CaptureQueriesContext
from strawberry import relay
from strawberry.types.base import has_object_definition
from typing_extensions import Self, override

from django_strawberry_framework import (
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations import resolvers
from django_strawberry_framework.mutations import resolvers as mutation_resolvers
from django_strawberry_framework.mutations.inputs import (
    CREATE,
    editable_input_fields,
    mutation_input_field_specs,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    instance_state,
    read_attr,
    require,
)
from django_strawberry_framework.utils.errors import (
    NON_FIELD_ERROR_KEY,
    validation_error_to_field_errors,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.querysets import SyncMisuseError, visible_related_object
from django_strawberry_framework.utils.relations import is_model_class
from django_strawberry_framework.utils.typing import (
    object_result,
)
from django_strawberry_framework.utils.write_transaction import (
    managed_write_transaction,
    open_write_pipeline,
    require_write_pipeline,
    write_pipeline,
)
from tests._catalog_data import categories_from_seed, items_from_seed
from tests._idioms import (
    FETCH_MODES,
    TEST_ASYNC_RECOURSE,
    AllowAll,
    PingQuery,
    hidden_while_waited_on,
    requires_fetch_modes,
    saved_pk,
)
from tests._info import make_info, unread_info
from tests._relation_fixtures import _RpUnmanagedProductsModel as _UnmanagedProductsModel

if TYPE_CHECKING:
    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them.
    _Int: TypeAlias = models.IntegerField[float | int | str, int]
    _Text: TypeAlias = models.TextField[str, str]


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


_category_name_counter = itertools.count(1)


def _category_name() -> str:
    """A unique ``Category.name`` per call.

    ``Category.name`` is ``unique=True``; the lock tests run with ``transaction=True``
    (real commits, flushed at teardown rather than rolled back), so a fixed name
    can collide across tests depending on ordering. A per-call name keeps every
    test's category independent.
    """
    return f"Cat-{next(_category_name_counter)}"


def _schema(mutation_type: type) -> strawberry.Schema:
    """Build a finalized schema with the optimizer extension installed."""
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=PingQuery,
        mutation=mutation_type,
        extensions=[lambda: optimizer],
    )


# ---------------------------------------------------------------------------
# Products Item/Category fixtures (FK + unique_item_per_category)
# ---------------------------------------------------------------------------


def _build_item_schema(
    *,
    category_get_queryset: object | None = None,
    item_get_queryset: object | None = None,
) -> tuple[strawberry.Schema, tuple[type[DjangoType], type[DjangoType]]]:
    """Declare Item/Category primaries + create/update/delete mutations; return (schema, types)."""
    category_body: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
        ),
    }
    if category_get_queryset is not None:
        category_body["get_queryset"] = category_get_queryset
    CategoryT = type("CategoryT", (DjangoType, relay.Node), category_body)

    item_body: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {"model": product_models.Item, "fields": ("id", "name", "category"), "primary": True},
        ),
    }
    if item_get_queryset is not None:
        item_body["get_queryset"] = item_get_queryset
    ItemT = type("ItemT", (DjangoType, relay.Node), item_body)

    create_meta: dict[str, object] = {
        "model": product_models.Item,
        "operation": "create",
        "permission_classes": [AllowAll],
    }
    update_meta = {
        "model": product_models.Item,
        "operation": "update",
        "permission_classes": [AllowAll],
    }
    delete_meta = {
        "model": product_models.Item,
        "operation": "delete",
        "permission_classes": [AllowAll],
    }

    CreateItem = type("CreateItem", (DjangoMutation,), {"Meta": type("Meta", (), create_meta)})
    UpdateItem = type("UpdateItem", (DjangoMutation,), {"Meta": type("Meta", (), update_meta)})
    DeleteItem = type("DeleteItem", (DjangoMutation,), {"Meta": type("Meta", (), delete_meta)})

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)
        update_item = DjangoMutationField(UpdateItem)
        delete_item = DjangoMutationField(DeleteItem)

    finalize_django_types()
    return _schema(Mutation), (CategoryT, ItemT)


# ---------------------------------------------------------------------------
# Custom NodeID lookup on the ambient write alias.
# The HTTP identity and decoy-row verdicts live in test_model_mutation_flows_api.py;
# this builder remains for the direct coercion probe's manager-alias witness.
# ---------------------------------------------------------------------------


def _build_category_node_schema() -> tuple[strawberry.Schema, type[DjangoType]]:
    """Category primary type with ``name: relay.NodeID[str]`` + update/delete mutations.

    The Relay id encodes the non-pk ``name`` column, so the write-side locate must
    resolve the GlobalID payload (a ``name`` string) to the row's real pk via
    ``_resolve_real_pks_batched`` before ``get(pk=...)`` runs. Returns ``(schema, CategoryNode)``
    so the caller can mint the client-held GlobalID with ``global_id_for``.
    """

    class CategoryNode(DjangoType, relay.Node):
        name: relay.NodeID[str]

        class Meta:
            model = product_models.Category
            fields = ("id", "name", "description")
            primary = True

    class UpdateCategory(DjangoMutation):
        class Meta:
            model = product_models.Category
            operation = "update"
            permission_classes = [AllowAll]

    class DeleteCategory(DjangoMutation):
        class Meta:
            model = product_models.Category
            operation = "delete"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        update_category = DjangoMutationField(UpdateCategory)
        delete_category = DjangoMutationField(DeleteCategory)

    finalize_django_types()
    return _schema(Mutation), CategoryNode


@pytest.mark.django_db
def test_custom_node_id_real_pk_lookup_uses_pinned_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    """A custom NodeID lookup reads through the ambient write pipeline's alias.

    The NodeID payload identifies a non-pk column, so
    ``decode_model_global_id`` must resolve that value to a real pk before the
    mutation locates its row. The lookup is part of the write transaction's
    alias contract: a router may send reads to one alias and writes to another,
    and resolving the NodeID through the default manager would miss a row that
    exists only on the write alias. This package-level seam test pins the
    ambient pipeline recovery on the single-id path (``types/relay.py::_real_pk_source``)
    without requiring a second test database; the live sharded fakeshop suite
    exercises the same contract end to end.
    """
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    _schema, CategoryNode = _build_category_node_schema()
    target = catalog_categories[0]
    product_models.Category.objects.filter(pk=target.pk).update(
        description="before",
        is_private=False,
        name="alias-node-id",
    )
    target.refresh_from_db()
    gid = global_id_for(CategoryNode, target.name)
    manager = product_models.Category._default_manager
    using = mock.Mock(wraps=manager.using)
    monkeypatch.setattr(manager, "using", using)

    with write_pipeline("default", lock=False):
        node_id, error = resolvers.coerce_lookup_id(gid, CategoryNode)

    assert error is None
    assert node_id == saved_pk(target)
    using.assert_called_once_with("default")


def test_unprovided_exclude_keeps_constrained_co_member_drops_unrelated() -> None:
    """``_unprovided_exclude`` pins the constrained-co-member carve-out on ``Item``.

    A ``name``-only provided set keeps ``category`` OUT of the exclude set (the two
    co-participate in ``unique_item_per_category``) while ``description`` /
    ``is_private`` (unconstrained, unprovided) stay excluded.
    """
    exclude = resolvers._unprovided_exclude(product_models.Item(), {"name"})
    assert "category" not in exclude  # co-constrained with provided ``name``
    assert "description" in exclude  # unrelated, unprovided
    assert "is_private" in exclude


def test_unprovided_exclude_single_field_unique_group_kept() -> None:
    """A provided single-``unique`` field is its own group; an unprovided unrelated field is excluded."""
    # ``Category.name`` is ``unique=True`` (a 1-element group). Providing ``name``
    # keeps it validating; the unprovided ``description`` is excluded.
    exclude = resolvers._unprovided_exclude(product_models.Category(), {"name"})
    assert "name" not in exclude
    assert "description" in exclude


@pytest.mark.parametrize(
    "raw_id",
    ["5", "not-a-global-id", 5],
    ids=["raw-pk-string", "garbage", "non-string"],
)
def test_coerce_lookup_id_rejects_non_globalid(raw_id: str | int) -> None:
    """A non-GlobalID ``id:`` is a ``FieldError`` on ``id`` before any pk lookup.

    Live ``updateItem`` covers the string arms over HTTP
    (``test_products_api.py::test_update_item_malformed_id_is_field_error_no_coercion_crash``).
    GraphQL ``ID`` never delivers a Python ``int``, so the non-string arm has no
    wire shape; this helper pin is the remaining coverage.
    """

    class ItemT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    node_id, error = resolvers.coerce_lookup_id(raw_id, ItemT)
    assert node_id is None
    assert error is not None
    assert error.field == "id"


class LinkedVenue(_UnmanagedProductsModel):
    """The multi-table parent of ``LinkedDesk``."""

    name: _Text = models.TextField(blank=True, default="")


class LinkedDesk(LinkedVenue):
    """A multi-table child keyed by its own column, joined through an ordinary parent link.

    ``venue`` is a ``parent_link`` one-to-one that is not the child's primary key, and
    ``double_seats`` a generated column. No fakeshop model has either shape.
    """

    desk_id: models.AutoField[int | str, int] = models.AutoField(primary_key=True)
    venue: models.OneToOneField[LinkedVenue, LinkedVenue] = models.OneToOneField(
        LinkedVenue,
        on_delete=models.CASCADE,
        parent_link=True,
    )
    seats: _Int = models.IntegerField(default=0)
    # Unannotated: django-stubs declares ``GeneratedField`` without type parameters, so it
    # has no field generic to spell.
    double_seats = models.GeneratedField(
        expression=models.F("seats") * 2,
        output_field=models.IntegerField(),
        db_persist=True,
    )


@pytest.mark.parametrize(
    ("row", "update_fields"),
    [
        pytest.param(product_models.Item, (), id="single-table"),
        pytest.param(library_models.OpenVenue, (), id="proxy"),
        pytest.param(
            library_models.SelfServeDesk,
            (
                "name",
                "opened_on",
                "lead_ticket",
                "window_count",
                "kiosk_code",
            ),
            id="two-parent-links",
        ),
        pytest.param(LinkedDesk, ("name", "venue", "seats"), id="non-key-parent-link"),
    ],
)
def test_located_row_update_fields_names_a_multi_table_rows_loaded_non_key_columns(
    row: type[Model],
    update_fields: tuple[str, ...],
) -> None:
    """Only a row a parent link joins to a second table names columns, minus its keys.

    A single-table row and a proxy of one name nothing (``force_update`` alone covers their
    one table, and their save keeps ``update_fields=None``). A multi-table row names every
    concrete column of every table it spans except each table's primary key (both
    ``<parent>_ptr`` links of the kiosk chain) and a generated column; a parent link that is
    not the child's primary key is an ordinary column and is named, as a plain save writes
    it. Fakeshop updates no proxy, no three-table row and no row of the last shape.
    """
    assert resolvers.located_row_update_fields(row()) == update_fields


@pytest.mark.django_db
def test_located_row_update_fields_leaves_out_deferred_columns() -> None:
    """A deferred multi-table row names only its loaded columns, as Django's own save does.

    The pipeline locates a whole row, so no live update reaches a deferred one.
    """
    desk = library_models.LendingDesk.objects.create(name="Deferred", window_count=2)

    deferred = library_models.LendingDesk.objects.only("name").get(pk=desk.pk)

    assert resolvers.located_row_update_fields(deferred) == ("name",)


# ---------------------------------------------------------------------------
# Partial-update uniqueness groups: inherited declarations and referenced columns
# ---------------------------------------------------------------------------


class _UqColumns(models.Model):
    """Abstract base: ``a`` and ``b`` carry the uniqueness, ``c`` the condition or nothing."""

    a: _Text = models.TextField()
    b: _Text = models.TextField()
    c: _Text = models.TextField(blank=True, default="")

    class Meta:
        abstract = True
        app_label = "products"
        managed = False


class UqPair(_UqColumns):
    """Unique on ``(a, b)`` through a ``UniqueConstraint``."""

    class Meta(_UqColumns.Meta):
        constraints = [models.UniqueConstraint(fields=["a", "b"], name="tests_uq_pair")]


class UqTogether(_UqColumns):
    """Unique on ``(a, b)`` through ``unique_together``."""

    class Meta(_UqColumns.Meta):
        unique_together = [("a", "b")]


class UqParentPair(_UnmanagedProductsModel):
    """A multi-table parent unique on ``(a, b)`` through a ``UniqueConstraint``."""

    a: _Text = models.TextField()
    b: _Text = models.TextField()

    class Meta(_UnmanagedProductsModel.Meta):
        constraints = [models.UniqueConstraint(fields=["a", "b"], name="tests_uq_parent_pair")]


class UqChildOfPair(UqParentPair):
    """A multi-table child of ``UqParentPair`` adding the unconstrained ``c``."""

    c: _Text = models.TextField(blank=True, default="")


class UqConditional(_UqColumns):
    """Unique on ``(a, b)`` among rows whose ``b`` is not empty and ``c`` is not ``draft``.

    The condition reads ``b`` again beside ``fields`` and reads ``c`` only inside a nested
    ``Q``.
    """

    class Meta(_UqColumns.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["a", "b"],
                condition=models.Q(b__gt="") & ~models.Q(c="draft"),
                name="tests_uq_conditional",
                violation_error_code="duplicate_live",
            ),
        ]


class UqExpression(_UqColumns):
    """Unique on ``(Lower(a), b)``: an expression constraint with no ``fields``."""

    class Meta(_UqColumns.Meta):
        constraints = [models.UniqueConstraint(Lower("a"), "b", name="tests_uq_expression")]


class UqGenerated(_UqColumns):
    """Unique on ``(folded, b)``, where ``folded`` is generated from ``a``."""

    # Unannotated: django-stubs declares ``GeneratedField`` without type parameters.
    folded = models.GeneratedField(
        expression=Lower("a"),
        output_field=models.TextField(),
        db_persist=True,
    )

    class Meta(_UqColumns.Meta):
        constraints = [models.UniqueConstraint(fields=["folded", "b"], name="tests_uq_generated")]


class UqSingle(_UqColumns):
    """``a`` alone is ``unique=True``."""

    a: _Text = models.TextField(unique=True)


class UqRootPerA(_UqColumns):
    """Unique on ``a`` among root rows, its condition reading ``parent`` and the row by ``pk``.

    ``pk`` resolves to ``id``, the name the ``validate_constraints`` exclude carries.
    """

    parent: models.ForeignKey[UqRootPerA | None, UqRootPerA | None] = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )

    class Meta(_UqColumns.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["a"],
                condition=models.Q(parent__isnull=True, pk__isnull=False),
                name="tests_uq_root_per_a",
            ),
        ]


class UqChecked(_UqColumns):
    """``a`` must differ from ``b``, through a ``CheckConstraint``."""

    class Meta(_UqColumns.Meta):
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(a=models.F("b")),
                name="tests_uq_checked",
                violation_error_code="a_is_b",
            ),
        ]


class UqCheckedParent(_UnmanagedProductsModel):
    """A multi-table parent whose ``a`` must differ from ``b``, through a ``CheckConstraint``."""

    a: _Text = models.TextField()
    b: _Text = models.TextField()

    class Meta(_UnmanagedProductsModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(a=models.F("b")),
                name="tests_uq_checked_parent",
                violation_error_code="a_is_b",
            ),
        ]


class UqCheckedChild(UqCheckedParent):
    """A multi-table child of ``UqCheckedParent`` adding the unconstrained ``c``."""

    c: _Text = models.TextField(blank=True, default="")


class _PairedExpressionsConstraint(models.BaseConstraint):
    """A constraint shaped as postgres ``ExclusionConstraint`` keeps its columns.

    ``expressions`` holds ``(expression, operator)`` pairs, an expression possibly a
    bare field name, beside a ``condition``; its ``validate`` (never run here) would skip
    when ``exclude`` names any column either references, as ``ExclusionConstraint``'s does.
    """

    def __init__(
        self,
        *,
        name: str,
        expressions: list[tuple[str | Lower, str]],
        condition: models.Q,
    ) -> None:
        super().__init__(name=name)
        self.expressions = expressions
        self.condition = condition

    @override
    def deconstruct(self) -> tuple[str, Sequence[object], dict[str, object]]:
        """Carry the pairs and the condition through Django's ``clone``."""
        path, args, kwargs = super().deconstruct()
        return path, args, {**kwargs, "expressions": self.expressions, "condition": self.condition}


class UqExcluded(_UqColumns):
    """Declares a ``_PairedExpressionsConstraint`` over ``a``, ``Lower(b)``, conditioned on ``c``.

    Declared only for its groups; no table is created for it.
    """

    class Meta(_UqColumns.Meta):
        constraints = [
            _PairedExpressionsConstraint(
                name="tests_uq_excluded",
                expressions=[("a", "="), (Lower("b"), "=")],
                condition=models.Q(c="live"),
            ),
        ]


def _proxy_of(model: type[Model], name: str) -> type[Model]:
    """A proxy model over ``model``, sharing its table.

    Django keeps ``Meta.constraints`` / ``unique_together`` only on the declaring class,
    and ``models.E016`` refuses a proxy declaring any, so a proxy's own metadata is empty.
    """
    meta = type("Meta", (), {"app_label": "products", "proxy": True})
    return require(type(name, (model,), {"__module__": __name__, "Meta": meta}), is_model_class)


UqPairProxy = _proxy_of(UqPair, "UqPairProxy")
UqTogetherProxy = _proxy_of(UqTogether, "UqTogetherProxy")
UqExpressionProxy = _proxy_of(UqExpression, "UqExpressionProxy")
UqSingleProxy = _proxy_of(UqSingle, "UqSingleProxy")
UqCheckedProxy = _proxy_of(UqChecked, "UqCheckedProxy")


class UqStatus(_UnmanagedProductsModel):
    """``n`` may be negative only while ``status`` is ``draft``; ``status`` has choices."""

    a: _Text = models.TextField(blank=True, default="")
    n: _Int = models.IntegerField(default=0)
    status: _Text = models.TextField(
        choices=[("draft", "Draft"), ("live", "Live")],
        default="draft",
    )

    class Meta(_UnmanagedProductsModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(n__gte=0) | models.Q(status="draft"),
                name="tests_uq_status_n",
            ),
        ]


class UqDated(_UnmanagedProductsModel):
    """``slug`` is unique per ``pub`` date (``unique_for_date``)."""

    a: _Text = models.TextField(blank=True, default="")
    slug: _Text = models.TextField(unique_for_date="pub")
    pub: models.DateField[str | datetime.date, datetime.date] = models.DateField()


@pytest.mark.parametrize(
    ("model", "provided", "exclude"),
    [
        pytest.param(UqPairProxy, {"a"}, ["c", "id"], id="proxy"),
        pytest.param(UqPairProxy, {"c"}, ["a", "b", "id"], id="proxy-unrelated-provided"),
        pytest.param(UqTogetherProxy, {"b"}, ["c", "id"], id="unique-together-proxy"),
        pytest.param(
            UqChildOfPair,
            {"a"},
            ["c", "id", "uqparentpair_ptr"],
            id="multi-table-parent-constraint",
        ),
        pytest.param(UqConditional, {"a"}, ["id"], id="conditional"),
        pytest.param(UqConditional, {"c"}, ["id"], id="conditional-through-condition"),
        pytest.param(UqRootPerA, {"a"}, ["b", "c"], id="condition-by-relation-and-pk"),
        pytest.param(UqExpressionProxy, {"a"}, ["c", "id"], id="expression-proxy"),
        pytest.param(UqGenerated, {"a"}, ["c", "id"], id="generated-member"),
        pytest.param(UqSingleProxy, {"b"}, ["a", "c", "id"], id="single-field-unique-unprovided"),
        pytest.param(UqCheckedProxy, {"a"}, ["c", "id"], id="check-constraint-proxy"),
        pytest.param(
            UqCheckedChild,
            {"c"},
            [
                "a",
                "b",
                "id",
                "uqcheckedparent_ptr",
            ],
            id="check-constraint-unrelated-provided",
        ),
        pytest.param(UqExcluded, {"a"}, ["id"], id="exclusion-shaped-constraint"),
        pytest.param(UqDated, {"slug"}, ["a", "id"], id="unique-for-date-field"),
        pytest.param(UqDated, {"pub"}, ["a", "id"], id="unique-for-date-date"),
        pytest.param(UqDated, {"a"}, ["id", "pub", "slug"], id="unique-for-date-unrelated"),
    ],
)
def test_unprovided_exclude_keeps_every_member_of_a_group_a_provided_field_joins(
    model: type[Model],
    provided: set[str],
    exclude: list[str],
) -> None:
    """A group with a provided member keeps its other members; every other column stays out.

    The groups come from the model's and its parents' declarations and from every column a
    constraint's condition, expressions and generated members read; an unprovided column in
    no group with a provided one is excluded, as a ``partial=True`` update leaves it.
    The refusals the kept members buy are live, in
    ``test_model_mutation_columns_api.py``; the exclude set itself is on no response.
    """
    assert resolvers._unprovided_exclude(model(), provided) == exclude


def test_clean_excludes_field_validates_only_provided_columns() -> None:
    """``clean_fields`` skips every unprovided column; the checks keep a joined co-member.

    ``n`` joins the ``CheckConstraint`` over ``n`` and ``status``, so ``status`` leaves
    the uniqueness / constraint exclude while staying in the ``clean_fields`` one.
    """
    assert sorted(resolvers._column_field_names(UqStatus) - {"n"}) == ["a", "id", "status"]
    assert resolvers._unprovided_exclude(UqStatus(), {"n"}) == ["a", "id"]


@pytest.mark.django_db
def test_sync_misuse_async_get_queryset_from_sync_path() -> None:
    """A sync update over a type with an ``async def get_queryset`` raises ``SyncMisuseError``."""
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()

    async def _async_get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[product_models.Item],
        _info: strawberry.Info,
        **_kwargs: object,
    ) -> QuerySet[product_models.Item]:
        return queryset

    ItemT = type(
        "ItemT",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": product_models.Item, "fields": ("id", "name"), "primary": True},
            ),
            "get_queryset": classmethod(_async_get_queryset),
        },
    )

    class CategoryT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            primary = True

    assert registry.get(product_models.Category) is CategoryT

    class UpdateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "update"
            permission_classes = [AllowAll]

    finalize_django_types()
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="X",
        category=cat,
    )
    item.refresh_from_db()
    # Drive the sync pipeline directly (the locate path runs get_queryset); the
    # managed-transaction context stands in for the DjangoSchema execution the
    # direct call bypasses.
    with (
        managed_write_transaction("default"),
        transaction.atomic(),
        pytest.raises(SyncMisuseError),
    ):
        resolvers.resolve_mutation_sync(
            UpdateItem,
            info=make_info(),
            data=UNSET,
            id=str(global_id_for(ItemT, saved_pk(item))),
        )


@pytest.mark.django_db
def test_raw_pk_m2m_existence_check_coerces_out_of_range_pk_no_overflow() -> None:
    """An out-of-range raw-pk M2M id is treated as not-found, never a raw ``OverflowError``.

    ``decode_visible_relation_ids`` type-checks each id through the target pk
    field before any ``pk__in`` query. The default ``AutoField`` / ``BigAutoField``
    pk maps to a 32-bit ``Int`` input (so graphql-core caps it), but a target with
    an explicit ``BigIntegerField`` / ``PositiveBigIntegerField`` primary key maps
    to the arbitrary-precision ``BigInt`` input - a pk past SQLite's signed 64-bit
    range would overflow the parameter binding. Coercing first makes an
    out-of-range pk the same field-keyed ``FieldError`` a nonexistent pk yields.
    """
    m2m_field = library_models.Book._meta.get_field("genres")
    related_model = m2m_field.related_model
    assert related_model is not None
    _pks, error = resolvers._decode_relation_id_list(
        [9223372036854775808],
        graphql_name="genres",
        related_model=related_model,
        key_attname=None,
        info=unread_info(),
        relation_field=m2m_field,
    )
    assert error is not None
    assert error.field == "genres"


# ---------------------------------------------------------------------------
# Scalar field named ``<x>_id`` (spec-036)
#
# ``library.TaggedItem`` has a *scalar* ``object_id`` (a ``PositiveIntegerField``,
# emitted by the input generator) AND a ``GenericForeignKey`` ``content_object``.
# The decode index / provided-name mapping must NOT reverse ``object_id`` to a
# relation field by a blind ``_id`` suffix strip, and must NOT index the
# GFK as a decode-able FK. The reverse map is built from the shape's selected
# columns, not a string heuristic.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_model_decode_step_keeps_scalar_id_suffix_field_provided() -> None:
    """``_model_decode_step`` keeps a scalar ``<x>_id`` field under its real name (spec-036).

    The FK reversal is index-driven: ``content_type_id`` (a real FK attr) maps to
    ``content_type``, while ``object_id`` (a scalar) stays ``object_id`` - never
    mangled to ``object`` - so neither provided column lands in the ``full_clean`` exclude.
    """

    @strawberry.input
    class Probe:
        object_id: int
        tag: str
        content_type_id: int

    content_type = ContentType.objects.get_for_model(library_models.TaggedItem)
    data = Probe(object_id=5, tag="x", content_type_id=saved_pk(content_type))
    assert has_object_definition(Probe)
    specs, model_fields = mutation_input_field_specs(
        library_models.TaggedItem,
        Probe,
        editable_input_fields(library_models.TaggedItem, operation_kind=CREATE),
    )
    decoded = resolvers._model_decode_step(
        library_models.TaggedItem,
        data,
        make_info(),
        instance=None,
        specs=specs,
        model_fields=model_fields,
    )
    assert isinstance(decoded, tuple)
    assert "id" in decoded[2].fields
    assert {"object_id", "tag", "content_type"}.isdisjoint(decoded[2].fields)


def test_validation_error_to_field_errors_non_dict_uses_all_key() -> None:
    """A non-dict ``ValidationError`` (``.messages``, no ``.error_dict``) maps under the sentinel.

    ``full_clean()`` always raises with an ``error_dict`` (the keyed path), so this
    ``.messages`` fallback serves a bare ``ValidationError`` - the shape the form /
    serializer flavors and a model ``clean()`` raising a plain
    message produce. It is the documented single-source mapper, exercised directly as
    it is unreachable through the current ``full_clean`` path.
    """
    errors = validation_error_to_field_errors(ValidationError("a plain message"))
    assert [(error.field, error.messages) for error in errors] == [
        (NON_FIELD_ERROR_KEY, ["a plain message"]),
    ]


# ---------------------------------------------------------------------------
# Structured error codes + paths on the Django flat mapper (spec-039)
# ---------------------------------------------------------------------------


def test_validation_error_to_field_errors_preserves_django_codes_and_path() -> None:
    """A Django ``ValidationError``'s ``.code``s -> ``codes``; field name -> ``path``."""
    exc = DjangoValidationError(
        {"name": [DjangoValidationError("This field is required.", code="required")]},
    )
    (fe,) = validation_error_to_field_errors(exc)
    assert fe.field == "name"
    assert fe.codes == ["required"]
    assert fe.path == ["name"]


def test_validation_error_to_field_errors_non_dict_root_has_empty_path() -> None:
    """A non-dict (model-wide) Django ``ValidationError`` keys ``"__all__"`` with an EMPTY path."""
    (fe,) = validation_error_to_field_errors(
        DjangoValidationError("Whole-object problem.", code="invalid"),
    )
    assert fe.field == NON_FIELD_ERROR_KEY
    assert fe.path == []
    assert fe.codes == ["invalid"]


# ---------------------------------------------------------------------------
# Row locking on the update/delete locate (spec-039)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_locate_instance_locks_through_base_manager_subquery_by_default() -> None:
    """The default locate acquires a visibility-constrained base-manager row lock.

    The lock query must NOT be the consumer's visibility queryset with
    ``.select_for_update()`` attached (joins / unions / annotations cannot legally
    carry ``FOR UPDATE``); it is the model's base manager filtered by
    ``pk__in=<visible pks>``. The located row still respects visibility (a row
    outside the subquery is not found).
    """
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    schema_and_types = _build_item_schema()
    ItemT = schema_and_types[1][1]
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Lockable",
        category=cat,
    )
    item.refresh_from_db()

    with transaction.atomic():
        located = mutation_resolvers.locate_instance(
            ItemT,
            saved_pk(item),
            unread_info(),
            alias="default",
        )
    assert located is not None
    assert saved_pk(located) == saved_pk(item)
    # The locked read comes from the BASE manager (a plain Item row), and the
    # visibility subquery still gates it: a missing pk is None, not an error.
    with transaction.atomic():
        assert (
            mutation_resolvers.locate_instance(
                ItemT,
                saved_pk(item) + 999,
                unread_info(),
                alias="default",
            )
            is None
        )


@requires_fetch_modes
@pytest.mark.django_db
@pytest.mark.parametrize("mode_name", ["FETCH_PEERS", "FETCH_RAISE"])
@pytest.mark.parametrize("select_for_update", [True, False], ids=["locked", "unlocked"])
def test_locate_instance_loads_the_row_under_the_hook_fetch_mode(
    mode_name: str,
    *,
    select_for_update: bool,
) -> None:
    """The located row carries the fetch mode the type's ``get_queryset`` set.

    The locked locate reads the row through the base manager filtered by the visible
    primary keys, a queryset the hook never touched; it carries the visible queryset's
    mode, so the row loads its relations as a read of it does. The unlocked locate reads the
    same base-manager query without the lock.
    """
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    mode = FETCH_MODES[mode_name]

    def _hook(
        _cls: type[DjangoType],
        queryset: QuerySet[product_models.Item],
        _info: object,
    ) -> QuerySet[product_models.Item]:
        return queryset.fetch_mode(mode)

    ItemT = _build_item_schema(item_get_queryset=classmethod(_hook))[1][1]
    category = catalog_categories[0]
    product_models.Category.objects.filter(pk=category.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    category.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Lockable",
        category=category,
    )
    item.refresh_from_db()

    with transaction.atomic():
        located = mutation_resolvers.locate_instance(
            ItemT,
            saved_pk(item),
            unread_info(),
            alias="default",
            select_for_update=select_for_update,
        )
    assert located is not None
    assert instance_state(located._state).get("fetch_mode") is mode


@pytest.mark.django_db
def test_locate_instance_confirms_the_locked_row_with_a_fresh_visibility_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A locked row is located only when a second, unlocked statement still sees it.

    SQLite takes no row lock, so the re-read is forced on here; the Postgres race it
    closes is ``test_locate_instance_misses_a_row_hidden_while_its_lock_waited``.
    """
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    ItemT = _build_item_schema()[1][1]
    category = catalog_categories[0]
    product_models.Category.objects.filter(pk=category.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    category.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Lockable",
        category=category,
    )
    item.refresh_from_db()
    monkeypatch.setattr(mutation_resolvers, "locks_rows", _returning(value=True))

    with transaction.atomic(), CaptureQueriesContext(connection) as captured:
        located = mutation_resolvers.locate_instance(
            ItemT,
            saved_pk(item),
            unread_info(),
            alias="default",
        )
    assert located is not None
    assert saved_pk(located) == saved_pk(item)
    assert len(captured) == 2

    no_rows: set[object] = set()
    monkeypatch.setattr(mutation_resolvers, "rows_visible_after_lock", _returning(no_rows))
    with transaction.atomic():
        assert (
            mutation_resolvers.locate_instance(
                ItemT,
                saved_pk(item),
                unread_info(),
                alias="default",
            )
            is None
        )


_RowT = TypeVar("_RowT", bound=Model)


def _public_rows(
    _cls: type[DjangoType],
    queryset: QuerySet[_RowT],
    _info: strawberry.Info,
) -> QuerySet[_RowT]:
    """A ``get_queryset`` hook that hides every ``is_private`` row."""
    return queryset.filter(is_private=False)


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_locate_instance_misses_a_row_hidden_while_its_lock_waited() -> None:
    """Under READ COMMITTED a row the lock's wait saw hidden is not found.

    The locked statement re-reads the row after the wait but keeps its visibility
    subquery's snapshot, so it still returns the row; the fresh re-read does not.
    """
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    ItemT = _build_item_schema(item_get_queryset=classmethod(_public_rows))[1][1]
    category = catalog_categories[0]
    product_models.Category.objects.filter(pk=category.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    category.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Hidden mid-lock",
        category=category,
    )
    item.refresh_from_db()

    with hidden_while_waited_on(product_models.Item, saved_pk(item)), transaction.atomic():
        located = mutation_resolvers.locate_instance(
            ItemT,
            saved_pk(item),
            unread_info(),
            alias="default",
        )

    assert located is None


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_locate_instance_lock_blocks_a_second_connections_writer() -> None:
    """The located row stays locked until the write transaction ends."""
    seed_data(1)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()
    ItemT = _build_item_schema()[1][1]
    category = catalog_categories[0]
    product_models.Category.objects.filter(pk=category.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    category.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Lockable",
        category=category,
    )
    item.refresh_from_db()

    def _write_with_a_short_lock_timeout() -> None:
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '100ms'")
                product_models.Item.objects.filter(pk=saved_pk(item)).update(name="Overwritten")
        finally:
            connection.close()

    with transaction.atomic():
        assert mutation_resolvers.locate_instance(
            ItemT,
            saved_pk(item),
            unread_info(),
            alias="default",
        )
        with (
            ThreadPoolExecutor(max_workers=1) as other,
            pytest.raises(OperationalError, match="lock timeout"),
        ):
            other.submit(_write_with_a_short_lock_timeout).result()

    item.refresh_from_db()
    assert item.name == "Lockable"


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_visible_related_object_misses_a_target_hidden_while_its_lock_waited() -> None:
    """The single-object relation decode re-reads visibility after its row lock too."""
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    _build_item_schema(category_get_queryset=classmethod(_public_rows))
    category = catalog_categories[0]
    product_models.Category.objects.filter(pk=category.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    category.refresh_from_db()

    with (
        hidden_while_waited_on(product_models.Category, saved_pk(category)),
        transaction.atomic(),
        write_pipeline("default", lock=True),
    ):
        found = visible_related_object(
            product_models.Category,
            saved_pk(category),
            unread_info(),
            async_recourse=TEST_ASYNC_RECOURSE,
        )

    assert found is None


_T = TypeVar("_T")


def _noop(*_args: object, **_kwargs: object) -> None:
    """A patched seam that accepts any call and does nothing."""


def _returning(value: _T) -> Callable[..., _T]:
    """A patched seam that accepts any call and answers ``value`` (the same object each call)."""

    def stub(*_args: object, **_kwargs: object) -> _T:
        return value

    return stub


def _fresh_mock(*_args: object, **_kwargs: object) -> mock.MagicMock:
    """A patched seam that accepts any call and answers a NEW ``MagicMock`` each call."""
    return mock.MagicMock()


def _identity(value: object) -> object:
    return value


def _row_pk(row: object) -> object:
    return read_attr(row, "pk")


def _decode_marker(_instance: Model | None) -> tuple[str]:
    return ("decoded",)


def _write_located(
    _mutation: DjangoMutation,
    instance: Model | None,
    _decoded: object,
) -> Model | None:
    return instance


def test_locate_instance_opt_out_skips_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """``select_for_update=False`` reads the pinned visible pks through the base manager, unlocked."""
    sentinel = product_models.Category(pk=7)
    get = MagicMock(return_value=sentinel)
    located_qs = MagicMock(name="located_qs", get=get)
    base_visible = MagicMock(return_value=located_qs)
    base_locked = MagicMock()
    pinned_qs = MagicMock(name="pinned_qs")
    using = MagicMock(return_value=pinned_qs)
    visible_qs = MagicMock(name="visible_qs", using=using)
    visible_qs._db = None
    model = MagicMock(name="model")

    monkeypatch.setattr(mutation_resolvers, "model_for", _returning(model))
    monkeypatch.setattr(mutation_resolvers, "initial_queryset", _noop)
    monkeypatch.setattr(mutation_resolvers, "apply_type_visibility_sync", _returning(visible_qs))
    monkeypatch.setattr(mutation_resolvers, "base_visible_queryset", base_visible)
    monkeypatch.setattr(mutation_resolvers, "base_locked_queryset", base_locked)

    result = mutation_resolvers.locate_instance(
        DjangoType,
        7,
        unread_info(),
        alias="default",
        select_for_update=False,
    )
    assert result is sentinel
    using.assert_called_once_with("default")
    base_visible.assert_called_once_with(model, "default", pinned_qs)
    base_locked.assert_not_called()
    get.assert_called_once_with(pk=7)


# ---------------------------------------------------------------------------
# Multi-db atomic boundary (the managed write alias)
# ---------------------------------------------------------------------------


def test_write_pipeline_opens_atomic_on_managed_write_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run_write_pipeline_sync`` opens ``transaction.atomic(using=<managed alias>)``.

    The alias is resolved ONCE (by the ``DjangoSchema`` execution context, from
    ``router.db_for_write``) and published through the managed-transaction
    context; the pipeline's own atomic block - and its rollback - must ride the
    SAME alias, or a multi-db router write commits on the routed alias while
    the rollback stays on ``default``.
    """

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    del ItemType

    # No permission classes: this test is about the managed-alias atomic, not auth,
    # so the authorization phase (and its rolled-back auth-alias barrier) is a no-op.
    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = []

    finalize_django_types()

    captured: dict[str, object] = {}

    class _Atomic:
        def __init__(self, using: str | None = None) -> None:
            captured["using"] = using

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    def _refetched(*_args: object, **_kwargs: object) -> MagicMock:
        return MagicMock(pk=1)

    monkeypatch.setattr(mutation_resolvers, "model_for", _fresh_mock)
    monkeypatch.setattr(mutation_resolvers, "payload_object_slot", _returning("node"))
    monkeypatch.setattr(mutation_resolvers, "payload_cls_for", _returning(_returning("ok")))
    monkeypatch.setattr(mutation_resolvers, "authorize_or_raise", _noop)
    monkeypatch.setattr(mutation_resolvers, "refetch_optimized", _refetched)

    with (
        patch.object(transaction, "atomic", side_effect=_Atomic),
        managed_write_transaction("shard_b"),
    ):
        result = mutation_resolvers.run_write_pipeline_sync(
            CreateItem,
            info=make_info(),
            data=None,
            id_=None,
            decode_step=lambda _instance: ("decoded",),
            write_step=lambda _mutation, _instance, _decoded: product_models.Item(pk=7),
        )

    assert result == "ok"
    assert captured["using"] == "shard_b"


@pytest.mark.parametrize(
    ("permission_classes", "resolved", "granted"),
    [
        pytest.param([], [], frozenset[str](), id="opt-out"),
        pytest.param([AllowAll], [None], frozenset({"auth"}), id="declared"),
    ],
)
def test_write_pipeline_resolves_auth_aliases_only_for_declared_permission_classes(
    monkeypatch: pytest.MonkeyPatch,
    permission_classes: list[type[object]],
    resolved: list[None],
    granted: frozenset[str],
) -> None:
    """The explicit ``permission_classes = []`` opt-out resolves and grants no auth alias."""

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    del ItemType

    declared = permission_classes

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = declared

    finalize_django_types()

    calls: list[None] = []
    phases: list[frozenset[str]] = []

    def _resolve() -> frozenset[str]:
        calls.append(None)
        return frozenset({"auth"})

    @contextlib.contextmanager
    def _phase(aliases: frozenset[str]) -> Generator[None]:
        phases.append(aliases)
        yield

    def _no_atomic(using: str | None = None) -> contextlib.nullcontext[None]:
        del using
        return contextlib.nullcontext()

    monkeypatch.setattr(mutation_resolvers, "resolve_auth_aliases", _resolve)
    monkeypatch.setattr(mutation_resolvers, "authorization_phase", _phase)
    monkeypatch.setattr(mutation_resolvers, "model_for", _fresh_mock)
    monkeypatch.setattr(mutation_resolvers, "payload_object_slot", _returning("node"))
    monkeypatch.setattr(mutation_resolvers, "payload_cls_for", _returning(_returning("ok")))
    monkeypatch.setattr(mutation_resolvers, "authorize_or_raise", _noop)
    monkeypatch.setattr(mutation_resolvers, "refetch_optimized", _fresh_mock)

    with (
        patch.object(transaction, "atomic", side_effect=_no_atomic),
        managed_write_transaction("default"),
    ):
        result = mutation_resolvers.run_write_pipeline_sync(
            CreateItem,
            info=make_info(),
            data=None,
            id_=None,
            decode_step=lambda _instance: ("decoded",),
            write_step=lambda _mutation, _instance, _decoded: product_models.Item(pk=7),
        )

    assert result == "ok"
    assert calls == resolved
    assert phases == [granted]


def _pipeline_harness(
    monkeypatch: pytest.MonkeyPatch,
    *,
    operation: str = "update",
    authorize: Callable[..., object] | None = None,
) -> mock.MagicMock:
    """Scaffold ``run_write_pipeline_sync`` with mocked locate/authorize/refetch (snapshot tests)."""
    mutation_cls = MagicMock(
        **{"_mutation_meta.operation": operation, "_mutation_meta.select_for_update": False},
    )
    mutation_cls.__name__ = "SnapshotMutation"
    mutation_cls._primary_type = object()

    # A REAL identity ``to_python``: the canonical pk comparison must not be fed a
    # MagicMock whose repeated calls return one shared (always-equal) child mock. The
    # saved row's key is read as Django's ``value_from_object`` reads it, off the row.
    fake_model = MagicMock(
        __name__="Row",
        **{"_meta.pk.to_python": _identity, "_meta.pk.value_from_object": _row_pk},
    )
    monkeypatch.setattr(mutation_resolvers, "model_for", _returning(fake_model))
    monkeypatch.setattr(mutation_resolvers, "payload_object_slot", _returning("node"))
    monkeypatch.setattr(mutation_resolvers, "payload_cls_for", _returning(_returning("ok")))
    # ``**_kwargs`` absorbs the pinned ``using=`` alias the pipeline threads to the
    # real decode; this harness asserts drift handling, not alias propagation
    # (``test_custom_node_id_real_pk_lookup_uses_pinned_alias`` owns that).
    monkeypatch.setattr(mutation_resolvers, "coerce_lookup_id", _returning((7, None)))
    monkeypatch.setattr(mutation_resolvers, "check_instance_write_alias", _noop)
    monkeypatch.setattr(
        mutation_resolvers,
        "authorize_or_raise",
        authorize if authorize is not None else _noop,
    )
    monkeypatch.setattr(mutation_resolvers, "refetch_optimized", _fresh_mock)
    return mutation_cls


def test_pipeline_snapshots_authorized_pk_before_permission_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The authorized pk is captured BEFORE the permission hook can touch the mutable instance.

    A malicious ``check_permission`` re-pointing ``instance.pk`` at a hidden row must not
    poison the snapshot the saved-result validation compares against: the write step
    returning the (mutated) instance fails the flavor-independent backstop.
    """
    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )

    def evil_authorize(*_args: object, **_kwargs: object) -> None:
        located.pk = 999  # re-point at a hidden row AFTER authorization

    mutation_cls = _pipeline_harness(monkeypatch, authorize=evil_authorize)
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(ConfigurationError, match="must write the row that was authorized"),
    ):
        object_result(
            mutation_resolvers.run_write_pipeline_sync,
            mutation_cls,
            info=None,
            data=None,
            id_="ignored",
            decode_step=_decode_marker,
            write_step=_write_located,
        )


def test_pipeline_rejects_pk_drift_during_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An update permission hook re-pointing ``instance.pk`` fails closed with the drift error."""
    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )

    def drifting_authorize(*_args: object, **_kwargs: object) -> None:
        located.pk = 8

    mutation_cls = _pipeline_harness(monkeypatch, authorize=drifting_authorize)
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(ConfigurationError) as exc,
    ):
        object_result(
            mutation_resolvers.run_write_pipeline_sync,
            mutation_cls,
            info=None,
            data=None,
            id_="ignored",
            decode_step=_decode_marker,
            write_step=_write_located,
        )
    assert str(exc.value) == (
        f"{introspection.name(mutation_cls)}: the located instance's pk changed from 7 to 8 during "
        "authorization; an update must write the row that was authorized, never a "
        "substituted one."
    )


def test_pipeline_pk_drift_hostile_repr_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pk forged by a hook renders through its own ``__repr__``; what that raises propagates.

    The drift is still refused before the write; the diagnostic names the forged pk
    through its ``repr``, so the forged object's own exception surfaces in place of
    the ``ConfigurationError``.
    """

    class _HostilePk:
        @override
        def __repr__(self) -> str:
            raise RuntimeError("hostile pk repr")

    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )

    def evil_authorize(*_args: object, **_kwargs: object) -> None:
        located.pk = _HostilePk()

    mutation_cls = _pipeline_harness(monkeypatch, authorize=evil_authorize)
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(RuntimeError, match="hostile pk repr"),
    ):
        object_result(
            mutation_resolvers.run_write_pipeline_sync,
            mutation_cls,
            info=None,
            data=None,
            id_="ignored",
            decode_step=_decode_marker,
            write_step=_write_located,
        )


def test_pipeline_publishes_authorized_pk_on_write_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The post-locate snapshot is published on the write-pipeline context for the flavors."""
    located = product_models.Item(pk=7)
    seen: dict[str, object] = {}

    def probe_authorize(*_args: object, **_kwargs: object) -> None:
        seen["authorized_pk"] = require_write_pipeline().authorized_pk

    mutation_cls = _pipeline_harness(monkeypatch, authorize=probe_authorize)
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
    ):
        result = object_result(
            mutation_resolvers.run_write_pipeline_sync,
            mutation_cls,
            info=None,
            data=None,
            id_="ignored",
            decode_step=_decode_marker,
            write_step=_write_located,
        )
    assert result == "ok"
    assert seen["authorized_pk"] == 7


def test_delete_pipeline_rejects_pk_drift_during_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete permission hook re-pointing ``instance.pk`` fails closed before any delete."""
    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )

    def evil_authorize(*_args: object, **_kwargs: object) -> None:
        located.pk = 999  # re-point at a hidden row AFTER authorization

    mutation_cls = _pipeline_harness(
        monkeypatch,
        operation="delete",
        authorize=evil_authorize,
    )
    mutation_cls.configure_mock(**{"_mutation_meta.permission_classes": []})
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(ConfigurationError, match="pk changed"),
    ):
        object_result(mutation_resolvers._run_delete, mutation_cls, info=None, id_="ignored")


def test_delete_pipeline_pk_drift_hostile_repr_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete-path pk forged by a hook renders through its own ``__repr__``; it propagates.

    The drift is still refused before any delete; the diagnostic names the forged pk
    through its ``repr``, so the forged object's own exception surfaces in place of
    the ``ConfigurationError``.
    """

    class _HostilePk:
        @override
        def __repr__(self) -> str:
            raise RuntimeError("hostile pk repr")

    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )

    def evil_authorize(*_args: object, **_kwargs: object) -> None:
        located.pk = _HostilePk()

    mutation_cls = _pipeline_harness(
        monkeypatch,
        operation="delete",
        authorize=evil_authorize,
    )
    mutation_cls.configure_mock(**{"_mutation_meta.permission_classes": []})
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(RuntimeError, match="hostile pk repr"),
    ):
        object_result(mutation_resolvers._run_delete, mutation_cls, info=None, id_="ignored")


def test_delete_pipeline_refuses_a_located_row_that_is_not_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The delete write step takes only a model row; any other located value raises ``TypeError``.

    ``locate_instance`` answers a model row or ``None``; the write step's guard holds that
    contract after authorization, before any snapshot or delete runs.
    """
    located = SimpleNamespace(
        pk=7,
        get_deferred_fields=set,
        _meta=SimpleNamespace(concrete_fields=[]),
    )
    mutation_cls = _pipeline_harness(monkeypatch, operation="delete")
    mutation_cls.configure_mock(**{"_mutation_meta.permission_classes": []})
    monkeypatch.setattr(mutation_resolvers, "locate_instance", _returning(located))

    with (
        patch.object(transaction, "atomic"),
        managed_write_transaction("default"),
        pytest.raises(TypeError, match="expected an instance of"),
    ):
        object_result(mutation_resolvers._run_delete, mutation_cls, info=None, id_="ignored")


def test_delete_pipeline_rides_shared_write_skeleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete supplies a snapshot ``tail_step``; locate/auth/atomic live in the skeleton."""
    seen: dict[str, object] = {}

    def fake_pipeline(
        _mutation_cls: object,
        _info: object,
        data: object,
        id_: object,
        *,
        decode_step: object,
        write_step: object,
        tail_step: object = None,
    ) -> str:
        del decode_step, write_step  # the delete resolver passes the pipeline steps by keyword
        seen["data"] = data
        seen["id"] = id_
        seen["tail_step"] = tail_step
        return "ridden"

    monkeypatch.setattr(mutation_resolvers, "run_write_pipeline_sync", fake_pipeline)
    monkeypatch.setattr(mutation_resolvers, "payload_cls_for", _returning(object))
    monkeypatch.setattr(mutation_resolvers, "payload_object_slot", _returning("node"))

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    class DeleteItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "delete"

    finalize_django_types()
    assert DeleteItem._primary_type is ItemType
    result = mutation_resolvers._run_delete(DeleteItem, info=unread_info(), id_="gid")
    assert result == "ridden"
    assert seen["data"] is None
    assert seen["id"] == "gid"
    assert callable(seen["tail_step"])


def test_bound_model_fields_refuses_a_delete_mutation() -> None:
    """A delete has no input, so the bind stashes no model-field index for a decode to read."""

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    class DeleteItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "delete"

    finalize_django_types()
    assert DeleteItem._primary_type is ItemType
    with pytest.raises(TypeError, match="DeleteItem holds no bound model-field index"):
        mutation_resolvers._bound_model_fields(DeleteItem)


@pytest.mark.django_db
def test_assign_m2m_integrity_error_contained_in_envelope() -> None:
    """IntegrityError during M2M assignment is returned as the constraint FieldError envelope."""

    class CategoryType(DjangoType, relay.Node):
        class Meta:
            model = product_models.Category
            fields = ("id", "name", "description")

    assert registry.get(product_models.Category) is CategoryType

    class CreateCategoryMutation(DjangoMutation):
        class Meta:
            model = product_models.Category
            operation = "create"
            permission_classes = [AllowAll]

    finalize_django_types()
    cat = product_models.Category(name=_category_name())

    with patch(
        "django_strawberry_framework.mutations.resolvers._assign_m2m",
        side_effect=IntegrityError("constraint failed"),
    ):
        decoded = resolvers._ModelDecoded(
            cat,
            [("fake_m2m", [1, 2])],
            resolvers.CleanExcludes([], []),
            {},
        )
        with managed_write_transaction("default"), open_write_pipeline(CreateCategoryMutation):
            failure = resolvers._model_write_step(
                CreateCategoryMutation,
                None,
                decoded,
                specs=CreateCategoryMutation._input_field_specs,
            )
        assert isinstance(failure, resolvers.StepFailure)
        errors = failure.errors
        assert len(errors) == 1
        assert errors[0].field == NON_FIELD_ERROR_KEY
        assert errors[0].codes == ["constraint"]


@pytest.mark.django_db
def test_delete_integrity_error_contained_in_envelope() -> None:
    """IntegrityError during instance.delete() is returned as the constraint FieldError envelope."""
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    cat.refresh_from_db()

    with patch.object(
        product_models.Category,
        "delete",
        side_effect=IntegrityError("FK constraint on delete"),
    ):
        errors = resolvers._delete_or_field_errors(cat)
        assert isinstance(errors, list)
        assert len(errors) == 1
        assert errors[0].field == NON_FIELD_ERROR_KEY
        assert errors[0].codes == ["constraint"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "returned",
    [
        None,
        1,
        (1,),
        (1, None),
    ],
    ids=[
        "none",
        "int",
        "one-tuple",
        "pair-without-dict",
    ],
)
def test_delete_without_a_count_is_success(returned: object) -> None:
    """A ``delete()`` returning anything but Django's ``(total, per_model)`` pair succeeds.

    Only Django's own pair reports the target model's count, so another return (a
    soft-delete override's ``None``) reports no count and answers no envelope, never a
    top-level ``TypeError`` / ``ValueError`` from unpacking it.
    """
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    cat.refresh_from_db()

    with patch.object(product_models.Category, "delete", return_value=returned):
        assert resolvers._delete_or_field_errors(cat) is None


@pytest.mark.django_db
def test_delete_of_zero_target_rows_is_conflict() -> None:
    """Django's pair with the target model's count zero is the ``conflict`` envelope on ``id``."""
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_category_name(),
    )
    cat.refresh_from_db()

    with patch.object(product_models.Category, "delete", return_value=(0, {})):
        errors = resolvers._delete_or_field_errors(cat)
    assert isinstance(errors, list)
    assert [(error.field, error.codes) for error in errors] == [("id", ["conflict"])]

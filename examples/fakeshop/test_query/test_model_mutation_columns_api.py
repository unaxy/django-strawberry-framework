"""Live HTTP tests for a model mutation over the save overrides, tables and rules its columns carry.

Each write is posted to this module's own mount over tables the test makes: no fakeshop
model a mutation writes has these shapes.

- A ``save()`` override: one saving twice creates a row Django keys and is the ``constraint``
  envelope on a client's key; one filling an omitted ``blank=True, null=False`` column writes,
  and a constraint reading a column ``save()`` fills runs without validating that column.
- A multi-table child: a refused parent-table INSERT names the child's own ``None`` column, a
  child joined by a parent link that is not its key takes one ``UPDATE`` per table, and a child
  with no column of its own, deleted after the locate, is ``conflict`` before any ``UPDATE``.
- A partial update keeps validating the unprovided members of every rule a provided column
  joins (``UniqueConstraint``, ``unique_together``, ``CheckConstraint``, ``unique_for_date``),
  wherever the rule is declared and however it reads them, and never validates such a member
  as a field; a provided column that failed validation leaves its uniqueness checks.
- A date a model ``clean()`` sets on a provided column and the column cannot store is that
  field's error, one on an unprovided column the application's own exception; a ``DateField``'s
  date check in year 9999 is written west of UTC, and an ``OverflowError`` a model's own
  ``validate_unique()`` raises is never the date check's error.
- Through the model and ``ModelForm`` flavors, a null date skips its date checks, a year the
  zone cannot bound is reported beside another date's duplicate, and one no query compiles (a
  default manager answering ``none()``) is written.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

import pytest
import strawberry
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.db.models.functions import Lower
from django.db.models.signals import post_save, pre_save
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from form_rows import mutation_schema, row_form, stored_rows
from graphql_client import (
    CONFLICT_ERRORS,
    DeleteAfterAuthorization,
    JSONObject,
    SchemaMount,
    captured_sql,
    statement_shapes,
)
from typing_extensions import override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.utils._narrowing import pk_of, read_attr, require_instance
from django_strawberry_framework.utils.typing import call_forwarded
from tests._idioms import model_tables

if TYPE_CHECKING:
    from django_strawberry_framework import DjangoSchema

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = SchemaMount(__name__, "graphql-model-columns/")
urlpatterns = _MOUNT.urlpatterns


def _model(
    name: str,
    base: type[models.Model] = models.Model,
    options: Mapping[str, object] | None = None,
    /,
    **attrs: object,
) -> type[models.Model]:
    """An unmanaged model ``name`` over ``base``: its columns, its methods and ``Meta`` options."""
    meta = {"app_label": "products", "managed": False, **(options or {})}
    namespace = {"__module__": __name__, "Meta": type("Meta", (), meta), **attrs}
    return type(name, (base,), namespace)


class _Write(NamedTuple):
    """A served ``write`` mutation and the schema it is declared on."""

    mutation: type[DjangoMutation]
    schema: DjangoSchema

    def send(
        self,
        data: Mapping[str, object],
        row: models.Model | None = None,
        *,
        selected: Sequence[str],
    ) -> JSONObject:
        """Create a row from ``data``, or update ``row``; the result answers ``selected``."""
        input_class = self.mutation._input_class
        assert input_class is not None
        located = ("$id: ID!, ", "id: $id, ") if row is not None else ("", "")
        query = (
            f"mutation({located[0]}$data: {input_class.__name__}!)\n"
            f"{{ write({located[1]}data: $data) {{ result {{ {' '.join(selected)} }} "
            "errors { field messages codes path } } }"
        )
        variables = {"data": data} if row is None else {"id": str(pk_of(row)), "data": data}
        return _MOUNT.payload(self.schema, query, variables)


def _declare(
    model_class: type[models.Model],
    operation: str,
    fields: tuple[str, ...],
    flavor: str = "model",
) -> _Write:
    """Declare ``operation`` over ``fields`` of ``model_class`` through the ``flavor`` mutation."""
    type_meta = type("Meta", (), {"model": model_class, "fields": fields})
    _ = type("RowType", (DjangoType,), {"Meta": type_meta})
    source: dict[str, dict[str, object]] = {
        "model": {"model": model_class, "fields": fields},
        "form": {"form_class": row_form(model_class)},
    }
    bases: dict[str, type[DjangoMutation]] = {
        "model": DjangoMutation,
        "form": DjangoModelFormMutation,
    }
    access: dict[str, object] = {"operation": operation, "permission_classes": []}
    options = {**source[flavor], **access}
    mutation = type("WriteRow", (bases[flavor],), {"Meta": type("Meta", (), options)})

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    finalize_django_types()
    return _Write(mutation, mutation_schema(Mutation))


def _create(
    model_class: type[models.Model],
    fields: tuple[str, ...],
    data: Mapping[str, object],
) -> JSONObject:
    """Create a row from ``data`` through a mutation over ``fields``."""
    return _declare(model_class, "create", fields).send(data, selected=fields)


def _update(
    row: models.Model,
    fields: tuple[str, ...],
    data: Mapping[str, object],
    selected: Sequence[str] | None = None,
) -> JSONObject:
    """Update ``row`` from ``data`` through a mutation over ``fields``."""
    return _declare(type(row), "update", fields).send(data, row, selected=selected or fields)


def _written(**result: object) -> dict[str, object]:
    """The payload of a write answering ``result``."""
    return {"data": {"write": {"result": result, "errors": []}}}


def _error(field: str, message: str, *codes: str) -> dict[str, object]:
    """One ``FieldError`` of ``field``."""
    path = [] if field == "__all__" else [field]
    return {
        "field": field,
        "messages": [message],
        "codes": list(codes),
        "path": path,
    }


def _refused(*errors: dict[str, object]) -> dict[str, object]:
    """The payload of a write refused with ``errors``."""
    return {"data": {"write": {"result": None, "errors": list(errors)}}}


def _raised(message: str) -> dict[str, object]:
    """The response of a write whose exception, reading ``message``, reached the top level."""
    error = {"message": message, "locations": [{"line": 2, "column": 3}], "path": ["write"]}
    return {"data": None, "errors": [error]}


# ---------------------------------------------------------------------------
# A model's own ``save()``
# ---------------------------------------------------------------------------


def _save_twice(row: models.Model, *args: object, **kwargs: object) -> None:
    """A ``save()`` saving a second time to fill ``slug``."""
    _ = call_forwarded(models.Model.save, (row, *args), kwargs)
    vars(row)["slug"] = f"saved-{pk_of(row)}"
    _ = call_forwarded(models.Model.save, (row, *args), kwargs)


def test_a_save_override_saving_twice_creates_a_row_django_keys() -> None:
    """On a key Django assigns, an override's second save updates the row its first inserted.

    Such a create takes a plain ``save()``; one on a client's key does not
    (``test_a_save_override_saving_twice_on_a_client_key_is_the_constraint_envelope``).
    """
    model_class = _model(
        "TwiceSaved",
        slug=models.TextField(blank=True, default=""),
        save=_save_twice,
    )
    with model_tables(model_class):
        payload = _create(model_class, ("slug",), {"slug": ""})
        assert payload == _written(slug="saved-1")
        assert stored_rows(model_class, "pk", "slug") == [(1, "saved-1")]


def test_a_save_override_saving_twice_on_a_client_key_is_the_constraint_envelope() -> None:
    """On a client-assigned key an override's second save is refused, nothing written.

    The create INSERTs, and the override forwards ``force_insert`` to both saves, so the
    second is the ``constraint`` envelope, as under ``QuerySet.create``.
    """
    model_class = _model(
        "TwiceSavedKeyed",
        code=models.TextField(primary_key=True),
        slug=models.TextField(blank=True, default=""),
        save=_save_twice,
    )
    with model_tables(model_class):
        payload = _create(model_class, ("code", "slug"), {"code": "K1"})
        assert payload == _refused(
            _error("__all__", "A database constraint was violated.", "constraint"),
        )
        assert stored_rows(model_class, "pk", "slug") == []


def _save_filling_amount(row: models.Model, *args: object, **kwargs: object) -> None:
    """A ``save()`` filling an ``amount`` of ``None`` in."""
    if vars(row)["amount"] is None:
        vars(row)["amount"] = 5
    _ = call_forwarded(models.Model.save, (row, *args), kwargs)


def test_create_omitting_a_column_a_save_override_fills_in_writes() -> None:
    """An omitted ``blank=True, null=False`` column a model ``save()`` fills in writes.

    The create diagnoses an omitted column only after its INSERT fails
    (``_model_write_step``), never before the save (django-trac 13776): the row reaches
    ``save()`` holding ``None``, and the override's ``5`` is stored.
    """
    model_class = _model(
        "OmittedAmount",
        amount=models.IntegerField(blank=True),
        save=_save_filling_amount,
    )
    with model_tables(model_class):
        payload = _create(model_class, ("amount",), {})
        assert payload == _written(amount=5)
        assert stored_rows(model_class, "amount") == [(5,)]


def _save_filling_slug(row: models.Model, *args: object, **kwargs: object) -> None:
    """A ``save()`` filling an empty ``slug`` from ``name``."""
    if not read_attr(row, "slug"):
        vars(row)["slug"] = str(read_attr(row, "name")).lower()
    _ = call_forwarded(models.Model.save, (row, *args), kwargs)


def test_create_validates_a_constraint_over_a_column_save_fills_without_field_validating_it() -> (
    None
):
    """A create leaving out ``slug`` saves: the constraint runs, ``slug`` is not field-validated.

    ``published`` joins the conditional constraint over ``slug``, so the constraint runs
    against the row (no published row carries the empty slug), while the unprovided
    ``slug`` is left to ``save()``, which fills it, instead of failing ``blank``.
    """
    live_slug = models.UniqueConstraint(
        fields=["slug"],
        condition=models.Q(published=True),
        name="live_published_slug",
    )
    model_class = _model(
        "Slugged",
        models.Model,
        {"constraints": [live_slug]},
        name=models.TextField(),
        slug=models.TextField(),
        published=models.BooleanField(default=False),
        save=_save_filling_slug,
    )
    with model_tables(model_class):
        payload = _create(
            model_class,
            ("name", "published"),
            {"name": "Hello", "published": True},
        )
        assert payload == _written(name="Hello", published=True)
        assert stored_rows(model_class, "name", "slug") == [("Hello", "hello")]


# ---------------------------------------------------------------------------
# A multi-table child
# ---------------------------------------------------------------------------


def _writes(captured: CaptureQueriesContext) -> list[str]:
    """The ``INSERT`` and ``UPDATE`` shapes captured, in order."""
    shapes = statement_shapes(captured_sql(captured))
    return [shape for shape in shapes if shape.startswith(("INSERT", "UPDATE"))]


def test_child_create_refused_at_its_parent_table_names_the_child_tables_null_column() -> None:
    """A multi-table child's refused save answers the ``None`` column that save writes.

    A competing writer takes the parent's unique ``slug`` after validation (a ``pre_save``
    receiver stands in for it, on the create's own connection), so the parent-table INSERT is
    refused, while the omitted ``seats`` the same save writes to the child table holds
    ``None``. One ``Model.save()`` writes both tables, so its ``seats`` is named, as for a
    single-table row; the competing row rolls back with the create.
    """
    venue = _model("SlugVenue", slug=models.TextField(unique=True))
    desk = _model("SlugDesk", venue, seats=models.IntegerField(blank=True))

    def insert_competing_venue(**_kwargs: object) -> None:
        _ = venue._base_manager.bulk_create([venue(slug="taken")])

    with model_tables(venue, desk):
        pre_save.connect(insert_competing_venue, sender=desk, weak=False)
        try:
            payload = _create(desk, ("slug", "seats"), {"slug": "taken"})
        finally:
            _ = pre_save.disconnect(insert_competing_venue, sender=desk)
        assert payload == _refused(_error("seats", "This field cannot be null.", "null"))
        assert (stored_rows(venue, "slug"), stored_rows(desk, "seats")) == ([], [])


def test_update_through_a_parent_link_that_is_no_key_updates_both_tables() -> None:
    """A multi-table row joined by an ordinary parent link saves as two ``UPDATE`` s.

    ``venue`` is a ``parent_link`` one-to-one that is not the child's primary key and
    ``double_seats`` a generated column: Django accepts the named parent link and leaves the
    generated column to the database, and each table takes one ``UPDATE``, no ``INSERT``.
    """
    venue = _model("TiedVenue", name=models.TextField(blank=True, default=""))
    desk = _model(
        "TiedDesk",
        venue,
        desk_id=models.AutoField(primary_key=True),
        venue=models.OneToOneField(venue, on_delete=models.CASCADE, parent_link=True),
        seats=models.IntegerField(default=0),
        double_seats=models.GeneratedField(
            expression=models.F("seats") * 2,
            output_field=models.IntegerField(),
            db_persist=True,
        ),
    )
    with model_tables(venue, desk):
        row = desk._base_manager.create(name="Linked", seats=2)
        with CaptureQueriesContext(connection) as captured:
            payload = _update(row, ("name", "seats"), {"name": "Renamed", "seats": 5})
        assert payload == _written(name="Renamed", seats=5)
        assert _writes(captured) == ['UPDATE "products_tiedvenue"', 'UPDATE "products_tieddesk"']
        assert stored_rows(desk, "name", "seats", "double_seats") == [("Renamed", 5, 10)]


@pytest.mark.parametrize("flavor", ["model", "form"])
def test_update_of_a_columnless_child_table_deleted_after_the_locate_is_conflict(
    flavor: str,
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A child table naming no ``update_fields`` column is checked before the save.

    Django counts a table that contributes no column to ``update_fields`` as updated without
    a statement, so a desk whose own table row was deleted after the locate would save its
    venue and fire ``post_save`` on a desk that no longer exists. The pre-save existence
    check answers ``conflict`` instead: no ``UPDATE`` runs, no ``post_save`` fires, and the
    rollback restores the desk row.
    """
    venue = _model("BareVenue", name=models.TextField(blank=True, default=""))
    desk = _model("BareDesk", venue)
    saved: list[object] = []

    def record(sender: object, **_kwargs: object) -> None:
        saved.append(sender)

    with model_tables(venue, desk):
        row = desk._base_manager.create(name="Bare")
        write = _declare(desk, "update", ("name",), flavor)
        delete_after_authorization(
            write.mutation,
            lambda: desk._base_manager.get(pk=pk_of(row)).delete(keep_parents=True),
        )
        post_save.connect(record, sender=desk, weak=False)
        try:
            with CaptureQueriesContext(connection) as captured:
                payload = write.send({"name": "Renamed"}, row, selected=("name",))
        finally:
            _ = post_save.disconnect(record, sender=desk)
        assert payload == _refused({**CONFLICT_ERRORS[0], "path": ["id"]})
        assert _writes(captured) == []
        assert saved == []
        assert stored_rows(desk, "pk", "name") == [(pk_of(row), "Bare")]


# ---------------------------------------------------------------------------
# A rule a partial update provides one member of
# ---------------------------------------------------------------------------


class _Shape(NamedTuple):
    """The model a mutation writes and the tables it spans, parents first."""

    model: type[models.Model]
    tables: tuple[type[models.Model], ...]


_ABC = ("a", "b", "c")


def _abc(
    name: str,
    base: type[models.Model] = models.Model,
    options: Mapping[str, object] | None = None,
    /,
    **attrs: object,
) -> type[models.Model]:
    """A model whose ``a`` and ``b`` carry the rule, and ``c`` a condition or nothing."""
    columns: dict[str, object] = {
        "a": models.TextField(),
        "b": models.TextField(),
        "c": models.TextField(blank=True, default=""),
    }
    return _model(name, base, options, **{**columns, **attrs})


def _pair_row(options: Mapping[str, object], **attrs: object) -> _Shape:
    """One table declaring ``options``."""
    model_class = _abc("PairRow", models.Model, options, **attrs)
    return _Shape(model_class, (model_class,))


def _abstract_pair(options: Mapping[str, object]) -> _Shape:
    """One table whose abstract base declares ``options``."""
    base = _abc("PairBase", models.Model, {**options, "abstract": True})
    model_class = type("PairRow", (base,), {"__module__": __name__})
    return _Shape(model_class, (model_class,))


def _child_of_pair(options: Mapping[str, object]) -> _Shape:
    """A multi-table child adding ``c`` to a parent of ``a`` and ``b`` declaring ``options``."""
    parent = _model(
        "PairParent",
        models.Model,
        options,
        a=models.TextField(),
        b=models.TextField(),
    )
    child = _model("PairChild", parent, c=models.TextField(blank=True, default=""))
    return _Shape(child, (parent, child))


def _root_per_a() -> _Shape:
    """``a`` unique among root rows, the condition reading ``parent`` and the row by ``pk``."""
    condition = models.Q(parent__isnull=True, pk__isnull=False)
    root = models.UniqueConstraint(fields=["a"], condition=condition, name="live_root_per_a")
    return _pair_row(
        {"constraints": [root]},
        parent=models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE),
    )


def _generated_member() -> _Shape:
    """Unique on ``(folded, b)``, ``folded`` generated from ``a``."""
    return _pair_row(
        {"constraints": [models.UniqueConstraint(fields=["folded", "b"], name="live_generated")]},
        folded=models.GeneratedField(
            expression=Lower("a"),
            output_field=models.TextField(),
            db_persist=True,
        ),
    )


def _proxy(build: Callable[[], _Shape], depth: int = 1) -> _Shape:
    """A proxy (of a proxy, at ``depth`` 2) of the model ``build`` answers, on its tables.

    Django keeps ``Meta.constraints`` / ``unique_together`` only on the declaring class, so a
    proxy's own metadata is empty.
    """
    model_class, tables = build()
    for level in range(depth):
        namespace = {
            "__module__": __name__,
            "Meta": type("Meta", (), {"app_label": "products", "proxy": True}),
        }
        model_class = type(f"PairProxy{level}", (model_class,), namespace)
    return _Shape(model_class, tables)


_UNIQUE_PAIR = {"constraints": [models.UniqueConstraint(fields=["a", "b"], name="live_pair")]}
_INHERITED_PAIR = {
    "constraints": [models.UniqueConstraint(fields=["a", "b"], name="live_%(class)s_pair")],
}
_TOGETHER = {"unique_together": [("a", "b")]}
#: ``(a, b)`` among rows whose ``b`` is not empty and ``c`` is not ``draft``.
_CONDITIONAL_PAIR = {
    "constraints": [
        models.UniqueConstraint(
            fields=["a", "b"],
            condition=models.Q(b__gt="") & ~models.Q(c="draft"),
            name="live_conditional",
            violation_error_code="duplicate_live",
        ),
    ],
}
_EXPRESSION_PAIR = {"constraints": [models.UniqueConstraint(Lower("a"), "b", name="live_folded")]}
_A_IS_NOT_B = {
    "constraints": [
        models.CheckConstraint(
            condition=~models.Q(a=models.F("b")),
            name="live_a_is_not_b",
            violation_error_code="a_is_b",
        ),
    ],
}


def _violated(name: str, *codes: str) -> dict[str, object]:
    """The error of a constraint named ``name`` declaring no message of its own."""
    message = str(models.BaseConstraint.default_violation_error_message) % {"name": name}
    return _error("__all__", message, *codes)


_ROW_TAKEN = _error("__all__", "Pair row with this A and B already exists.", "unique_together")
_PARENT_TAKEN = _error(
    "__all__",
    "Pair parent with this A and B already exists.",
    "unique_together",
)
_CONDITIONAL_TAKEN = _violated("live_conditional", "duplicate_live")


@pytest.mark.parametrize(
    ("build", "sent", "error"),
    [
        pytest.param(partial(_pair_row, _UNIQUE_PAIR), "x", _ROW_TAKEN, id="concrete"),
        pytest.param(
            partial(_proxy, partial(_pair_row, _UNIQUE_PAIR)),
            "x",
            _ROW_TAKEN,
            id="proxy",
        ),
        pytest.param(
            partial(_proxy, partial(_pair_row, _UNIQUE_PAIR), depth=2),
            "x",
            _ROW_TAKEN,
            id="proxy-of-proxy",
        ),
        pytest.param(partial(_pair_row, _TOGETHER), "x", _ROW_TAKEN, id="unique-together"),
        pytest.param(
            partial(_proxy, partial(_pair_row, _TOGETHER)),
            "x",
            _ROW_TAKEN,
            id="unique-together-proxy",
        ),
        pytest.param(
            partial(_proxy, partial(_abstract_pair, _INHERITED_PAIR)),
            "x",
            _ROW_TAKEN,
            id="abstract-base-proxy",
        ),
        pytest.param(
            partial(_child_of_pair, _UNIQUE_PAIR),
            "x",
            _PARENT_TAKEN,
            id="multi-table-parent-constraint",
        ),
        pytest.param(
            partial(_child_of_pair, _TOGETHER),
            "x",
            _PARENT_TAKEN,
            id="multi-table-parent-unique-together",
        ),
        pytest.param(
            partial(_proxy, partial(_child_of_pair, _UNIQUE_PAIR)),
            "x",
            _PARENT_TAKEN,
            id="multi-table-child-proxy",
        ),
        pytest.param(
            partial(_pair_row, _CONDITIONAL_PAIR),
            "x",
            _CONDITIONAL_TAKEN,
            id="conditional",
        ),
        pytest.param(
            partial(_proxy, partial(_pair_row, _CONDITIONAL_PAIR)),
            "x",
            _CONDITIONAL_TAKEN,
            id="conditional-proxy",
        ),
        pytest.param(
            partial(_pair_row, _EXPRESSION_PAIR),
            "X",
            _violated("live_folded"),
            id="expression",
        ),
        pytest.param(
            partial(_proxy, partial(_pair_row, _EXPRESSION_PAIR)),
            "X",
            _violated("live_folded"),
            id="expression-proxy",
        ),
        pytest.param(
            _generated_member,
            "X",
            _error(
                "__all__",
                "Pair row with this Folded and B already exists.",
                "unique_together",
            ),
            id="generated-member",
        ),
        pytest.param(
            _root_per_a,
            "x",
            _violated("live_root_per_a"),
            id="condition-by-relation-and-pk",
        ),
        pytest.param(
            partial(_proxy, partial(_pair_row, {}, a=models.TextField(unique=True))),
            "x",
            _error("a", "Pair row with this A already exists.", "unique"),
            id="single-field-unique-proxy",
        ),
    ],
)
def test_partial_update_validates_every_unique_check_django_runs_for_the_row(
    build: Callable[[], _Shape],
    sent: str,
    error: dict[str, object],
) -> None:
    """A partial update colliding on a unique check through an unprovided column is refused.

    Each row collides with its sibling through the provided ``a`` and the unprovided
    ``b`` (and, for the conditional constraint, the unprovided ``c`` its condition reads;
    for the generated member, the ``folded`` column computed from ``a``). The unprovided
    co-members stay validated whether the check is declared on the model, on a proxy's
    concrete model, on an abstract base, or on a multi-table parent, and whether it names
    its columns in ``fields``, in its ``condition``, in an expression or through a
    generated column, so Django's own uniqueness error answers before the save.
    """
    model_class, tables = build()
    with model_tables(*tables):
        _ = model_class._base_manager.create(a="x", b="1", c="live")
        row = model_class._base_manager.create(a="y", b="1", c="live")
        assert _update(row, _ABC, {"a": sent}) == _refused(error)
        assert stored_rows(model_class, *_ABC) == [("x", "1", "live"), ("y", "1", "live")]


_CHECKED_SHAPES = [
    pytest.param(partial(_pair_row, _A_IS_NOT_B), id="concrete"),
    pytest.param(partial(_proxy, partial(_pair_row, _A_IS_NOT_B)), id="proxy"),
    pytest.param(partial(_child_of_pair, _A_IS_NOT_B), id="multi-table-parent"),
]


@pytest.mark.parametrize("build", _CHECKED_SHAPES)
def test_partial_update_violating_a_check_constraint_through_an_unprovided_column_is_refused(
    build: Callable[[], _Shape],
) -> None:
    """A provided ``a`` equal to the stored, unprovided ``b`` fails ``a != b`` before the save.

    The unprovided ``b`` the check reads stays validated, whether the ``CheckConstraint``
    is declared on the model, on a proxy's concrete model or on a multi-table parent, so
    Django's own violation answers instead of the database's ``constraint`` envelope.
    """
    model_class, tables = build()
    with model_tables(*tables):
        row = model_class._base_manager.create(a="y", b="1")
        payload = _update(row, _ABC, {"a": "1"})
        assert payload == _refused(_violated("live_a_is_not_b", "a_is_b"))
        assert stored_rows(model_class, "a", "b") == [("y", "1")]


@pytest.mark.parametrize("build", _CHECKED_SHAPES)
def test_partial_update_satisfying_a_check_constraint_through_an_unprovided_column_saves(
    build: Callable[[], _Shape],
) -> None:
    """A provided ``a`` that differs from the stored, unprovided ``b`` passes the check and saves."""
    model_class, tables = build()
    with model_tables(*tables):
        row = model_class._base_manager.create(a="y", b="1")
        assert _update(row, _ABC, {"a": "z"}) == _written(a="z", b="1", c="")
        assert stored_rows(model_class, "a", "b") == [("z", "1")]


def _legacy_status_row() -> type[models.Model]:
    """``n`` may be negative only while ``status``, a column with choices, is ``draft``."""
    condition = models.Q(n__gte=0) | models.Q(status="draft")
    check = models.CheckConstraint(condition=condition, name="live_status_n")
    return _model(
        "StatusRow",
        models.Model,
        {"constraints": [check]},
        n=models.IntegerField(default=0),
        status=models.TextField(
            choices=[("draft", "Draft"), ("live", "Live")],
            default="draft",
        ),
    )


def test_update_over_a_stored_column_outside_its_choices_never_field_validates_it() -> None:
    """A stored ``status`` outside today's choices, left out of the input, is not validated.

    ``n`` joins the ``CheckConstraint`` over ``n`` and ``status``, so ``status`` stays in the
    check, which the stored ``legacy`` satisfies, and never answers ``invalid_choice``.
    """
    model_class = _legacy_status_row()
    with model_tables(model_class):
        row = model_class._base_manager.create(n=1, status="legacy")
        assert _update(row, ("n", "status"), {"n": 5}, ("n",)) == _written(n=5)
        assert stored_rows(model_class, "n", "status") == [(5, "legacy")]


def test_update_checks_a_constraint_against_a_stored_column_outside_its_choices() -> None:
    """The check reads the stored ``legacy`` status and refuses a negative ``n``."""
    model_class = _legacy_status_row()
    with model_tables(model_class):
        row = model_class._base_manager.create(n=1, status="legacy")
        payload = _update(row, ("n", "status"), {"n": -1}, ("n",))
        assert payload == _refused(_violated("live_status_n"))
        assert stored_rows(model_class, "n", "status") == [(1, "legacy")]


_DAY = datetime.date(2026, 1, 1)


def _dated_row() -> type[models.Model]:
    """``slug`` is unique per ``pub`` date (``unique_for_date``)."""
    return _model(
        "DatedRow",
        slug=models.TextField(unique_for_date="pub"),
        pub=models.DateField(),
    )


@pytest.mark.parametrize(
    ("stored", "data"),
    [
        pytest.param([("s", _DAY), ("t", _DAY)], {"slug": "s"}, id="provided-field"),
        pytest.param(
            [("s", _DAY), ("s", datetime.date(2026, 1, 2))],
            {"pub": "2026-01-01"},
            id="provided-date",
        ),
    ],
)
def test_partial_update_validates_unique_for_date_through_an_unprovided_member(
    stored: list[tuple[str, datetime.date]],
    data: dict[str, object],
) -> None:
    """``unique_for_date`` runs when only one of the field and its date field is provided.

    Django's ``_get_unique_checks`` skips the date check when either is excluded, so the
    unprovided one stays in: its duplicate is Django's ``unique_for_date`` error.
    """
    model_class = _dated_row()
    with model_tables(model_class):
        rows = [model_class._base_manager.create(slug=slug, pub=pub) for slug, pub in stored]
        payload = _update(rows[1], ("slug", "pub"), data)
        assert payload == _refused(
            _error("slug", "Slug must be unique for Pub date.", "unique_for_date"),
        )
        assert stored_rows(model_class, "slug", "pub") == stored


def test_a_field_failing_validation_is_left_out_of_its_uniqueness_checks() -> None:
    """A provided ``slug`` that fails ``clean_fields`` answers that error alone.

    ``Model.full_clean`` leaves a field that failed validation out of ``validate_unique``
    and ``validate_constraints``, so the blank ``slug`` is not also reported as a
    ``unique_for_date`` duplicate of the stored blank slug on the same date.
    """
    model_class = _dated_row()
    with model_tables(model_class):
        _ = model_class._base_manager.create(slug="", pub=_DAY)
        row = model_class._base_manager.create(slug="t", pub=_DAY)
        payload = _update(row, ("slug", "pub"), {"slug": ""})
        assert payload == _refused(_error("slug", "This field cannot be blank.", "blank"))
        assert stored_rows(model_class, "slug", "pub") == [("", _DAY), ("t", _DAY)]


# ---------------------------------------------------------------------------
# A date the column cannot store, and a year the date check bounds
# ---------------------------------------------------------------------------


def _stamped_row(clean: Callable[[models.Model], None]) -> type[models.Model]:
    """A unique ``day`` and an unprovided ``noted``, both dates ``clean`` may rewrite."""
    return _model(
        "RestampedRow",
        label=models.TextField(),
        day=models.DateField(null=True, blank=True, unique=True),
        noted=models.DateField(null=True, blank=True),
        clean=clean,
    )


def _day_to_midnight_utc(row: models.Model) -> None:
    """A model ``clean()`` replacing ``day`` with the aware midnight UTC of its date.

    Django stores it as its date in the default time zone.
    """
    day = require_instance(read_attr(row, "day"), datetime.date)
    midnight = datetime.datetime.combine(day, datetime.time.min)
    vars(row)["day"] = midnight.replace(tzinfo=datetime.timezone.utc)


def _refuse_the_day_it_rewrote(row: models.Model) -> None:
    """A model ``clean()`` rewriting ``day`` and refusing it itself."""
    _day_to_midnight_utc(row)
    raise ValidationError({"day": ValidationError("Refused by clean().", code="refused")})


def _set_noted_in_year_one(row: models.Model) -> None:
    """A model ``clean()`` setting ``noted``, a column the input does not provide."""
    vars(row)["noted"] = datetime.datetime(1, 1, 1, 0, 30, tzinfo=datetime.timezone.utc)


@pytest.mark.parametrize(
    ("clean", "error"),
    [
        pytest.param(
            _day_to_midnight_utc,
            _error("day", "Enter a value the database can represent.", "invalid"),
            id="year-one-instant",
        ),
        pytest.param(
            _refuse_the_day_it_rewrote,
            _error("day", "Refused by clean().", "refused"),
            id="refused-by-clean",
        ),
    ],
)
@override_settings(TIME_ZONE="America/New_York")
def test_model_clean_datetime_the_unique_date_column_cannot_store_is_the_field_error(
    clean: Callable[[models.Model], None],
    error: dict[str, object],
) -> None:
    """A model ``clean()``'s aware datetime whose date leaves years 1..9999 is refused.

    ``clean()`` runs after the decode held the date sent to the storability rule, and
    leaves ``day`` the aware midnight UTC of ``0001-01-01``, whose date under
    ``America/New_York`` falls in year 0: Django's own conversion of it would raise
    ``OverflowError`` binding the unique column's uniqueness query, then the save. The model
    flavor holds each provided column the instance then carries to the same rule before
    that query. A column ``clean()`` already refused keeps its own error alone.
    """
    model_class = _stamped_row(clean)
    with model_tables(model_class):
        payload = _create(model_class, ("label", "day"), {"label": "x", "day": "0001-01-01"})
        assert payload == _refused(error)
        assert stored_rows(model_class, "label") == []


@override_settings(TIME_ZONE="America/New_York")
def test_model_clean_datetime_the_date_column_stores_is_its_date_in_the_default_zone() -> None:
    """A model ``clean()``'s in-range aware datetime is stored as its default-zone date."""
    model_class = _stamped_row(_day_to_midnight_utc)
    with model_tables(model_class):
        payload = _create(model_class, ("label", "day"), {"label": "x", "day": "2021-06-15"})
        assert payload == _written(label="x", day="2021-06-14")
        assert stored_rows(model_class, "label", "day") == [("x", datetime.date(2021, 6, 14))]


@override_settings(TIME_ZONE="America/New_York")
def test_model_clean_value_on_a_column_the_input_does_not_provide_stays_the_application_s() -> (
    None
):
    """A model ``clean()`` setting a value on a column the input does not provide fails the save.

    ``noted`` is no input field, so ``clean()``'s aware datetime there is the application's
    own value: the storability rule holds only the provided columns, and Django's conversion
    at the save raises the ``OverflowError`` as the request's error, nothing written.
    """
    model_class = _stamped_row(_set_noted_in_year_one)
    with model_tables(model_class):
        payload = _create(model_class, ("label", "day"), {"label": "x"})
        assert payload == _raised("date value out of range")
        assert stored_rows(model_class, "label") == []


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite projects the bound onto UTC")
@override_settings(TIME_ZONE="America/New_York")
def test_date_field_date_check_in_year_9999_west_of_utc_is_written() -> None:
    """A ``DateField``'s date check bounds the year in dates, which no zone moves: stored."""
    model_class = _dated_row()
    with model_tables(model_class):
        payload = _create(model_class, ("slug", "pub"), {"slug": "s", "pub": "9999-12-31"})
        assert payload == _written(slug="s", pub="9999-12-31")
        assert stored_rows(model_class, "slug", "pub") == [("s", datetime.date(9999, 12, 31))]


class _ElsewhereManager(models.Manager[models.Model]):
    """Names another database than the write's: a date check reading it refuses the write."""

    @override
    def get_queryset(self) -> models.QuerySet[models.Model]:
        return super().get_queryset().using("elsewhere")


@pytest.mark.parametrize("flavor", ["model", "form"])
@pytest.mark.parametrize("manager", [models.Manager, _ElsewhereManager])
def test_null_date_beside_its_date_checks_is_written(
    manager: type[models.Manager[models.Model]],
    flavor: str,
) -> None:
    """A null ``pub`` skips both its date checks before either reads the default manager.

    A second undated ``slug`` is no duplicate, and a manager no check may read is never read.
    """
    model_class = _model(
        "UndatedRow",
        slug=models.TextField(unique_for_date="pub"),
        edition=models.TextField(unique_for_year="pub"),
        pub=models.DateTimeField(null=True, blank=True),
        objects=manager(),
    )
    columns = ("slug", "edition", "pub")
    with model_tables(model_class):
        _ = model_class._base_manager.create(slug="s", edition="e", pub=None)
        write = _declare(model_class, "create", columns, flavor)
        payload = write.send({"slug": "s", "edition": "e", "pub": None}, selected=columns)
        assert payload == _written(slug="s", edition="e", pub=None)
        assert stored_rows(model_class, *columns) == [("s", "e", None), ("s", "e", None)]


_LATE = "9999-06-01T00:00:00+00:00"
_UNBOUNDED = "Enter a date whose whole year the current time zone can represent."


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite projects the bound onto UTC")
@pytest.mark.parametrize("flavor", ["model", "form"])
@override_settings(TIME_ZONE="America/New_York")
def test_unbounded_year_after_another_dates_duplicate_reports_both(flavor: str) -> None:
    """``title`` repeats in ``pub``'s year and ``alt``'s year has no bound: both are errors.

    The model flavor answers them in the order of the checks. The form flavor adds the unbounded
    year to the form as the check runs, before Django reports the duplicates it collected.
    """
    model_class = _model(
        "TwiceDatedRow",
        title=models.TextField(unique_for_year="pub"),
        label=models.TextField(unique_for_year="alt"),
        pub=models.DateTimeField(),
        alt=models.DateTimeField(),
    )
    stamp = datetime.datetime(2020, 6, 1, tzinfo=datetime.timezone.utc)
    columns = (
        "title",
        "label",
        "pub",
        "alt",
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="t", label="stored", pub=stamp, alt=stamp)
        write = _declare(model_class, "create", columns, flavor)
        payload = write.send(
            {
                "title": "t",
                "label": "new",
                "pub": "2020-07-01T00:00:00+00:00",
                "alt": _LATE,
            },
            selected=columns,
        )
        errors = [
            _error("title", "Title must be unique for Pub year.", "unique_for_date"),
            _error("alt", _UNBOUNDED, "invalid"),
        ]
        assert payload == _refused(*(errors if flavor == "model" else reversed(errors)))
        assert stored_rows(model_class, "title", "label") == [("t", "stored")]


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite projects the bound onto UTC")
@pytest.mark.parametrize("flavor", ["model", "form"])
@override_settings(TIME_ZONE="America/New_York")
def test_unbounded_year_before_a_date_field_duplicate_reports_both(flavor: str) -> None:
    """The checks after the one with no year bound still run: a ``DateField`` duplicate is found."""
    model_class = _model(
        "StampedDayRow",
        title=models.TextField(unique_for_year="pub"),
        label=models.TextField(unique_for_date="day"),
        pub=models.DateTimeField(),
        day=models.DateField(),
    )
    stamp = datetime.datetime(2020, 6, 1, tzinfo=datetime.timezone.utc)
    columns = (
        "title",
        "label",
        "pub",
        "day",
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="stored", label="l", pub=stamp, day=_DAY)
        write = _declare(model_class, "create", columns, flavor)
        payload = write.send(
            {
                "title": "new",
                "label": "l",
                "pub": _LATE,
                "day": _DAY.isoformat(),
            },
            selected=columns,
        )
        assert payload == _refused(
            _error("pub", _UNBOUNDED, "invalid"),
            _error("label", "Label must be unique for Day date.", "unique_for_date"),
        )
        assert stored_rows(model_class, "title", "label") == [("stored", "l")]


@pytest.mark.parametrize("flavor", ["model", "form"])
def test_checks_after_a_null_dates_report_every_duplicate_of_one_field(flavor: str) -> None:
    """A null ``pub`` ends its own check alone: ``label`` still answers both of ``day``'s."""
    model_class = _model(
        "HalfDatedRow",
        title=models.TextField(unique_for_year="pub"),
        label=models.TextField(unique_for_date="day", unique_for_year="day"),
        pub=models.DateTimeField(null=True, blank=True),
        day=models.DateField(),
    )
    columns = (
        "title",
        "label",
        "pub",
        "day",
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="t", label="l", pub=None, day=_DAY)
        write = _declare(model_class, "create", columns, flavor)
        payload = write.send(
            {
                "title": "t",
                "label": "l",
                "pub": None,
                "day": _DAY.isoformat(),
            },
            selected=columns,
        )
        by_date, by_year = (f"Label must be unique for Day {part}." for part in ("date", "year"))
        both = _error("label", by_date, "unique_for_date", "unique_for_date")
        assert payload == _refused({**both, "messages": [by_date, by_year]})
        assert stored_rows(model_class, "title", "label") == [("t", "l")]


class _NoTenantManager(models.Manager[models.Model]):
    """A tenant manager with no tenant selected: it answers no row."""

    @override
    def get_queryset(self) -> models.QuerySet[models.Model]:
        return super().get_queryset().none()


@pytest.mark.parametrize("flavor", ["model", "form"])
@override_settings(TIME_ZONE="America/New_York")
def test_year_9999_under_a_default_manager_answering_no_row_is_written(flavor: str) -> None:
    """Django compiles no year bound for a ``none()`` queryset, so none is refused: stored."""
    model_class = _model(
        "TenantRow",
        slug=models.TextField(unique_for_year="pub"),
        pub=models.DateTimeField(),
        objects=_NoTenantManager(),
    )
    with model_tables(model_class):
        write = _declare(model_class, "create", ("slug", "pub"), flavor)
        payload = write.send({"slug": "s", "pub": _LATE}, selected=("slug",))
        assert payload == _written(slug="s")
        late = datetime.datetime(9999, 6, 1, tzinfo=datetime.timezone.utc)
        assert stored_rows(model_class, "slug", "pub") == [("s", late)]


def _overflowing_validate_unique(
    row: models.Model,
    exclude: Collection[str] | None = None,
) -> None:
    """A ``validate_unique()`` whose own arithmetic overflows once Django's checks passed."""
    models.Model.validate_unique(row, exclude)
    raise OverflowError("The model's own arithmetic overflowed.")


def test_consumer_validate_unique_overflow_is_not_the_date_checks_error() -> None:
    """An ``OverflowError`` a model's own ``validate_unique`` raises stays the application's.

    The guard answers only a refusal compiling the date check's year lookup, so the
    override's own is the top-level error with nothing written.
    """
    model_class = _model(
        "CheckedStamp",
        slug=models.TextField(unique_for_date="pub"),
        pub=models.DateTimeField(),
        validate_unique=_overflowing_validate_unique,
    )
    with model_tables(model_class):
        payload = _create(
            model_class,
            ("slug", "pub"),
            {"slug": "s", "pub": "2021-01-01T00:00:00+00:00"},
        )
        assert payload == _raised("The model's own arithmetic overflowed.")
        assert stored_rows(model_class, "slug") == []

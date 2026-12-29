"""Mutation input tests for generated Input/PartialInput, FieldError, and the payload wrapper.

Covers the spec-036 generation substrate
(``django_strawberry_framework/mutations/inputs.py``):

- ``editable_input_fields`` selection (pk / auto-timestamp / reverse exclusion,
  M2M inclusion, ``fields`` / ``exclude`` narrowing + unknown-name rejection);
- ``input_field_required`` (the create-required rule);
- ``build_mutation_input`` create vs partial shapes, FK/O2O ``<field>_id`` mapping,
  M2M ``list[<id>]``, Relay-vs-non-Relay id type, and the consumer-override seam;
- generated input-name dedupe + the distinct-shape collision ``ConfigurationError`` via
  ``materialize_mutation_input_class``;
- the ``FileField`` / ``ImageField`` -> ``Upload`` input mapping (required /
  optional shapes, ``| None`` widening, ``Meta.fields`` / ``Meta.exclude``
  narrowing, and a file column riding the merge-override skip like a scalar)
  (spec-037);
- ``FieldError`` / ``build_payload_type`` envelope shape + the ``node`` / ``result``
  slot;
- the ``FieldError`` public export.

System-under-test is the generator itself, run against real fakeshop columns:
products ``Item`` / ``Category``, library ``Book`` (``shelf``, ``genres``, the
``editable=False`` ``archive_genres``), ``Genre`` /
``Branch`` as Relay / plain relation targets, and ``scalars.MediaSpecimen`` for
the file columns. Generated wire shapes live in
``examples/fakeshop/test_query/test_products_api.py``,
``examples/fakeshop/test_query/test_library_api.py``,
``examples/fakeshop/test_query/test_library_inheritance_api.py`` and
``examples/fakeshop/test_query/test_input_shapes_api.py``; this module keeps
class-creation selection, naming collisions, and payload-slot construction a
request cannot observe.

The synthetic models that remain are shapes whose generated input the package
refuses to build (or builds only to prove a collision), so no fakeshop mutation
could expose them: ``CamelCollide`` (``foo_bar`` beside ``fooBar``) pins the
graphql-name arm and the ``category`` FK beside a ``category_id`` M2M pins the
input-attr arm of
``django_strawberry_framework/mutations/inputs.py::build_mutation_input``'s
collision guard, and ``DigitBoundary`` (``field_2`` beside ``field2``) pins the default
converter's ``DjangoSchema`` refusal of a model mutation's input. The ``field_2`` /
``field2`` wire names and narrowed input types under ``auto_camel_case=False``, and a
forward one-to-one to a Relay-Node primary, are published by holder schemas in
``examples/fakeshop/test_query/test_input_shapes_api.py``.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
import sys
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from typing import TYPE_CHECKING, get_origin

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.scalars.models import MediaSpecimen
from django import forms
from django.db import models
from django.db.models import Value
from django.db.models.fields import AutoFieldMixin
from rest_framework import serializers
from strawberry import relay
from strawberry.schema.name_converter import NameConverter
from strawberry.types.base import (
    StrawberryList,
    get_object_definition,
    has_object_definition,
)

import django_strawberry_framework
from django_strawberry_framework import (
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.forms.inputs import (
    FORM,
    build_form_input_class,
    materialize_form_input_class,
)
from django_strawberry_framework.mutations import FieldError as FieldErrorFromPackage
from django_strawberry_framework.mutations import inputs as mutation_inputs
from django_strawberry_framework.mutations.inputs import (
    CREATE,
    EXCLUDED,
    INPUTS_MODULE_PATH,
    PARTIAL,
    annotate_queryset_relation,
    build_mutation_input,
    build_payload_type,
    editable_input_fields,
    input_field_required,
    materialize_mutation_input_class,
    model_column_input_attr,
    model_column_write_annotation,
    model_column_write_kind,
    mutation_input_field_specs,
    mutation_input_shape,
    relation_id_annotation,
    relation_id_scalar,
    relation_input_annotation,
)
from django_strawberry_framework.rest_framework.inputs import (
    build_serializer_input_class,
    materialize_serializer_input_class,
)
from django_strawberry_framework.scalars import Upload
from django_strawberry_framework.types.converters import convert_scalar
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.errors import (
    NON_FIELD_ERROR_KEY,
    FieldError,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
)
from tests._idioms import (
    PingQuery,
    concrete_field,
    field_map,
    inner_type,
    is_optional,
    make_relay_target,
    module_binding,
)
from tests._relation_fixtures import RpCompositeParent, RpGenericTag
from tests.optimizer import _link_models
from tests.optimizer._link_models import LnkBoth, LnkOwnKey

if TYPE_CHECKING:
    from typing import TypeAlias

    from strawberry.schema.config import StrawberryConfig
    from strawberry.types.base import WithStrawberryObjectDefinition

    # The field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them.
    _Int: TypeAlias = models.IntegerField[float | int | str, int]


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _build_input(
    model: type[models.Model],
    *,
    operation_kind: str,
    fields: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    overrides: Collection[str] = (),
) -> type[WithStrawberryObjectDefinition]:
    """Build ``model``'s input through ``build_mutation_input`` over its derived shape."""
    shape = mutation_input_shape(model, operation_kind, fields=fields, exclude=exclude)
    return build_mutation_input(model, shape, overrides=overrides)


_app_label_counter = itertools.count(1)


def _unique_app_label() -> str:
    """Return a unique ``app_label`` per call to avoid Django's re-register warning."""
    return f"test_mutation_inputs__{next(_app_label_counter)}"


def _default_of(field: dataclasses.Field[object]) -> object:
    """The dataclass default the input's generated constructor fills an omitted field with.

    ``StrawberryField`` subclasses the bare ``dataclasses.Field``, so reading ``default`` off it
    directly inherits the unsolved type parameter; read as a ``Field[object]`` it is a value.
    """
    return field.default


# ---------------------------------------------------------------------------
# Module-path constant
# ---------------------------------------------------------------------------


def test_non_field_error_key_is_django_all_sentinel() -> None:
    """The non-field error key is pinned to Django's ``"__all__"`` sentinel."""
    assert NON_FIELD_ERROR_KEY == "__all__"


def _narrow(model: type[models.Model], key: str, names: Iterable[str]) -> None:
    """Walk ``model``'s editable inputs narrowed by ``names`` under ``Meta.<key>``."""
    if key == "fields":
        _ = editable_input_fields(model, fields=names, operation_kind=PARTIAL)
    else:
        _ = editable_input_fields(model, exclude=names, operation_kind=PARTIAL)


# ---------------------------------------------------------------------------
# editable_input_fields - selection
# ---------------------------------------------------------------------------


def test_editable_fields_exclude_pk_auto_timestamps_and_reverse_relations() -> None:
    """pk, ``auto_now`` / ``auto_now_add`` (``editable=False``), and reverse FKs are dropped."""
    names = [f.name for f in editable_input_fields(product_models.Item, operation_kind=PARTIAL)]
    # Kept: editable columns + the forward FK.
    assert names == [
        "name",
        "description",
        "category",
        "attachment",
        "is_private",
    ]
    # Dropped explicitly.
    assert "id" not in names  # auto pk (editable=True but primary_key)
    assert "created_date" not in names  # auto_now_add / editable=False
    assert "updated_date" not in names  # auto_now / editable=False
    assert "entries" not in names  # reverse FK


@pytest.mark.parametrize("operation_kind", [CREATE, PARTIAL])
@pytest.mark.parametrize("model", [LnkBoth, LnkOwnKey])
def test_editable_fields_leave_out_every_parent_link(
    model: type[models.Model],
    operation_kind: str,
) -> None:
    """A parent link is no input, whether or not it is the child's own key.

    ``LnkBoth`` links its second parent through ``lnkright_ptr`` beside its key, and
    ``LnkOwnKey`` its one parent beside a key of its own.
    """
    names = [f.name for f in editable_input_fields(model, operation_kind=operation_kind)]
    assert names == ["name"]


def test_editable_fields_narrow_by_fields() -> None:
    """``fields`` narrows to the named columns in the given order."""
    names = [
        f.name
        for f in editable_input_fields(
            product_models.Item,
            fields=("name", "category"),
            operation_kind=PARTIAL,
        )
    ]
    assert names == ["name", "category"]


def test_editable_fields_freezes_one_shot_sequences() -> None:
    """One-shot ``fields`` / ``exclude`` iterables survive validation and narrowing."""
    selected = editable_input_fields(
        product_models.Item,
        fields=iter(("name", "category")),
        operation_kind=PARTIAL,
    )
    excluded = editable_input_fields(
        product_models.Item,
        exclude=iter(("description", "is_private")),
        operation_kind=PARTIAL,
    )
    assert [field.name for field in selected] == ["name", "category"]
    assert [field.name for field in excluded] == ["name", "category", "attachment"]


def test_editable_fields_narrow_by_exclude() -> None:
    """``exclude`` drops the named columns, preserving declaration order."""
    names = [
        f.name
        for f in editable_input_fields(
            product_models.Item,
            exclude=("description", "is_private"),
            operation_kind=PARTIAL,
        )
    ]
    assert names == ["name", "category", "attachment"]


def test_editable_fields_rejects_fields_and_exclude_together() -> None:
    """Declaring both ``fields`` and ``exclude`` raises ``ConfigurationError``."""
    with pytest.raises(ConfigurationError, match="both `fields` and `exclude`"):
        editable_input_fields(
            product_models.Item,
            fields=("name",),
            exclude=("description",),
            operation_kind=PARTIAL,
        )


def test_editable_fields_rejects_unknown_fields_name() -> None:
    """An unknown / non-editable name in ``fields`` raises ``ConfigurationError``."""
    with pytest.raises(ConfigurationError, match="unknown field"):
        editable_input_fields(
            product_models.Item,
            fields=("name", "created_date"),
            operation_kind=PARTIAL,
        )


def test_editable_fields_rejects_unknown_exclude_name() -> None:
    """An unknown / non-editable name in ``exclude`` raises ``ConfigurationError``."""
    with pytest.raises(ConfigurationError, match="unknown field"):
        editable_input_fields(product_models.Item, exclude=("nope",), operation_kind=PARTIAL)


def test_editable_fields_reject_naming_a_non_editable_many_to_many() -> None:
    """Naming ``Book.archive_genres`` (``editable=False``) in ``fields`` or ``exclude`` raises.

    Its absence from the generated ``Book`` inputs is live in
    ``examples/fakeshop/test_query/test_library_inheritance_api.py``; a request
    cannot observe the class-creation refusal of a narrowing that names it.
    """
    with pytest.raises(ConfigurationError, match="non-editable or unknown field"):
        editable_input_fields(
            library_models.Book,
            fields=("title", "archive_genres"),
            operation_kind=PARTIAL,
        )

    with pytest.raises(ConfigurationError, match="non-editable or unknown field"):
        editable_input_fields(
            library_models.Book,
            exclude=("archive_genres",),
            operation_kind=PARTIAL,
        )


#: The targeted refusal an update narrowing naming the row's primary key raises.
_ROW_IDENTITY_FIELDS_ERROR = (
    "DjangoMutation for {model} declares `fields` naming {names!r}, which write(s) the row's "
    "primary key. An update input never carries the primary key: the mutation's `id` "
    "argument names the row it writes. Remove it from `fields`."
)


@pytest.mark.parametrize(
    ("model", "key"),
    [(library_models.PatronProfile, "patron"), (library_models.Edition, "isbn_13")],
    ids=["one-to-one-key", "text-key"],
)
def test_editable_fields_carry_a_client_assigned_primary_key_on_create_only(
    model: type[models.Model],
    key: str,
) -> None:
    """A primary key Django never assigns itself is a create input and never an update input.

    ``PatronProfile`` is keyed by its one-to-one ``patron`` and ``Edition`` by its ISBN
    text: a create names its row by that key, while the update input leaves it out (the
    ``id`` argument names the row). On update, ``exclude`` naming the key states what the
    input already does and is accepted; ``fields`` naming it is refused.
    """
    create = [field.name for field in editable_input_fields(model, operation_kind=CREATE)]
    update = [field.name for field in editable_input_fields(model, operation_kind=PARTIAL)]

    assert create == [key, *update]
    assert [
        field.name
        for field in editable_input_fields(model, exclude=(key,), operation_kind=PARTIAL)
    ] == update
    with pytest.raises(
        ConfigurationError,
        match=re.escape(_ROW_IDENTITY_FIELDS_ERROR.format(model=model.__name__, names=[key])),
    ):
        editable_input_fields(model, fields=(key, *update), operation_kind=PARTIAL)


class _CompositeLine(models.Model):
    """An unmanaged owner of a ``CompositePrimaryKey`` over a foreign key and a text column."""

    pk = models.CompositePrimaryKey("category_id", "tag")
    # DO_NOTHING, not CASCADE: this unmanaged model has no table, so a cascade would make
    # every Category delete in the session query a missing table.
    category: models.ForeignKey[product_models.Category, product_models.Category] = (
        models.ForeignKey(product_models.Category, on_delete=models.DO_NOTHING)
    )
    tag: models.TextField[str, str] = models.TextField()
    note: models.TextField[str, str] = models.TextField()

    class Meta:
        managed = False
        app_label = "test_mutation_inputs_composite_line"


@pytest.mark.parametrize(
    ("model", "members", "other"),
    [
        pytest.param(RpCompositeParent, ["tenant_id", "code"], "label", id="scalar-members"),
        pytest.param(_CompositeLine, ["category", "tag"], "note", id="foreign-key-member"),
    ],
)
def test_editable_fields_carry_every_composite_key_member_on_create_only(
    model: type[models.Model],
    members: list[str],
    other: str,
) -> None:
    """Each member column of a ``CompositePrimaryKey`` is a create input and never an update input.

    A member's own ``primary_key`` flag is ``False`` (only the ``CompositePrimaryKey`` field
    carries it), yet a write to one re-keys the located row. The update input leaves every
    member out, naming one in ``fields`` is refused and in ``exclude`` accepted, and the
    create keeps them all: a composite key is client-assigned.
    """
    create = [field.name for field in editable_input_fields(model, operation_kind=CREATE)]
    update = [field.name for field in editable_input_fields(model, operation_kind=PARTIAL)]

    assert create == [*members, other]
    assert update == [other]
    assert [
        field.name
        for field in editable_input_fields(model, exclude=(members[0],), operation_kind=PARTIAL)
    ] == update
    with pytest.raises(
        ConfigurationError,
        match=re.escape(
            _ROW_IDENTITY_FIELDS_ERROR.format(model=model.__name__, names=[members[0]]),
        ),
    ):
        editable_input_fields(model, fields=(members[0], other), operation_kind=PARTIAL)


@pytest.mark.parametrize(
    "model",
    [product_models.Item, library_models.LendingDesk],
    ids=["auto-field", "multi-table-parent-link"],
)
def test_editable_fields_never_carry_a_primary_key_django_assigns(
    model: type[models.Model],
) -> None:
    """An ``AutoField`` key and a multi-table child's parent link are no create input.

    Django assigns both itself (the database sequence; the parent row's key), so the
    create input carries neither, and naming either is the unknown-field error.
    """
    key = model._meta.pk.name
    assert key not in [field.name for field in editable_input_fields(model, operation_kind=CREATE)]
    with pytest.raises(ConfigurationError, match="non-editable or unknown field"):
        editable_input_fields(model, fields=(key,), operation_kind=CREATE)


def test_editable_fields_never_carry_a_consumer_auto_field_key() -> None:
    """A consumer ``AutoFieldMixin`` key outside the ``AutoField`` family is no create input.

    ``AutoFieldMixin.contribute_to_class`` records it as the model's ``_meta.auto_field``,
    the key the save path leaves to the database, though ``isinstance(field,
    models.AutoField)`` is false for it.
    """

    # basedpyright: the stubs' ``AutoFieldMixin`` declares ``db_returning`` and
    # ``contribute_to_class`` against ``Field``'s and has an ``__init__``, the clash
    # django-stubs ignores on ``BigAutoField``; the mixin's ``__init__`` is cooperative, so
    # ``Field.__init__`` runs, and this mixin-over-``IntegerField`` shape is the one under test
    class ConsumerAutoField(  # pyright: ignore[reportIncompatibleMethodOverride, reportIncompatibleVariableOverride, reportUnsafeMultipleInheritance]
        AutoFieldMixin,
        models.IntegerField[int, int],
    ):
        pass

    class ConsumerAutoRow(models.Model):
        id = ConsumerAutoField(primary_key=True)
        name: models.TextField[str, str] = models.TextField()

        class Meta:
            app_label = _unique_app_label()

    names = [field.name for field in editable_input_fields(ConsumerAutoRow, operation_kind=CREATE)]
    assert names == ["name"]


# ---------------------------------------------------------------------------
# input_field_required - the create-required rule
# ---------------------------------------------------------------------------


def test_input_field_required_rule() -> None:
    """Required only with no usable default: no ``default`` / ``blank`` / ``null``."""
    by_name = {
        f.name: f for f in editable_input_fields(product_models.Item, operation_kind=PARTIAL)
    }
    assert input_field_required(by_name["name"]) is True  # TextField, no default
    assert input_field_required(by_name["description"]) is False  # blank=True, default=""
    assert input_field_required(by_name["is_private"]) is False  # default=False


@pytest.mark.parametrize("name", ["key", "stamp"], ids=["primary-key", "column"])
def test_a_db_default_column_is_an_optional_create_input(name: str) -> None:
    """A column with a ``db_default`` is optional on create: the database fills an omitted one.

    That holds for a client-assigned primary key carrying one (a create may name its row
    or leave the key to the database) and for an ordinary column; ``name``, with no
    default of either kind, stays required.
    """

    class DbDefaultRow(models.Model):
        key: models.IntegerField[float | int | str, int] = models.IntegerField(
            primary_key=True,
            db_default=Value(7),
        )
        stamp: models.IntegerField[float | int | str, int] = models.IntegerField(
            db_default=Value(0),
        )
        name: models.TextField[str, str] = models.TextField()

        class Meta:
            app_label = _unique_app_label()

    by_name = {
        field.name: field for field in editable_input_fields(DbDefaultRow, operation_kind=CREATE)
    }

    assert input_field_required(by_name[name]) is False
    assert input_field_required(by_name["name"]) is True


# ---------------------------------------------------------------------------
# build_mutation_input - create / partial shapes
# ---------------------------------------------------------------------------


def test_create_input_required_and_optional_shapes() -> None:
    """ItemInput: name + categoryId required; description / isPrivate optional + UNSET.

    The FK ``category_id`` is required (no usable default) and carries no ``name=``,
    so the schema's converter names it (``categoryId`` by default); its id TYPE
    (GlobalID vs raw pk) is pinned by the dedicated Relay-vs-non-Relay tests, which
    control the related primary's Relay shape without depending on finalization
    injecting ``relay.Node`` into the products types' ``__bases__``.
    """
    cls = _build_input(product_models.Item, operation_kind=CREATE)
    fields = field_map(cls)

    assert not is_optional(fields["name"])
    assert inner_type(fields["name"]) is str

    assert not is_optional(fields["category_id"])
    assert fields["category_id"].graphql_name is None
    assert NameConverter().from_field(fields["category_id"]) == "categoryId"

    assert is_optional(fields["description"])
    assert inner_type(fields["description"]) is str
    assert _default_of(fields["description"]) is UNSET

    assert is_optional(fields["is_private"])
    assert inner_type(fields["is_private"]) is bool
    assert _default_of(fields["is_private"]) is UNSET
    assert NameConverter().from_field(fields["is_private"]) == "isPrivate"

    # The auto pk / timestamps never reach the input.
    assert "id" not in fields
    assert "created_date" not in fields
    assert "updated_date" not in fields


@pytest.mark.parametrize(
    "name",
    [
        "name",
        "description",
        "category_id",
        "is_private",
    ],
    ids=[
        "name",
        "description",
        "relation",
        "privacy",
    ],
)
def test_partial_input_all_fields_optional_and_unset(name: str) -> None:
    """ItemPartialInput: every field optional + UNSET-defaulted, incl. name / categoryId."""
    cls = _build_input(product_models.Item, operation_kind=PARTIAL)
    fields = field_map(cls)
    assert is_optional(fields[name]), name
    assert _default_of(fields[name]) is UNSET, name


def test_create_input_name_is_canonical_model_input() -> None:
    """The full editable shape takes the stable ``<Model>Input`` name."""
    cls = _build_input(product_models.Item, operation_kind=CREATE)
    assert cls.__name__ == "ItemInput"


def test_partial_input_name_is_canonical_model_partial_input() -> None:
    """The full editable shape takes the stable ``<Model>PartialInput`` name."""
    cls = _build_input(product_models.Item, operation_kind=PARTIAL)
    assert cls.__name__ == "ItemPartialInput"


# ---------------------------------------------------------------------------
# relation_id_scalar / relation_id_annotation (write-flavor id-type owner)
# ---------------------------------------------------------------------------


def test_relation_id_scalar_without_a_primary_is_the_raw_pk_scalar() -> None:
    """A related model with no registered primary type takes its raw pk scalar.

    The Relay and plain-primary arms are live in
    ``examples/fakeshop/test_query/test_input_shapes_api.py``; every shipped
    relation target has a primary, so the ``None`` arm has no wire shape.
    """
    assert relation_id_scalar(library_models.Branch, None) is int


@pytest.mark.parametrize(
    "model",
    [library_models.PatronProfile, library_models.LendingDesk, library_models.SelfServeDesk],
)
def test_relation_id_scalar_types_a_relation_valued_pk_from_the_column_storing_it(
    model: type[models.Model],
) -> None:
    """A one-to-one pk or a parent-link chain types the id from ``Patron.id`` / ``Venue.id``."""
    assert relation_id_scalar(model, None) is int


def test_relation_id_annotation_wraps_multi_as_list_of_the_same_scalar() -> None:
    """Cardinality wrap is the only extra axis on top of ``relation_id_scalar``."""
    relay_model, relay_type = make_relay_target()
    assert relation_id_annotation(relay_model, relay_type, many=False) is strawberry.ID
    assert relation_id_annotation(relay_model, relay_type, many=True) == list[strawberry.ID]
    plain_model, _plain_type = _make_non_relay_target()
    assert relation_id_annotation(plain_model, None, many=False) is int
    assert relation_id_annotation(plain_model, None, many=True) == list[int]


class _QuerySet:
    """Minimal queryset stand-in for column-less related-model discovery tests."""

    def __init__(self, model: type | None = None) -> None:
        self.model = model


def test_annotate_queryset_relation_raises_flavor_error_when_untyped() -> None:
    """Missing ``queryset.model`` raises the caller's configuration error, not AttributeError."""
    with pytest.raises(ConfigurationError, match="missing qs"):
        _ = annotate_queryset_relation(
            None,
            many=False,
            python_attr="x",
            primary_of=lambda _model: None,
            missing=lambda: ConfigurationError("missing qs"),
        )


def test_annotate_queryset_relation_packages_id_type_and_related_model() -> None:
    """Column-less wrap returns ``(python_attr, annotation, related_model)`` over the shared id type."""
    relay_model, relay_type = make_relay_target()
    python_attr, annotation, related_model = annotate_queryset_relation(
        _QuerySet(relay_model),
        many=False,
        python_attr="target_id",
        primary_of=lambda _model: relay_type,
        missing=lambda: ConfigurationError("untyped"),
    )
    assert python_attr == "target_id"
    assert annotation is strawberry.ID
    assert related_model is relay_model

    python_attr, annotation, related_model = annotate_queryset_relation(
        _QuerySet(relay_model),
        many=True,
        python_attr="targets",
        primary_of=lambda _model: relay_type,
        missing=lambda: ConfigurationError("untyped"),
    )
    assert python_attr == "targets"
    assert annotation == list[strawberry.ID]
    assert related_model is relay_model


# ---------------------------------------------------------------------------
# model_column_write_annotation - non-relation column typing
# ---------------------------------------------------------------------------


def test_model_column_write_annotation_maps_file_and_scalar_columns() -> None:
    """A non-relation column types as ``Upload`` when it is a file, else ``convert_scalar``."""
    attachment_field = concrete_field(MediaSpecimen, "attachment")
    annotation = model_column_write_annotation(
        attachment_field,
        "MediaSpecimenInput",
        primary_of=lambda _model: None,
    )
    assert model_column_input_attr(attachment_field) == "attachment"
    assert annotation is Upload

    label_field = concrete_field(MediaSpecimen, "label")
    annotation = model_column_write_annotation(
        label_field,
        "MediaSpecimenInput",
        primary_of=lambda _model: None,
    )
    assert model_column_input_attr(label_field) == "label"
    assert annotation == convert_scalar(label_field, "MediaSpecimenInput", force_nullable=False)


def test_model_column_write_kind_classifies_relation_file_and_scalar() -> None:
    """A backing column is relation / file / scalar by the one shared classifier."""
    book = library_models.Book
    assert model_column_write_kind(book._meta.get_field("title")) == SCALAR
    assert model_column_write_kind(MediaSpecimen._meta.get_field("attachment")) == FILE
    assert model_column_write_kind(book._meta.get_field("shelf")) == RELATION_SINGLE
    assert model_column_write_kind(book._meta.get_field("genres")) == RELATION_MULTI


@pytest.mark.parametrize(
    (
        "model",
        "name",
        "rel_type",
        "kind",
    ),
    [
        pytest.param(
            library_models.Branch,
            "shelves",
            "ManyToOneRel",
            RELATION_MULTI,
            id="rev-fk",
        ),
        pytest.param(
            library_models.Branch,
            "tags",
            "GenericRelation",
            RELATION_MULTI,
            id="generic-relation",
        ),
        pytest.param(
            library_models.Patron,
            "card",
            "OneToOneRel",
            RELATION_SINGLE,
            id="rev-o2o",
        ),
    ],
)
def test_model_column_write_kind_follows_relation_collection_shape(
    model: type[models.Model],
    name: str,
    rel_type: str,
    kind: str,
) -> None:
    """A one_to_many relation is collection-valued, so it classifies ``relation_multi``.

    A reverse FK and a ``GenericRelation`` report ``many_to_many=False`` but
    ``one_to_many=True``: their writer assigns a list of rows, so the shared classifier
    answers ``relation_multi`` like a many-to-many. A reverse ``OneToOneRel`` reports
    ``one_to_many=False`` and points at one row, so it stays ``relation_single``.
    """
    field = model._meta.get_field(name)
    assert type(field).__name__ == rel_type
    assert model_column_write_kind(field) == kind


@pytest.mark.parametrize(
    (
        "model",
        "name",
        "kind",
        "attr",
    ),
    [
        pytest.param(library_models.Book, "shelf", RELATION_SINGLE, "shelf_id", id="fwd-fk"),
        pytest.param(library_models.Book, "genres", RELATION_MULTI, "genres", id="fwd-m2m"),
        pytest.param(library_models.Branch, "shelves", RELATION_MULTI, "shelves", id="rev-fk"),
        pytest.param(library_models.Branch, "tags", RELATION_MULTI, "tags", id="generic-relation"),
        pytest.param(library_models.Patron, "card", RELATION_SINGLE, "card_id", id="rev-o2o"),
    ],
)
def test_relation_input_shape_follows_the_write_kind_collection_rule(
    model: type[models.Model],
    name: str,
    kind: str,
    attr: str,
) -> None:
    """The input attr agrees with ``model_column_write_kind`` for every relation shape.

    A collection-valued relation (``relation_multi``) keeps its plain name; a single-valued
    one takes ``<name>_id``. The classifier owns which side is a collection, so the naming
    sibling answers from it for every relation shape, the ``one_to_many`` ones included.
    """
    field = model._meta.get_field(name)
    assert model_column_write_kind(field) == kind
    assert model_column_input_attr(field) == attr


@pytest.mark.parametrize(
    (
        "model",
        "name",
        "attr",
        "is_list",
    ),
    [
        pytest.param(library_models.Book, "shelf", "shelf_id", False, id="fwd-fk"),
        pytest.param(library_models.Book, "genres", "genres", True, id="fwd-m2m"),
        pytest.param(library_models.Branch, "tags", "tags", True, id="generic-relation"),
    ],
)
def test_relation_input_annotation_follows_the_write_kind_collection_rule(
    model: type[models.Model],
    name: str,
    attr: str,
    *,
    is_list: bool,
) -> None:
    """A field-backed relation's input annotation is a ``list[<id>]`` exactly when it is multi.

    ``relation_input_annotation`` takes a ``models.Field``, so it is read for the field-backed
    shapes (the ``GenericRelation`` is the ``one_to_many`` one); a reverse ``*Rel`` is not
    one. Every shape's attr is pinned by its naming sibling,
    ``test_relation_input_shape_follows_the_write_kind_collection_rule``.
    """
    field = model._meta.get_field(name)
    assert isinstance(field, models.Field)
    python_attr, annotation = relation_input_annotation(field, related_primary_type=None)
    assert (python_attr, get_origin(annotation) is list) == (attr, is_list)


def test_model_column_write_annotation_maps_file_and_scalar() -> None:
    """Annotation-only mapping is Upload for a file column, else convert_scalar."""
    attachment = MediaSpecimen._meta.get_field("attachment")
    assert (
        model_column_write_annotation(
            attachment,
            "MediaSpecimenInput",
            primary_of=lambda _model: None,
        )
        is Upload
    )
    label_field = concrete_field(MediaSpecimen, "label")
    assert model_column_write_annotation(
        label_field,
        "MediaSpecimenInput",
        primary_of=lambda _model: None,
    ) == convert_scalar(label_field, "MediaSpecimenInput", force_nullable=False)


# ---------------------------------------------------------------------------
# build_mutation_input - relation id mapping (FK + M2M, Relay vs non-Relay)
#
# The FK / M2M rows, Relay and plain, and the ``Meta.interfaces`` ordering they
# depend on are live in ``examples/fakeshop/test_query/test_input_shapes_api.py``.
# ---------------------------------------------------------------------------


def _make_non_relay_target() -> tuple[type[library_models.Branch], type[DjangoType]]:
    """Register a non-Relay ``DjangoType`` over ``library.Branch`` (raw int pk) and return both."""

    class BranchPlainType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")

    return library_models.Branch, BranchPlainType


# ---------------------------------------------------------------------------
# Consumer-override seam (spec-010 relation-override)
# ---------------------------------------------------------------------------


def test_consumer_override_skips_generated_field() -> None:
    """A python attr in ``overrides`` is skipped so a consumer field is not clobbered."""
    cls = _build_input(
        product_models.Item,
        operation_kind=CREATE,
        overrides=frozenset({"category_id"}),
    )
    fields = field_map(cls)
    assert "category_id" not in fields
    # The non-overridden columns still generate.
    assert "name" in fields


def _input_signature(input_cls: type) -> tuple[str, list[tuple[str, str | None, object]]]:
    """Return a built input class's name and ordered ``(attr, graphql name, type)`` rows."""
    return (
        input_cls.__name__,
        [(f.python_name, f.graphql_name, f.type) for f in field_map(input_cls).values()],
    )


def _one_shot(names: tuple[str, ...]) -> Iterator[str]:
    """Return a one-shot generator over ``names``."""
    yield from names


def _build_item_input(key: str, names: Iterable[str] | None) -> type:
    """Build the Item create input narrowed by ``fields`` or ``exclude``."""
    if key == "fields":
        return _build_input(
            product_models.Item,
            operation_kind=CREATE,
            fields=names,
        )
    return _build_input(
        product_models.Item,
        operation_kind=CREATE,
        exclude=names,
    )


@pytest.mark.parametrize(
    ("key", "names"),
    [("fields", ("name", "category")), ("exclude", ("description", "is_private"))],
)
@pytest.mark.parametrize(
    "wrap",
    [list, _one_shot],
    ids=["list", "generator"],
)
def test_build_input_narrowing_accepts_any_iterable(
    key: str,
    names: tuple[str, ...],
    wrap: Callable[[tuple[str, ...]], Iterable[str]],
) -> None:
    """A list or one-shot generator narrows the input exactly as the equivalent tuple."""
    expected = _input_signature(_build_item_input(key, names))
    assert expected != _input_signature(_build_item_input(key, None))
    assert _input_signature(_build_item_input(key, wrap(names))) == expected


# ---------------------------------------------------------------------------
# build_mutation_input - generated-field collision guard (silent-drop parity)
# ---------------------------------------------------------------------------


def test_fk_id_attr_collision_with_m2m_is_fail_loud() -> None:
    """A forward FK colliding with a forward M2M named ``category_id`` raises ``ConfigurationError``.

    The FK ``category`` remaps to ``category_id``; raising beats silently dropping one input.

    Both generate the input attr ``category_id`` (the FK remaps to ``<field>_id``; the M2M
    keeps its plain field name), so ``build_strawberry_input_class`` would write the second
    over the first in its annotations dict, dropping a writable column. Crucially this is a
    Django-legal, snake-case pair: an M2M has no local column, so Django's own field-name
    clash check (``models.E006``) does NOT fire against the FK's ``category_id`` attname -
    the framework must catch and name the collision itself, mirroring the form / serializer
    generated-input guards (``iter_input_field_collisions``). ``Owner`` stays synthetic: an M2M
    literally named ``category_id`` beside a ``category`` FK is a naming clash no fakeshop model
    carries, and it alone drives the input-attr arm of
    ``django_strawberry_framework/mutations/inputs.py::build_mutation_input``.
    """
    make_relay_target()

    class Owner(models.Model):
        category: models.ForeignKey[library_models.Genre, library_models.Genre] = (
            models.ForeignKey(library_models.Genre, on_delete=models.CASCADE, related_name="+")
        )
        category_id: models.ManyToManyField[library_models.Genre, models.Model] = (
            models.ManyToManyField(library_models.Genre, related_name="+")
        )

        class Meta:
            app_label = _unique_app_label()

    with pytest.raises(ConfigurationError) as exc:
        _build_input(Owner, operation_kind=CREATE)
    message = str(exc.value)
    assert "category_id" in message
    assert "'category'" in message
    assert "collide" in message

    # One consumer attr cannot disambiguate two model fields. The collision must
    # survive the override skip instead of treating both columns as customized.
    with pytest.raises(ConfigurationError, match="same attribute 'category_id'"):
        _build_input(
            Owner,
            operation_kind=CREATE,
            overrides=frozenset({"category_id"}),
        )


def test_no_false_positive_collision_on_ordinary_model() -> None:
    """The collision guard does not false-positive on a normal model (products ``Item``).

    ``Item`` (name / description / category FK / attachment / is_private) has no colliding
    generated attrs or GraphQL names, so the full editable create input still builds.
    """
    cls = _build_input(product_models.Item, operation_kind=CREATE)
    assert set(field_map(cls)) == {
        "name",
        "description",
        "category_id",
        "attachment",
        "is_private",
    }


def _empty_input_message(kind: str, model_name: str) -> str:
    """Return the model flavor's empty-selection ``ConfigurationError`` text."""
    return (
        f"DjangoMutation {kind} input for {model_name} has no fields; Meta.fields / "
        "Meta.exclude narrowed the editable column set to empty (or the model declares no "
        "editable columns). A mutation input must define at least one field."
    )


def test_build_empty_field_set_raises_configuration_error() -> None:
    """An empty effective field set fails loud as ``ConfigurationError``.

    ``Meta.fields = ()`` (or an ``exclude`` covering every editable column) would
    build an empty ``@strawberry.input``, which Strawberry rejects only at
    ``Schema(...)`` build with a raw ``ValueError: Input Object type ... must define
    one or more fields.`` The generator's selection (``editable_input_fields``)
    rejects it at the framework boundary first, naming the model.
    """
    with pytest.raises(ConfigurationError) as exc:
        _build_input(
            product_models.Category,
            operation_kind=CREATE,
            fields=(),
        )
    assert str(exc.value) == (
        "DjangoMutation create input for Category has no fields; Meta.fields / Meta.exclude "
        "narrowed the editable column set to empty (or the model declares no editable "
        "columns). A mutation input must define at least one field."
    )


@pytest.mark.parametrize(
    ("operation_kind", "kind"),
    [(CREATE, "create"), (PARTIAL, "update")],
    ids=["create", "update"],
)
@pytest.mark.parametrize("narrowing", ["fields", "exclude"])
def test_editable_fields_refuse_an_empty_selection(
    operation_kind: str,
    kind: str,
    narrowing: str,
) -> None:
    """An empty selection raises the flavor's "has no fields" error at the selection.

    ``fields=()`` and an ``exclude`` naming every editable column both leave nothing
    to generate; the error names the input's kind (an update reads "update input")
    and the model.
    """
    model = product_models.Category
    every = tuple(
        field.name for field in editable_input_fields(model, operation_kind=operation_kind)
    )
    narrowed: dict[str, tuple[str, ...]] = {narrowing: () if narrowing == "fields" else every}
    with pytest.raises(ConfigurationError) as exc:
        editable_input_fields(model, operation_kind=operation_kind, **narrowed)
    assert str(exc.value) == _empty_input_message(kind, "Category")


def test_build_empty_selection_raises_whatever_the_overrides() -> None:
    """``overrides`` cannot fill an empty selection: the selection refuses it first.

    A consumer ``input_class`` may name only members of the selection, so a
    non-empty ``overrides`` beside ``fields=()`` names columns the input never
    carries.
    """
    with pytest.raises(ConfigurationError) as exc:
        _build_input(
            product_models.Category,
            operation_kind=CREATE,
            fields=(),
            overrides=("name",),
        )
    assert str(exc.value) == _empty_input_message("create", "Category")


# ---------------------------------------------------------------------------
# materialize_mutation_input_class - dedupe + collision raise
# ---------------------------------------------------------------------------


def test_identical_shape_dedupes_via_ledger() -> None:
    """Materializing the same class twice under one name is a no-op (identical shapes dedupe)."""
    cls = _build_input(product_models.Item, operation_kind=CREATE)
    materialize_mutation_input_class("ItemInput", cls)
    # Idempotent re-materialize of the SAME (name, cls) pair: no raise.
    materialize_mutation_input_class("ItemInput", cls)

    assert module_binding(sys.modules[INPUTS_MODULE_PATH], "ItemInput") is cls


def test_distinct_shapes_colliding_on_one_name_raise_configuration_error() -> None:
    """Two DISTINCT classes under one name raise ``ConfigurationError``."""
    cls_a = _build_input(product_models.Item, operation_kind=CREATE)
    cls_b = _build_input(
        product_models.Category,
        operation_kind=CREATE,
    )
    materialize_mutation_input_class("CollidingInput", cls_a)
    with pytest.raises(ConfigurationError, match="DjangoMutation"):
        materialize_mutation_input_class("CollidingInput", cls_b)


def _schema_taking(
    input_cls: type[WithStrawberryObjectDefinition],
    config: StrawberryConfig | None = None,
) -> DjangoSchema:
    """A ``DjangoSchema`` whose one mutation takes ``input_cls`` as its ``data`` argument."""

    def _accept(data: object) -> int:
        del data
        return 0

    _accept.__annotations__ = {"data": input_cls, "return": int}
    query = strawberry.type(type("Query", (), {"__annotations__": {"ok": int}, "ok": 0}))
    mutation = strawberry.type(
        type("Mutation", (), {"accept": strawberry.mutation(resolver=_accept)}),
    )
    return DjangoSchema(query=query, mutation=mutation, config=config or strawberry_config())


def test_schema_build_rejects_consumer_alias_colliding_with_generated_remainder() -> None:
    """A merged input's consumer alias beside the generated field it names fails the build.

    The refusal names both remedies: the declared field's ``name=``, and the column
    the generated field comes from.
    """

    @strawberry.input
    class ConsumerInput:
        custom: str = strawberry.field(name="name")

    remainder = _build_input(
        product_models.Item,
        operation_kind=CREATE,
    )
    merged = strawberry.input(type("MergedItemInput", (ConsumerInput, remainder), {}))
    materialize_mutation_input_class("MergedItemInput", merged)

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_taking(merged)
    message = str(exc.value)
    assert message.startswith("MergedItemInput: fields ")
    assert "'custom'" in message
    assert "'name'" in message
    assert message.endswith(
        "DjangoMutation create input for Item generates 'name' from 'name', and 'custom' is "
        "declared beside it: give 'custom' a different explicit name=, or drop 'name' via "
        "Meta.fields / Meta.exclude.",
    )


def test_unnamed_consumer_field_collides_only_where_the_schema_names_it_alike() -> None:
    """An unnamed consumer field is named by each schema's converter, and refused only there.

    ``field_2`` declares no ``name=``: the default converter names it ``field2``
    (Strawberry's ``to_camel_case``; the package caser would keep ``field_2``), the
    name the generated ``field2`` already pins, so that schema's build refuses the
    pair; under ``auto_camel_case=False`` it publishes ``field_2`` beside ``field2``.
    """

    class DigitCollide(models.Model):
        field2: _Int = models.IntegerField()

        class Meta:
            app_label = _unique_app_label()

    @strawberry.input
    class ConsumerInput:
        field_2: int

    remainder = _build_input(
        DigitCollide,
        operation_kind=CREATE,
    )
    merged = strawberry.input(type("DigitCollideInput", (ConsumerInput, remainder), {}))
    materialize_mutation_input_class("DigitCollideInput", merged)

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_taking(merged)
    assert str(exc.value).startswith(
        "DigitCollideInput: fields 'field_2' and 'field2' both publish the GraphQL field "
        "name 'field2'",
    )
    assert str(exc.value).endswith(
        "DjangoMutation create input for DigitCollide generates 'field2' from 'field2', and "
        "'field_2' is declared beside it: give 'field_2' a different explicit name=, or drop "
        "'field2' via Meta.fields / Meta.exclude.",
    )
    sdl = str(_schema_taking(merged, strawberry_config(auto_camel_case=False)))
    assert "field_2: Int!" in sdl
    assert "field2: Int!" in sdl


def _camel_collide_write_input(flavor: str) -> type[WithStrawberryObjectDefinition]:
    """A generated write input of ``flavor`` over two fields, ``foo_bar`` and ``fooBar``."""
    if flavor == "model":

        class CamelCollide(models.Model):
            foo_bar: _Int = models.IntegerField()
            fooBar: _Int = models.IntegerField()  # noqa: N815 - intentional collision fixture

            class Meta:
                app_label = _unique_app_label()

        input_cls = _build_input(
            CamelCollide,
            operation_kind=CREATE,
        )
        materialize_mutation_input_class(input_cls.__strawberry_definition__.name, input_cls)
        return input_cls
    if flavor == "form":

        class CamelCollideForm(forms.Form):
            foo_bar = forms.IntegerField()
            fooBar = forms.IntegerField()  # noqa: N815 - intentional collision fixture

        form_cls, _specs = build_form_input_class(CamelCollideForm, operation_kind=FORM)
        materialize_form_input_class(form_cls.__name__, form_cls)
        assert has_object_definition(form_cls)
        return form_cls
    assert flavor == "serializer"

    class CamelCollideSer(serializers.Serializer[object]):
        foo_bar = serializers.IntegerField()
        fooBar = serializers.IntegerField()  # noqa: N815 - intentional collision fixture

    serializer_cls, _shape = build_serializer_input_class(CamelCollideSer, operation_kind=CREATE)
    materialize_serializer_input_class(serializer_cls.__name__, serializer_cls)
    assert has_object_definition(serializer_cls)
    return serializer_cls


@pytest.mark.parametrize("flavor", ["model", "form", "serializer"])
def test_generated_write_input_pair_is_refused_only_where_the_schema_names_it_alike(
    flavor: str,
) -> None:
    """Every write flavor's generated ``foo_bar`` / ``fooBar`` pair is the schema's to refuse.

    No generated field carries ``name=``: the pair builds, the default converter
    names both ``fooBar`` so that schema's build refuses it naming the generated
    input type and, for the remedy, the declaration and the two fields it is
    generated from; ``auto_camel_case=False`` publishes both fields.
    """
    input_cls = _camel_collide_write_input(flavor)
    type_name = input_cls.__strawberry_definition__.name
    remedy = {
        "model": (
            "DjangoMutation create input for CamelCollide generates them from model fields "
            "'foo_bar' and 'fooBar'. Declare one on Meta.input_class with a different explicit "
            "name=,"
        ),
        "form": (
            "Form 'CamelCollideForm' generates them from form fields 'foo_bar' and 'fooBar'. "
            "Rename one of the form fields,"
        ),
        "serializer": (
            "SerializerMutation for 'CamelCollideSer' generates them from serializer fields "
            "'foo_bar' and 'fooBar'. Rename one,"
        ),
    }[flavor]

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_taking(input_cls)
    assert str(exc.value).startswith(
        f"{type_name}: fields 'foo_bar' and 'fooBar' both publish the GraphQL field name 'fooBar'",
    )
    assert str(exc.value).endswith(f"{remedy} or drop one via Meta.fields / Meta.exclude.")
    sdl = str(_schema_taking(input_cls, strawberry_config(auto_camel_case=False)))
    assert "foo_bar: Int!" in sdl
    assert "fooBar: Int!" in sdl


def test_digit_boundary_columns_the_default_converter_names_alike_refuse_the_schema() -> None:
    """``field_2`` and ``field2`` both publish ``field2`` by default, so the build refuses them.

    Generated input fields carry no ``name=``; the schema's ``NameConverter`` names
    each, and Strawberry would keep one of two fields it names alike and drop the
    other, so ``django_strawberry_framework/schema.py::_refuse_field_name_collisions``
    names the type, both fields and the columns to rename or narrow out. The refusal
    is raised by ``DjangoSchema(...)``, before any view can serve a request, so no
    request expresses it; the same columns published and written under
    ``auto_camel_case=False`` are
    ``examples/fakeshop/test_query/test_input_shapes_api.py::test_digit_boundary_columns_publish_and_write_both_without_auto_camel_case_over_http``.
    """

    class DigitBoundary(models.Model):
        field_2: _Int = models.IntegerField()
        field2: _Int = models.IntegerField()

        class Meta:
            app_label = _unique_app_label()

    class DigitBoundaryNode(DjangoType):
        class Meta:
            model = DigitBoundary
            fields = ("id",)
            interfaces = (relay.Node,)

    class CreateDigitBoundary(DjangoMutation):
        class Meta:
            model = DigitBoundary
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_digit_boundary = DjangoMutationField(CreateDigitBoundary)

    del DigitBoundaryNode
    finalize_django_types()

    with pytest.raises(ConfigurationError) as exc:
        _ = DjangoSchema(query=PingQuery, mutation=Mutation, config=strawberry_config())

    assert str(exc.value).startswith(
        "DigitBoundaryInput: fields 'field_2' and 'field2' both publish the GraphQL field "
        "name 'field2'",
    )
    assert str(exc.value).endswith(
        "DjangoMutation create input for DigitBoundary generates them from model fields "
        "'field_2' and 'field2'. Declare one on Meta.input_class with a different explicit "
        "name=, or drop one via Meta.fields / Meta.exclude.",
    )


def test_a_python_keyword_column_is_refused_naming_the_column() -> None:
    """A column named ``from`` cannot be a generated input attribute, so the build refuses it.

    The input dataclass takes each attr as an ``__init__`` parameter, which a Python
    keyword cannot be; the refusal names the column and the lever that leaves it out.
    """
    keyword_model = type(
        "KeywordColumn",
        (models.Model,),
        {
            "from": models.IntegerField(),
            "Meta": type("Meta", (), {"app_label": _unique_app_label()}),
            "__module__": __name__,
        },
    )

    with pytest.raises(ConfigurationError) as exc:
        _ = _build_input(
            keyword_model,
            operation_kind=CREATE,
        )
    assert str(exc.value) == (
        "Generated input 'KeywordColumnInput' cannot carry a field for 'from': a Python "
        "keyword is no input attribute. Leave it out of the generated input via Meta.fields / "
        "Meta.exclude."
    )


# ---------------------------------------------------------------------------
# Upload mapping (spec-037) - FileField/ImageField become Upload
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "column",
    ["optional_attachment", "spare_image"],
    ids=["blank", "null"],
)
def test_optional_file_column_defaults_to_unset(column: str) -> None:
    """An optional file column on the create input defaults to ``UNSET``, not ``None``.

    ``optional_attachment`` is optional through ``blank=True`` and
    ``spare_image`` through ``null=True``; that each is a nullable ``Upload``
    is live in ``examples/fakeshop/test_query/test_library_inheritance_api.py``,
    but introspection cannot tell an omitted argument's ``UNSET`` from ``None``.
    """
    cls = _build_input(
        MediaSpecimen,
        operation_kind=CREATE,
    )
    assert _default_of(field_map(cls)[column]) is UNSET


def test_file_field_narrowed_by_meta_fields_and_exclude() -> None:
    """A file column is included / excluded by model field name via ``fields`` / ``exclude``."""
    # ``fields`` dropping the file column drops it from the input.
    only_label = _build_input(
        MediaSpecimen,
        operation_kind=CREATE,
        fields=("label",),
    )
    assert "attachment" not in field_map(only_label)

    # ``fields`` naming the file column keeps it as ``Upload``.
    with_file = _build_input(
        MediaSpecimen,
        operation_kind=CREATE,
        fields=("label", "attachment"),
    )
    assert inner_type(field_map(with_file)["attachment"]) is Upload

    # ``exclude`` of the file column drops it too.
    excluded = _build_input(
        MediaSpecimen,
        operation_kind=CREATE,
        exclude=("attachment",),
    )
    assert "attachment" not in field_map(excluded)


def test_file_field_consumer_override_skips_generated_upload_field() -> None:
    """A file column in ``overrides`` is SKIPPED, exactly like a scalar column.

    The file column participates in the ``Meta.input_class`` merge override: the
    override skip runs for it as for any scalar, so the generator emits no
    ``Upload`` field for it and the consumer's own definition stands.
    """
    cls = _build_input(
        MediaSpecimen,
        operation_kind=CREATE,
        overrides=frozenset({"attachment"}),
    )
    fields = field_map(cls)
    assert "attachment" not in fields  # overridden -> skipped, not clobbered
    assert "label" in fields  # the non-overridden column still generates


# ---------------------------------------------------------------------------
# FieldError + payload wrapper (Decision 7)
# ---------------------------------------------------------------------------


def test_field_error_envelope_shape() -> None:
    """``FieldError`` has ``field: str`` (non-null) + ``messages: list[str]`` (non-null list)."""
    definition = get_object_definition(FieldError, strict=True)
    fields = {f.python_name: f for f in definition.fields}
    assert fields["field"].type is str
    assert isinstance(fields["messages"].type, StrawberryList)
    assert fields["messages"].type.of_type is str


def test_field_error_field_set_is_frozen() -> None:
    """``FieldError``'s field SET is pinned, so widening the shared envelope is deliberate.

    Every write flavor returns ``errors: list[FieldError]`` off the SAME class
    (spec-036 Decision 7; the form and serializer/auth flavor cards reuse it rather
    than declaring their own), so a field added or removed here changes the wire
    contract for all of them and for every consumer client at once. The shape
    row above asserts two members individually, so it cannot see another one
    arriving. Set equality is the gate: a flavor that wants a fifth field has to
    change this row on purpose.
    """
    definition = get_object_definition(FieldError, strict=True)
    assert {f.python_name for f in definition.fields} == {
        "field",
        "messages",
        "codes",
        "path",
    }


def test_field_error_wire_name_set_on_a_generated_payload_is_frozen() -> None:
    """The WIRE name set a payload's ``errors`` exposes is pinned, not only the Python set.

    The row above pins the Python attribute set; a consumer selects wire names, so
    a ``strawberry.field(name=...)`` rename or a dropped member is a breaking
    envelope change even when the Python set is untouched. Reached through
    ``build_payload_type`` (the generator every flavor's payload comes from) so the
    assertion covers the type as it actually reaches a client, and the two rows
    fail independently.
    """
    _, relay_type = make_relay_target()
    payload = build_payload_type("CreateThing", object_type=relay_type)
    errors_field = {f.python_name: f for f in payload.__strawberry_definition__.fields}["errors"]
    assert isinstance(errors_field.type, StrawberryList)
    error_type = errors_field.type.of_type
    assert error_type is FieldError
    # No member name carries an underscore, so the auto-camel-case of an
    # un-overridden ``python_name`` is the name itself; an explicit
    # ``strawberry.field(name=...)`` rename surfaces as ``graphql_name`` and fails.
    graphql_names = {
        field.graphql_name or field.python_name
        for field in get_object_definition(error_type, strict=True).fields
    }
    assert graphql_names == {
        "field",
        "messages",
        "codes",
        "path",
    }


def test_payload_model_less_shape() -> None:
    """A model-less payload (object_type=None) yields ``ok: bool`` + ``errors`` with no object slot."""
    payload = build_payload_type("DoAction", object_type=None)
    assert payload.__name__ == "DoActionPayload"
    fields = {f.python_name: f for f in payload.__strawberry_definition__.fields}
    assert "ok" in fields
    assert fields["ok"].type is bool
    assert "errors" in fields
    assert isinstance(fields["errors"].type, StrawberryList)
    assert fields["errors"].type.of_type is FieldError
    assert "node" not in fields
    assert "result" not in fields


def test_payload_refuses_a_decorator_that_attaches_no_definition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``strawberry.type`` that hands back the bare class raises instead of passing it on."""

    def bare(cls: type[object], **_kwargs: object) -> type[object]:
        return cls

    monkeypatch.setattr(strawberry, "type", bare)
    with pytest.raises(TypeError, match="attached no object definition to 'DoActionPayload'"):
        build_payload_type("DoAction", object_type=None)


def test_payload_type_name_keeps_an_underscore_in_the_mutation_name() -> None:
    """A mutation class named with an underscore publishes ``<Name>Payload`` verbatim.

    Strawberry names a type given no ``name=`` ``to_camel_case(__name__)``, which
    re-cases ``Create_CategoryPayload`` to ``CreateCategorypayload``; the builder pins
    the spec-036 Decision 7 ``payload_type_name`` so the definition and the SDL
    carry the name every lazy return ref resolves by.
    """
    payload = build_payload_type("Create_Category", object_type=None)
    assert payload.__strawberry_definition__.name == "Create_CategoryPayload"

    # The ``object`` return is replaced below; Strawberry reads the field type from there.
    def _probe() -> object:
        return None

    _probe.__annotations__ = {"return": payload | None}
    query = strawberry.type(type("Query", (), {"probe": strawberry.field(resolver=_probe)}))

    sdl = strawberry.Schema(query=query, config=strawberry_config()).as_str()
    assert "type Create_CategoryPayload " in sdl
    assert "CreateCategorypayload" not in sdl


def test_payload_slot_is_the_uniform_one_for_the_object_type() -> None:
    """The object slot is the one ``payload_object_slot`` names, never model-derived.

    A Relay-Node target exposes ``node``, any other ``result``; the field set is
    exactly the slot plus ``errors``, so no model-named field (``genre``, ``branch``)
    rides beside it.
    """
    _, relay_type = make_relay_target()
    payload_relay = build_payload_type("CreateRelayAuto", object_type=relay_type)
    fields_relay = {f.python_name for f in payload_relay.__strawberry_definition__.fields}
    assert fields_relay == {"node", "errors"}

    _, plain_type = _make_non_relay_target()
    payload_plain = build_payload_type("CreatePlainAuto", object_type=plain_type)
    fields_plain = {f.python_name for f in payload_plain.__strawberry_definition__.fields}
    assert fields_plain == {"result", "errors"}


# ---------------------------------------------------------------------------
# editable_input_fields - a forward ForeignObject's value lives in its carriers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("child_name", "names"),
    [
        ("LnkPairChild", ["p_tenant", "p_code", "name"]),
        ("LnkColumnChild", ["p_id", "name"]),
        ("LnkSlugObjectChild", ["p_slug", "name"]),
        ("LnkSlugChild", ["name", "parent"]),
    ],
    ids=[
        "two_column_fo",
        "one_column_fo",
        "one_column_fo_non_pk",
        "to_field_fk",
    ],
)
def test_editable_fields_keep_foreign_object_carriers_not_the_relation(
    child_name: str,
    names: list[str],
) -> None:
    """A forward ``ForeignObject`` is left out of the basis; its carrier columns stay in it.

    The relation stores no column of its own (its value is the carriers), the
    same reason a ``GenericForeignKey`` is never an input, so the generated
    input writes the carriers as the scalars they are. A ``ForeignKey`` keeps
    its ``<field>_id`` input whatever column it targets.
    """
    model = _link_model(child_name)
    assert [field.name for field in editable_input_fields(model, operation_kind=PARTIAL)] == names


def _link_model(name: str) -> type[models.Model]:
    """Return the link fixture model ``tests.optimizer._link_models`` declares as ``name``."""
    model = read_attr(_link_models, name)
    assert isinstance(model, type)
    assert issubclass(model, models.Model)
    return model


def _carrier_backed_link_message(
    model: str,
    key: str,
    targets: str,
    carriers: str,
    remedy: str,
) -> str:
    return re.escape(
        f"DjangoMutation for {model} declares `{key}` naming {model}.parent, a ForeignObject "
        f"that targets LnkParent ({targets}) through the carrier column(s) ({carriers}). It "
        f"has no column of its own and cannot be generated as a mutation input. {remedy}",
    )


@pytest.mark.parametrize(
    ("child_name", "targets", "carriers"),
    [("LnkPairChild", "tenant, code", "p_tenant, p_code"), ("LnkColumnChild", "id", "p_id")],
    ids=["two_column_fo", "one_column_fo"],
)
@pytest.mark.parametrize(
    ("key", "remedy"),
    [
        ("fields", "Name its carrier field(s) ({carriers}) in `fields` instead."),
        ("exclude", "It is never part of the generated input; drop it from `exclude`."),
    ],
    ids=["fields", "exclude"],
)
def test_editable_fields_reject_naming_a_foreign_object(
    child_name: str,
    targets: str,
    carriers: str,
    key: str,
    remedy: str,
) -> None:
    """Naming a forward ``ForeignObject`` in ``fields`` or ``exclude`` names its link columns.

    It is never part of the basis, so naming it is the unknown-name rejection
    every other non-basis field gets, worded with the relation's target and
    carrier columns and the remedy for each key.
    """
    model = _link_model(child_name)
    message = _carrier_backed_link_message(
        child_name,
        key,
        targets,
        carriers,
        remedy.format(carriers=carriers),
    )
    with pytest.raises(ConfigurationError, match=message):
        _narrow(model, key, iter(("name", "parent")))


@pytest.mark.parametrize(
    (
        "from_fields",
        "to_fields",
        "carriers",
        "remedy",
    ),
    [
        (
            ["owner"],
            ["id"],
            "owner_id",
            "Name its carrier field(s) (owner) in `fields` instead.",
        ),
        (
            ["id"],
            ["id"],
            "id",
            (
                "Its carrier field(s) (id) are not mutation inputs, so a generated input cannot "
                "set it; drop it from `fields`."
            ),
        ),
        (
            ["id", "p_code"],
            ["tenant", "code"],
            "id, p_code",
            (
                "Name its carrier field(s) (p_code) in `fields` instead. Its other carrier "
                "field(s) (id) are not mutation inputs."
            ),
        ),
    ],
    ids=["foreign_key_carrier", "pk_carrier", "pk_and_column_carriers"],
)
def test_editable_fields_offer_only_carriers_that_are_inputs(
    from_fields: list[str],
    to_fields: list[str],
    carriers: str,
    remedy: str,
) -> None:
    """The ``fields`` remedy names carrier FIELDS the input carries, and only those.

    ``Meta.fields`` takes field names, so a ``ForeignKey`` carrier is offered as
    ``owner``, never its ``owner_id`` column; a primary-key carrier is never an
    input, so it is reported as one instead of offered. Each offered name is an
    input ``editable_input_fields`` keeps.
    """
    model = _carrier_probe_model(from_fields, to_fields)
    targets = ", ".join(to_fields)
    with pytest.raises(
        ConfigurationError,
        match=_carrier_backed_link_message("LnkCarrierProbe", "fields", targets, carriers, remedy),
    ):
        editable_input_fields(model, fields=("parent",), operation_kind=PARTIAL)
    offered = {name for name in ("owner", "p_code") if f"({name})" in remedy}
    assert offered <= {
        field.name for field in editable_input_fields(model, operation_kind=PARTIAL)
    }


def test_editable_fields_refuse_the_empty_selection_a_pk_carrier_remedy_leaves() -> None:
    """A link whose only carrier is the primary key offers nothing; ``fields=()`` is refused.

    Dropping the link from ``fields`` leaves an empty selection, which the selection
    refuses with the flavor's empty-input error naming the update input.
    """
    model = _carrier_probe_model(["id"], ["id"])
    with pytest.raises(ConfigurationError) as exc:
        editable_input_fields(model, fields=(), operation_kind=PARTIAL)
    assert str(exc.value) == _empty_input_message("update", "LnkCarrierProbe")


def _carrier_probe_model(from_fields: list[str], to_fields: list[str]) -> type[models.Model]:
    """Return an unmanaged model whose ``parent`` ``ForeignObject`` rides ``from_fields``."""
    return type(
        "LnkCarrierProbe",
        (models.Model,),
        {
            "__module__": __name__,
            "owner": models.ForeignKey(
                _link_models.LnkParent,
                on_delete=models.CASCADE,
                related_name="+",
            ),
            "p_code": models.TextField(),
            "parent": models.ForeignObject(
                _link_models.LnkParent,
                on_delete=models.CASCADE,
                from_fields=from_fields,
                to_fields=to_fields,
                related_name="+",
            ),
            "Meta": type("Meta", (), {"app_label": "products", "managed": False}),
        },
    )


def test_editable_fields_report_fields_and_exclude_together_before_a_foreign_object() -> None:
    """``fields`` beside ``exclude`` is the mutual-exclusion error, whichever names the link."""
    with pytest.raises(ConfigurationError, match="both `fields` and `exclude`"):
        editable_input_fields(
            _link_models.LnkPairChild,
            fields=("parent",),
            exclude=("name",),
            operation_kind=PARTIAL,
        )


@pytest.mark.parametrize("key", ["fields", "exclude"])
def test_editable_fields_reject_a_reverse_generic_relation_as_an_unknown_name(key: str) -> None:
    """A reverse ``GenericRel`` is a reverse relation, not a carrier-backed link.

    A ``GenericRelation`` with a ``related_query_name`` adds that reverse
    descriptor to the generic-key model's fields, and its link pairs read the
    ``object_id`` column. It is the reverse side of the holder's relation, so
    naming it gets the unknown-name rejection every reverse relation gets,
    never the forward ``ForeignObject`` error that offers ``object_id`` as its
    carrier.
    """
    tag = RpGenericTag

    assert [field.name for field in editable_input_fields(tag, operation_kind=PARTIAL)] == [
        "name",
        "content_type",
        "object_id",
    ]
    with pytest.raises(
        ConfigurationError,
        match=re.escape(
            f"DjangoMutation for RpGenericTag declares `{key}` naming non-editable or "
            "unknown field(s): ['holder'].",
        ),
    ):
        _narrow(tag, key, ("name", "holder"))


def test_generated_input_over_a_foreign_object_model_binds_its_carriers() -> None:
    """The full-shape input over a ``ForeignObject`` child binds: carriers are scalar inputs.

    The relation contributes no ``parent_id`` attr, so the bind-time reverse map
    resolves every generated attr to a concrete column.
    """
    input_cls = _build_input(
        _link_models.LnkPairChild,
        operation_kind=CREATE,
    )
    assert list(field_map(input_cls)) == ["p_tenant", "p_code", "name"]
    specs, _model_fields = mutation_input_field_specs(
        _link_models.LnkPairChild,
        input_cls,
        editable_input_fields(_link_models.LnkPairChild, operation_kind=CREATE),
    )
    assert {spec.input_attr: spec.kind for spec in specs} == dict.fromkeys(
        ("p_tenant", "p_code", "name"),
        SCALAR,
    )


# ---------------------------------------------------------------------------
# mutation_input_field_specs - bind-time reverse map
# ---------------------------------------------------------------------------


def test_mutation_input_field_specs_covers_generated_input() -> None:
    """Specs cover every generated input attr; FK target_name is ``<field>_id``."""
    input_cls = _build_input(
        product_models.Item,
        operation_kind=CREATE,
    )
    specs, model_fields = mutation_input_field_specs(
        product_models.Item,
        input_cls,
        editable_input_fields(product_models.Item, operation_kind=CREATE),
    )
    by_attr = {spec.input_attr: spec for spec in specs}
    assert set(by_attr) == set(field_map(input_cls))
    assert by_attr["name"].kind == SCALAR
    assert by_attr["name"].target_name == "name"
    assert by_attr["category_id"].kind == RELATION_SINGLE
    assert by_attr["category_id"].target_name == "category_id"
    assert by_attr["category_id"].related_model is product_models.Category
    assert model_fields["category_id"] is product_models.Item._meta.get_field("category")
    assert model_fields["name"] is product_models.Item._meta.get_field("name")


def test_mutation_input_field_specs_record_the_bind_time_wire_name() -> None:
    """A spec records a field's explicit ``name=``, else the default converter's name.

    The bind runs before any schema exists. A request renames each spec to the name
    the executing schema published (``utils/inputs.py::published_input_specs``) and
    keeps the bind's name only where it has no executable schema to read (a
    direct-call stub), so the bind's name is the default converter's: the generated
    ``category_id`` records ``categoryId``, and a consumer field declared with
    ``name="title"`` records ``title``.
    """

    @strawberry.input
    class ConsumerInput:
        name: str = strawberry.field(name="title")

    remainder = _build_input(
        product_models.Item,
        operation_kind=CREATE,
        overrides=frozenset({"name"}),
    )
    merged = strawberry.input(type("BindNameItemInput", (ConsumerInput, remainder), {}))

    specs, _model_fields = mutation_input_field_specs(
        product_models.Item,
        merged,
        editable_input_fields(product_models.Item, operation_kind=CREATE),
    )
    by_attr = {spec.input_attr: spec for spec in specs}
    assert by_attr["name"].graphql_name == "title"
    assert by_attr["category_id"].graphql_name == "categoryId"


def test_mutation_input_field_specs_record_the_column_a_to_field_relation_stores() -> None:
    """A relation into a ``to_field`` key records the stored column; a pk-keyed one records none.

    ``PatronProfile.favorite_genre`` stores ``Genre.name``; ``patron`` stores the patron pk,
    and a scalar records nothing.
    """

    @strawberry.input
    class ProfileInput:
        patron_id: int
        favorite_genre_id: int | None
        address_2: str

    assert has_object_definition(ProfileInput)
    specs, _model_fields = mutation_input_field_specs(
        library_models.PatronProfile,
        ProfileInput,
        editable_input_fields(library_models.PatronProfile, operation_kind=CREATE),
    )

    assert {spec.input_attr: spec.key_attname for spec in specs} == {
        "patron_id": None,
        "favorite_genre_id": "name",
        "address_2": None,
    }


def test_mutation_input_field_specs_rejects_non_column_attr() -> None:
    """A merged-input attr no selected column generates fails at spec synthesis."""

    @strawberry.input
    class Rogue:
        not_a_column: str

    assert has_object_definition(Rogue)
    with pytest.raises(ConfigurationError, match="not_a_column"):
        mutation_input_field_specs(
            product_models.Item,
            Rogue,
            editable_input_fields(product_models.Item, operation_kind=CREATE),
        )


def test_mutation_input_field_specs_rejects_a_column_outside_the_selection() -> None:
    """A real column the shape did not select has no entry in the reverse map."""

    @strawberry.input
    class Narrowed:
        category_id: int

    assert has_object_definition(Narrowed)
    selected = editable_input_fields(product_models.Item, fields=("name",), operation_kind=CREATE)
    with pytest.raises(ConfigurationError, match="category_id"):
        mutation_input_field_specs(product_models.Item, Narrowed, selected)


def test_mutation_input_field_specs_rejects_generic_foreign_key_attr() -> None:
    """A virtual relation (GFK) is not a concrete column, so no selected column generates it."""

    @strawberry.input
    class Rogue:
        content_object_id: int

    assert has_object_definition(Rogue)
    with pytest.raises(ConfigurationError, match="content_object_id"):
        mutation_input_field_specs(
            library_models.TaggedItem,
            Rogue,
            editable_input_fields(library_models.TaggedItem, operation_kind=CREATE),
        )


def test_mutation_input_field_specs_classifies_m2m() -> None:
    """Forward M2M is ``RELATION_MULTI`` keyed by the field name, not ``<name>_id``."""

    @strawberry.input
    class Probe:
        genres: list[int]

    assert has_object_definition(Probe)
    specs, model_fields = mutation_input_field_specs(
        library_models.Book,
        Probe,
        editable_input_fields(library_models.Book, operation_kind=CREATE),
    )
    assert specs[0].kind == RELATION_MULTI
    assert specs[0].target_name == "genres"
    assert model_fields["genres"] is library_models.Book._meta.get_field("genres")


def test_mutation_input_field_specs_marks_excluded_kind() -> None:
    """``excluded_attrs`` records kind ``EXCLUDED`` without changing target_name."""

    @strawberry.input
    class Probe:
        name: str

    assert has_object_definition(Probe)
    specs, _model_fields = mutation_input_field_specs(
        product_models.Item,
        Probe,
        editable_input_fields(product_models.Item, operation_kind=CREATE),
        excluded_attrs={"name"},
    )
    assert specs[0].kind == EXCLUDED
    assert specs[0].target_name == "name"


# ---------------------------------------------------------------------------
# Public export
# ---------------------------------------------------------------------------


def test_field_error_is_public_export() -> None:
    """``FieldError`` is exported from the package root and listed in ``__all__``."""
    assert django_strawberry_framework.FieldError is FieldError
    assert FieldErrorFromPackage is FieldError
    assert "FieldError" in django_strawberry_framework.__all__


def test_mutation_input_shape_walks_the_basis_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """One shape derivation walks the model's fields once, full and narrowed alike."""
    walks = 0
    original_get_fields = product_models.Item._meta.get_fields

    def counting_get_fields() -> Sequence[object]:
        nonlocal walks
        walks += 1
        return original_get_fields()

    monkeypatch.setattr(product_models.Item._meta, "get_fields", counting_get_fields)

    full = mutation_input_shape(product_models.Item, CREATE)
    assert walks == 1
    assert full.type_name == "ItemInput"
    assert [field.name for field in full.selected] == [
        field.name for field in editable_input_fields(product_models.Item, operation_kind=CREATE)
    ]

    walks = 0
    narrowed = mutation_input_shape(
        product_models.Item,
        CREATE,
        fields=iter(("name", "category")),
    )
    assert walks == 1
    assert narrowed.type_name == "ItemCategoryNameInput"
    assert [field.name for field in narrowed.selected] == ["name", "category"]

    walks = 0
    partial = mutation_input_shape(product_models.Item, PARTIAL)
    assert walks == 1
    assert partial.type_name == "ItemPartialInput"


def test_editable_input_fields_normalizes_its_declared_sequences() -> None:
    """A bare string or a duplicate name is rejected here too, not only at the metaclass.

    ``editable_input_fields`` is a PUBLIC generator the auth and form adapters
    call directly, bypassing ``DjangoMutation._validate_meta``. Freezing its
    sequences with a bare ``tuple(...)`` would let a bare string reaching it
    iterate as characters and a duplicate name collapse silently - both malformed
    declarations that the same narrowing spine rejects for the form and
    serializer flavors.
    """
    with pytest.raises(ConfigurationError, match="not a bare string"):
        editable_input_fields(product_models.Item, fields="name", operation_kind=PARTIAL)
    with pytest.raises(ConfigurationError, match="duplicate field name"):
        editable_input_fields(product_models.Item, fields=("name", "name"), operation_kind=PARTIAL)


# ---------------------------------------------------------------------------
# Generator-kind display word (single-sited subject word)
# ---------------------------------------------------------------------------


def test_operation_kind_display_word_maps_create_and_partial() -> None:
    """The generator-kind display word reads ``"create"`` / ``"update"``."""
    assert mutation_inputs._operation_kind_display_word(CREATE) == "create"
    assert mutation_inputs._operation_kind_display_word(PARTIAL) == "update"

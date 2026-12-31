"""FilterSet construction, generation provenance, form data, callback counts, and object identity.

Covers the metaclass (`FilterSetMetaclass`), `FilterSet`'s class-creation
behavior (cycle-safe `get_filters` expansion + `get_fields` narrowing),
the spec-027 Decision 4 Relay-vs-scalar conditional in
`filter_for_field`, and the spec-027 Decision 8 apply pipeline
(`apply_sync` / `apply_async` / `apply` + the five named helpers).

Empty-filter, ``FILTER_INVALID``, nested ``check_<field>_permission`` denial,
EXISTS SQL, and Relay-relation ``isNull`` Boolean vs GlobalID-list ``exact``
live in ``test_library_api.py`` / ``test_products_api.py``.
This file keeps generation provenance, capability gates, permission callback
counts, normalized form data and exact query-object state.
``test_filter_apply_compatibility_api.py`` owns dispatcher errors and consumer
contexts; ``test_filter_consumer_contracts_api.py`` owns explicit related querysets;
``test_filter_publication_api.py`` owns published shapes, constructor-edited fields
and the corresponding request outcomes.

Consumer-shaped queryset multiplicity, generated relation/reverse predicates and operator bags
live in ``test_filter_querysets_api.py``, ``test_generated_relation_filters_api.py``,
``test_generated_reverse_filters_api.py`` and ``test_library_api.py`` under
``examples/fakeshop/test_query/``. Exact normalized form keys, generation markers and raw Query
state remain package observations.

Default values, unresolved targets, consumer forms and prefixed methods are owned by
``examples/fakeshop/test_query/test_relation_filter_defaults_api.py``.
Compound values, projected reentry and authored empty relation keys are owned by
``examples/fakeshop/test_query/test_relation_filter_form_paths_api.py``.
Null extension, orphan-safe negation and correlated SQL are owned by
``examples/fakeshop/test_query/test_relation_leaf_sql_api.py``.
The retained projection classes, class templates and callback counts are private
observations; these live siblings own their corresponding payloads and SQL.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime
import importlib
import re
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import (
    TYPE_CHECKING,
    ClassVar,
    NamedTuple,
    NoReturn,
    TypeAlias,
    TypeVar,
    cast,
)
from unittest import mock

import django_filters
import pytest
import strawberry
from apps.kanban import models as kanban_models
from apps.library import models as library_models
from apps.library.filters import (
    BookFilter,
    LoanFilter,
    PatronFilter,
)
from apps.products import services
from apps.products.models import Category, Item
from apps.scalars import models as scalar_models
from asgiref.sync import sync_to_async
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldError
from django.db import DEFAULT_DB_ALIAS, connection, connections, models
from django.db import models as dj_models
from django.db import models as django_models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.base.operations import BaseDatabaseOperations
from django.db.backends.sqlite3.operations import DatabaseOperations as SQLiteOperations
from django.db.models import Count, Exists, Lookup, Q, QuerySet
from django.db.models.functions import Length, Upper
from django.forms import ModelChoiceField, ModelMultipleChoiceField
from django.forms.utils import ErrorDict
from django.http import HttpRequest, QueryDict
from django.test import override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps, register_lookup
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy
from django_filters import (
    AllValuesFilter,
    BaseInFilter,
    BaseRangeFilter,
    BooleanFilter,
    CharFilter,
    ChoiceFilter,
    DateRangeFilter,
    Filter,
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
    MultipleChoiceFilter,
    NumberFilter,
)
from django_filters.exceptions import FieldLookupError
from django_filters.filterset import FILTER_FOR_DBFIELD_DEFAULTS as UPSTREAM
from django_filters.filterset import BaseFilterSet, UnknownFieldBehavior
from django_filters.filterset import FilterSetMetaclass as DjangoFilterMetaclass
from django_filters.utils import label_for_filter
from django_filters.widgets import SuffixedMultiWidget
from graphql import GraphQLError
from graphql_client import captured_sql, statement_counts
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import Never, override

from django_strawberry_framework import (
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError, PathResolutionError
from django_strawberry_framework.filters import (
    ArrayFilter,
    FilterSet,
    FilterSetMetaclass,
    GlobalIDFilter,
    GlobalIDMultipleChoiceFilter,
    ListFilter,
    RangeFilter,
    RelatedFilter,
)
from django_strawberry_framework.filters import sets as sets_module
from django_strawberry_framework.filters.base import (
    _GLOBALID_RELATION_PK_ATTR,
    EnumChoiceFilter,
    EnumLookupFilter,
    EnumMemberValue,
    IntegerInFilter,
    MembershipInFilter,
    ProjectedChildFilter,
    RelationPkFilter,
    RelationPkMultipleFilter,
    _filterset_walked_lookup,
    _GlobalIDMultipleChoiceField,
    _integer_compared_column,
    membership_in_filter_class,
)
from django_strawberry_framework.filters.inputs import (
    _field_specs,
    convert_filter_to_input_annotation,
    filter_lookup_table,
)
from django_strawberry_framework.filters.provenance import (
    _GENERATION_PROVENANCE_ATTR,
    ChildProjection,
    FilterOrigin,
    _expansion_record,
    filter_generation_provenance,
)
from django_strawberry_framework.filters.sets import (
    _AUDITED_DJANGO_FILTER_RANGE,
    _DJANGO_FILTER_OPTIMIZER_AUDITED,
    _FILTER_FAMILY_REGISTRY,
    _MODEL_CHOICE_ONLY_EXTRAS,
    ExpansionSnapshot,
    _constrains_nothing,
    _is_audited_family,
    _leaf_eligibility,
    _lookups_for_field,
    _release_is_audited,
)
from django_strawberry_framework.optimizer.predicates import correlated_inner_root
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.types.relay import apply_interfaces
from django_strawberry_framework.utils import introspection, widgets
from django_strawberry_framework.utils._narrowing import (
    class_namespace,
    is_class,
    is_dict,
    is_exact_pair,
    is_list_or_tuple,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.input_values import UNSET, iter_active_fields
from django_strawberry_framework.utils.permissions import (
    DeclaredHop,
    UndeclaredHop,
    relation_path_gates,
)
from django_strawberry_framework.utils.querysets import SyncMisuseError, joinless_relation_on
from django_strawberry_framework.utils.relations import ClassifiedPath, classify_path
from django_strawberry_framework.utils.typing import object_result
from django_strawberry_framework.utils.widgets import multi_widget_keys
from tests._cleaned_filter_sets import priced_filter_class
from tests._filter_key_models import _DecimalKeyedHolder
from tests._idioms import (
    CATEGORY_COLUMNS,
    NAME_LOOKUPS,
    STR_ENUM,
    STR_SUBCLASS_KINDS,
    canonical_order,
    definition_raises,
    is_object_dict,
    pickle_roundtrip,
    saved_pk,
    scrambled,
    str_subclass_name,
)
from tests._postgres_fields import (
    FakeArrayField,
    FakeSplitArrayWidget,
    patch_array_field,
    real_array_of,
)
from tests._postgresql_stand_in import BINDING_MODES, postgresql_stand_in
from tests._relation_fixtures import (
    RpGenericHolder,
    RpGenericProxyHolder,
    RpGenericTag,
    generic_fixture_rows,
)
from tests._relation_fixtures import _RpUnmanagedProductsModel as _CrUnmanagedModel
from tests.optimizer import _link_models

if TYPE_CHECKING:
    from typing_extensions import TypeIs

    from django_strawberry_framework.utils.typing import ModelField

_M = TypeVar("_M", bound=django_models.Model)

if TYPE_CHECKING:
    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them;
    # ``null=True`` adds ``None`` to both.
    _FK: TypeAlias = django_models.ForeignKey[_M, _M]
    _O2O: TypeAlias = django_models.OneToOneField[_M, _M]
    _Text: TypeAlias = django_models.TextField[str, str]
    _PositiveInt: TypeAlias = django_models.PositiveIntegerField[
        float | int | str,
        int,
    ]
    _JSON: TypeAlias = django_models.JSONField[object, object]


def _is_model_choice_field(field: object) -> TypeIs[ModelChoiceField[django_models.Model]]:
    """Return whether ``field`` is a ``ModelChoiceField`` (multiple-choice subclass included)."""
    return isinstance(field, ModelChoiceField)


def _is_model_multiple_choice_field(
    field: object,
) -> TypeIs[ModelMultipleChoiceField[django_models.Model]]:
    """Return whether ``field`` is a ``ModelMultipleChoiceField``."""
    return isinstance(field, ModelMultipleChoiceField)


def _snapshot(filterset_class: type[FilterSet]) -> ExpansionSnapshot:
    """Return ``filterset_class``'s published expansion snapshot, failing when none is published."""
    snapshot = filterset_class._expansion_snapshot()
    assert snapshot is not None
    return snapshot


def _eligibility(filterset_class: type[FilterSet], name: str) -> bool | None:
    """Return ``_leaf_eligibility`` of the filter ``filterset_class`` publishes as ``name``."""
    model = filterset_class._meta.model
    assert model is not None
    return _leaf_eligibility(model, _snapshot(filterset_class).filters[name])


def _provenance(filter_instance: object) -> FilterOrigin:
    """Return the generation-provenance origin stamped on ``filter_instance``, failing when unstamped."""
    provenance = filter_generation_provenance(filter_instance)
    assert provenance is not None
    return provenance


class _CrDesk(django_models.Model):
    """Root of a test-local multi-table-inheritance line the target-model check reads.

    Fakeshop's ``Venue`` line has no forward relation onto a column a child
    declares, and no child keyed on anything but its parent link, so these
    models stand in for the shapes the check refuses there. ``managed = False``:
    the check runs at expansion and reads no table.
    """

    name: _Text = django_models.TextField()

    class Meta:
        app_label = "products"
        managed = False


class _CrKioskDesk(_CrDesk):
    """An MTI child declaring its own unique ``kiosk_code``."""

    kiosk_code: _Text = django_models.TextField(unique=True)

    # basedpyright: Django's ModelBase pops a concrete model's Meta (only an abstract model keeps
    # one), so _CrDesk has no Meta at run time for this one to subclass
    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        app_label = "products"
        managed = False


class _CrOwnKeyDesk(_CrDesk):
    """An MTI child keyed on its own ``code``, so its parent link is not its primary key."""

    code: _Text = django_models.TextField(primary_key=True)

    # basedpyright: Django's ModelBase pops a concrete model's Meta (only an abstract model keeps
    # one), so _CrDesk has no Meta at run time for this one to subclass
    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        app_label = "products"
        managed = False


class _CrLamp(django_models.Model):
    """A lamp keyed to desks by their key and to kiosk desks by the child's ``kiosk_code``.

    One relation per link shape onto each side: a foreign key, a one-to-one and
    a many-to-many onto ``_CrDesk``'s key, and the same three onto
    ``_CrKioskDesk.kiosk_code``.
    """

    desk: _FK[_CrDesk] = django_models.ForeignKey(
        _CrDesk,
        on_delete=django_models.CASCADE,
        related_name="lamps",
    )
    spare_desk: _O2O[_CrDesk] = django_models.OneToOneField(
        _CrDesk,
        on_delete=django_models.CASCADE,
        related_name="spare_lamp",
    )
    desks: django_models.ManyToManyField[_CrDesk, django_models.Model] = (
        django_models.ManyToManyField(_CrDesk, related_name="shared_lamps")
    )
    kiosk: _FK[_CrKioskDesk] = django_models.ForeignKey(
        _CrKioskDesk,
        on_delete=django_models.CASCADE,
        to_field="kiosk_code",
        related_name="kiosk_lamps",
    )
    spare_kiosk: _O2O[_CrKioskDesk] = django_models.OneToOneField(
        _CrKioskDesk,
        on_delete=django_models.CASCADE,
        to_field="kiosk_code",
        related_name="spare_kiosk_lamp",
    )
    kiosks: django_models.ManyToManyField[_CrKioskDesk, CrLampKiosk] = (
        django_models.ManyToManyField(
            _CrKioskDesk,
            through="CrLampKiosk",
            related_name="shared_kiosk_lamps",
        )
    )

    class Meta:
        app_label = "products"
        managed = False


class CrLampKiosk(django_models.Model):
    """The ``_CrLamp.kiosks`` join row, keyed to the kiosk desk by its ``kiosk_code``."""

    lamp: _FK[_CrLamp] = django_models.ForeignKey(_CrLamp, on_delete=django_models.CASCADE)
    kiosk: _FK[_CrKioskDesk] = django_models.ForeignKey(
        _CrKioskDesk,
        on_delete=django_models.CASCADE,
        to_field="kiosk_code",
    )

    class Meta:
        app_label = "products"
        managed = False


class _CrDeskNote(django_models.Model):
    """A generic-key note whose reverse ``GenericRel`` ``note_desk`` reaches ``_CrNoteDesk``.

    Its ``object_id`` is no foreign key: a note may carry a ``_CrNoteRoot`` row's
    pk under ``_CrNoteDesk``'s content type with no ``_CrNoteDesk`` row extending it.
    """

    # DO_NOTHING, not CASCADE: this unmanaged model has no table, so a cascade would make
    # every ContentType delete in the session query a missing table.
    content_type: _FK[ContentType] = django_models.ForeignKey(
        ContentType,
        on_delete=django_models.DO_NOTHING,
        related_name="+",
    )
    object_id: _PositiveInt = django_models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")

    class Meta:
        app_label = "products"
        managed = False


class _CrNoteRoot(_CrUnmanagedModel):
    """Root of the MTI line whose child declares the ``GenericRelation``."""


class _CrNoteDesk(_CrNoteRoot):
    """An MTI child whose ``GenericRelation`` makes ``_CrDeskNote.note_desk`` a visible field."""

    notes = GenericRelation(_CrDeskNote, related_query_name="note_desk")

    class Meta(_CrUnmanagedModel.Meta):
        pass


class _CrHeldNote(_CrUnmanagedModel):
    """An MTI root declaring a ``GenericForeignKey`` over its content type and object id."""

    # DO_NOTHING, not CASCADE: this unmanaged model has no table, so a cascade would make
    # every ContentType delete in the session query a missing table.
    content_type: _FK[ContentType] = django_models.ForeignKey(
        ContentType,
        on_delete=django_models.DO_NOTHING,
        related_name="+",
    )
    object_id: _PositiveInt = django_models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    notes: _JSON = django_models.JSONField(default=dict)


class _CrHeldNoteCopy(_CrHeldNote):
    """An MTI child inheriting the ``GenericForeignKey`` its root declares."""

    class Meta(_CrUnmanagedModel.Meta):
        pass


class _CrLooseLamp(django_models.Model):
    """A lamp keyed to kiosk desks by their key, through links with and without a constraint.

    ``kiosk`` / ``kiosks`` are enforced foreign keys; ``loose_kiosk`` /
    ``loose_kiosks`` (``db_constraint=False``) and ``object_kiosk`` (a
    ``ForeignObject``) create none, so each may hold a ``_CrDesk`` row's pk no
    ``_CrKioskDesk`` row extends.
    """

    kiosk: _FK[_CrKioskDesk] = django_models.ForeignKey(
        _CrKioskDesk,
        on_delete=django_models.CASCADE,
        related_name="+",
    )
    kiosks: django_models.ManyToManyField[_CrKioskDesk, django_models.Model] = (
        django_models.ManyToManyField(_CrKioskDesk, related_name="+")
    )
    loose_kiosk: _FK[_CrKioskDesk] = django_models.ForeignKey(
        _CrKioskDesk,
        on_delete=django_models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    loose_kiosks: django_models.ManyToManyField[_CrKioskDesk, django_models.Model] = (
        django_models.ManyToManyField(_CrKioskDesk, db_constraint=False, related_name="+")
    )
    kiosk_ref: _PositiveInt = django_models.PositiveIntegerField()
    object_kiosk: django_models.ForeignObject[_CrKioskDesk, _CrKioskDesk] = (
        django_models.ForeignObject(
            _CrKioskDesk,
            on_delete=django_models.DO_NOTHING,
            from_fields=["kiosk_ref"],
            to_fields=["_crdesk_ptr"],
            related_name="+",
        )
    )

    class Meta:
        app_label = "products"
        managed = False


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


class _RequestContext:
    """The `info.context` shape the filter pipeline reads: one `request`."""

    def __init__(self, req: HttpRequest) -> None:
        super().__init__()
        self.request = req


class _RequestInfo:
    """The `info` shape the filter pipeline reads: one `context`."""

    def __init__(self, ctx: _RequestContext) -> None:
        super().__init__()
        self.context = ctx


def _make_info(request: HttpRequest | None = None) -> _RequestInfo:
    """Return a minimal `info`-shaped object carrying `info.context.request`."""
    return _RequestInfo(_RequestContext(request or HttpRequest()))


def test_filterset_metaclass_is_django_filter_metaclass_subclass() -> None:
    assert issubclass(FilterSetMetaclass, DjangoFilterMetaclass)


def test_filterset_metaclass_collects_related_filters() -> None:
    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class BranchFilter(FilterSet):
        shelves = RelatedFilter(ShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    assert isinstance(BranchFilter.related_filters, OrderedDict)
    assert "shelves" in BranchFilter.related_filters
    assert BranchFilter.related_filters["shelves"].bound_filterset is BranchFilter


def test_filterset_metaclass_none_removal_survives_diamond_inheritance() -> None:
    """An earlier base's ``None`` tombstone prevents later-base resurrection."""
    ShelfFilter = _shelf_filter()

    class BaseFilter(FilterSet):
        # ``None`` in a subclass is the django-filter removal idiom, so the slot admits it.
        shelves: RelatedFilter | None = RelatedFilter(ShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class RemovedFilter(BaseFilter):
        shelves = None

    class KeptFilter(BaseFilter):
        pass

    class CombinedFilter(RemovedFilter, KeptFilter):
        pass

    surfaces = {
        filterset_cls.__name__: (
            list(filterset_cls.declared_filters),
            list(filterset_cls.related_filters),
            list(filterset_cls.base_filters),
            list(filterset_cls.get_filters()),
        )
        for filterset_cls in (RemovedFilter, CombinedFilter)
    }
    assert surfaces == {
        "RemovedFilter": (
            [],
            [],
            ["name"],
            ["name"],
        ),
        "CombinedFilter": (
            [],
            [],
            ["name"],
            ["name"],
        ),
    }
    assert "shelves" in BaseFilter.related_filters
    # The inherited instance is shared and stays bound to its first owner.
    assert KeptFilter.related_filters["shelves"] is BaseFilter.related_filters["shelves"]
    assert KeptFilter.related_filters["shelves"].bound_filterset is BaseFilter


def _shelf_filter() -> type[FilterSet]:
    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    return ShelfFilter


def _branch_filter(shelf: type[FilterSet]) -> type[FilterSet]:
    class BranchFilter(FilterSet):
        shelves = RelatedFilter(shelf, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return BranchFilter


def _category_filter() -> type[FilterSet]:
    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

    return CategoryFilter


def _flat_shelf_filter() -> type[FilterSet]:
    class FlatShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    return FlatShelfFilter


_FLAT_SHELVES_SURFACE = ["name", "shelves", "shelves__code"]
_UNFLAT_SHELVES_SURFACE = ["name", "shelves"]


@pytest.mark.parametrize(
    (
        "base_flat",
        "redeclared_flat",
        "base_surface",
        "redeclared_surface",
    ),
    [
        pytest.param(True, False, _FLAT_SHELVES_SURFACE, _UNFLAT_SHELVES_SURFACE, id="True-False"),
        pytest.param(False, True, _UNFLAT_SHELVES_SURFACE, _FLAT_SHELVES_SURFACE, id="False-True"),
    ],
)
def test_a_redeclared_related_filter_carries_its_own_flat(
    *,
    base_flat: bool,
    redeclared_flat: bool,
    base_surface: list[str],
    redeclared_surface: list[str],
) -> None:
    """A subclass redeclaring the attribute uses the new declaration's ``flat``; the base keeps its own."""
    shelf = _flat_shelf_filter()

    class BaseBranchFilter(FilterSet):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=base_flat)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class RedeclaredBranchFilter(BaseBranchFilter):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=redeclared_flat)

    assert list(BaseBranchFilter.get_filters()) == base_surface
    assert list(RedeclaredBranchFilter.get_filters()) == redeclared_surface


@pytest.mark.parametrize(
    ("first_flat", "second_flat", "surface"),
    [
        pytest.param(True, False, _FLAT_SHELVES_SURFACE, id="True-False"),
        pytest.param(False, True, _UNFLAT_SHELVES_SURFACE, id="False-True"),
    ],
)
def test_a_mixed_flat_diamond_takes_the_first_bases_declaration(
    *,
    first_flat: bool,
    second_flat: bool,
    surface: list[str],
) -> None:
    """In a diamond whose bases declare one attribute with different ``flat``, the first base wins."""
    shelf = _flat_shelf_filter()

    class RootFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class FirstFilter(RootFilter):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=first_flat)

    class SecondFilter(RootFilter):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=second_flat)

    class CombinedFilter(FirstFilter, SecondFilter):
        pass

    first = FirstFilter.related_filters["shelves"]
    assert CombinedFilter.related_filters["shelves"] is first
    assert CombinedFilter.declared_filters["shelves"] is first
    assert CombinedFilter.related_filters["shelves"].flat is first_flat
    assert list(CombinedFilter.get_filters()) == surface


def test_a_borrowed_related_filter_keeps_its_flat() -> None:
    """A declaration assigned from another set keeps ``flat=False`` through the metaclass's copy."""
    shelf = _flat_shelf_filter()

    class DonorBranchFilter(FilterSet):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=False)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class BorrowerBranchFilter(FilterSet):
        shelves = DonorBranchFilter.declared_filters["shelves"]

        class Meta:
            model = library_models.Branch
            fields = {"city": ["exact"]}

    assert BorrowerBranchFilter.related_filters["shelves"].flat is False
    assert list(BorrowerBranchFilter.get_filters()) == ["city", "shelves"]


@pytest.mark.parametrize(
    ("flat", "surface"),
    [
        pytest.param(True, _FLAT_SHELVES_SURFACE, id="True"),
        pytest.param(False, _UNFLAT_SHELVES_SURFACE, id="False"),
    ],
)
def test_a_placeholder_bound_by_redeclaration_takes_the_new_flat(
    *,
    flat: bool,
    surface: list[str],
) -> None:
    """``RelatedFilter(None)`` expands nothing; a subclass binding a target by redeclaring sets ``flat``."""
    shelf = _flat_shelf_filter()

    class PlaceholderBranchFilter(FilterSet):
        shelves = RelatedFilter(None, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class BoundBranchFilter(PlaceholderBranchFilter):
        shelves = RelatedFilter(shelf, field_name="shelves", flat=flat)

    assert list(PlaceholderBranchFilter.get_filters()) == ["name", "shelves"]
    assert list(BoundBranchFilter.get_filters()) == surface


def test_filterset_metaclass_aliases_filter_fields_to_fields() -> None:
    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            filter_fields = {"code": ["exact"]}

    # Aliasing happens at metaclass time; the `Meta.fields` attribute lands.
    assert ShelfFilter._meta.fields == {"code": ["exact"]}
    # The consumer's synonym stays on the class Meta (factory kwargs drop it).
    assert ShelfFilter.Meta.filter_fields == {"code": ["exact"]}


def test_filterset_metaclass_fields_alias_sees_inherited_meta_fields() -> None:
    """``hasattr`` (not ``__dict__``) is the class-Meta alias presence contract.

    A consumer Meta that subclasses another Meta already carrying ``fields``
    skips the alias -- shipped FilterSetMetaclass behavior. The shared
    resolver must not switch the class path to own-attribute checks.
    """

    class BaseMeta:
        model = library_models.Shelf
        fields = {"code": ["exact"]}

    class ShelfFilter(FilterSet):
        class Meta(BaseMeta):
            filter_fields = {"is_private": ["exact"]}

    assert ShelfFilter._meta.fields == {"code": ["exact"]}


def test_filterset_metaclass_does_not_expand_at_class_creation() -> None:
    """Class creation leaves expansion uncached even with a string related target."""

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class BranchFilter(FilterSet):
        shelves = RelatedFilter("ShelfFilter", field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    assert ShelfFilter.__dict__.get("_expanded_filters") is None
    assert BranchFilter.__dict__.get("_expanded_filters") is None


def test_filterset_get_filters_triggers_expansion() -> None:
    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact", "icontains"]}

    BranchFilter = _branch_filter(ShelfFilter)

    filters = BranchFilter.get_filters()
    # Same-class filter plus expanded `<rel>__<child_lookup>` keys.
    assert "name" in filters
    assert "shelves__code" in filters
    assert "shelves__code__icontains" in filters


def test_filterset_get_filters_caches_after_full_resolution() -> None:
    BranchFilter = _branch_filter(_shelf_filter())

    first = BranchFilter.get_filters()
    second = BranchFilter.get_filters()
    # A fresh map per call, as django-filter's; the filters themselves are the cached ones.
    assert first is not second
    assert first == second == BranchFilter.__dict__.get("_expanded_filters")
    # The published table is one object every read shares.
    table = BranchFilter._filter_table()
    assert table is BranchFilter._filter_table()
    assert dict(table) == first


def test_filterset_get_filters_resets_expansion_guard() -> None:
    BranchFilter = _branch_filter(_shelf_filter())

    BranchFilter.get_filters()
    assert BranchFilter._is_expanding_filters is False


def test_filterset_get_filters_does_not_cache_when_string_filterset_remains() -> None:
    class BranchFilter(FilterSet):
        # Reference to a non-existent class - `expand_related_filter` raises.
        bogus = RelatedFilter("DefinitelyDoesNotExistFilter", field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    with pytest.raises(ImportError):
        BranchFilter.get_filters()
    assert BranchFilter.__dict__.get("_expanded_filters") is None


def _desk_ring(
    base: type[FilterSet] = FilterSet,
    disabled: Collection[str] = (),
) -> dict[str, type[FilterSet]]:
    """Three filter sets in one ``RelatedFilter`` cycle: branch -> desk -> shelf -> branch.

    Each target is a factory, so the cycle closes over sets declared later in this scope.
    Every set subclasses ``base``; the declaration of each set named in ``disabled`` is
    ``flat=False``.
    """

    class RingBranchFilter(base):
        desks = RelatedFilter(
            lambda: RingDeskFilter,
            field_name="circulation_desks",
            flat="branch" not in disabled,
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"], "city": ["exact"]}

    class RingDeskFilter(base):
        shelf = RelatedFilter(
            lambda: RingShelfFilter,
            field_name="shelf",
            flat="desk" not in disabled,
        )

        class Meta:
            model = library_models.CirculationDesk
            fields = {"name": ["exact"]}

    class RingShelfFilter(base):
        branch = RelatedFilter(
            lambda: RingBranchFilter,
            field_name="branch",
            flat="shelf" not in disabled,
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

    return {"branch": RingBranchFilter, "desk": RingDeskFilter, "shelf": RingShelfFilter}


# Each set follows the cycle until it reaches a set already on the path, whose
# own filters (its ``RelatedFilter`` head included) end the path there.
_DESK_RING_FILTERS = {
    "branch": {
        "name",
        "city",
        "desks",
        "desks__name",
        "desks__shelf",
        "desks__shelf__code",
        "desks__shelf__topic",
        "desks__shelf__branch",
        "desks__shelf__branch__name",
        "desks__shelf__branch__city",
        "desks__shelf__branch__desks",
    },
    "desk": {
        "name",
        "shelf",
        "shelf__code",
        "shelf__topic",
        "shelf__branch",
        "shelf__branch__name",
        "shelf__branch__city",
        "shelf__branch__desks",
        "shelf__branch__desks__name",
        "shelf__branch__desks__shelf",
    },
    "shelf": {
        "code",
        "topic",
        "branch",
        "branch__name",
        "branch__city",
        "branch__desks",
        "branch__desks__name",
        "branch__desks__shelf",
        "branch__desks__shelf__code",
        "branch__desks__shelf__topic",
        "branch__desks__shelf__branch",
    },
}


@pytest.mark.parametrize("first", sorted(_DESK_RING_FILTERS))
def test_a_related_filter_cycle_expands_each_set_alike_whichever_set_expands_first(
    first: str,
) -> None:
    """Each set of a ``RelatedFilter`` cycle has one surface, whichever set's ``get_filters`` runs first.

    Expanding one member builds the others' expansions while it is still
    expanding; none of them depends on which member that was.
    """
    ring = _desk_ring()
    ring[first].get_filters()

    assert {name: set(fs.get_filters()) for name, fs in ring.items()} == _DESK_RING_FILTERS


@pytest.mark.parametrize("first", sorted(_DESK_RING_FILTERS))
def test_a_related_filter_cycle_finalizes_the_same_private_tables_in_every_registration_order(
    first: str,
) -> None:
    """Finalization leaves each cycle member with the same private flat-key table in every registration order.

    Published GraphQL names are owned by test_filter_publication_api.py.
    """
    ring = _desk_ring()
    models = {
        "branch": library_models.Branch,
        "desk": library_models.CirculationDesk,
        "shelf": library_models.Shelf,
    }
    order = sorted(ring, key=lambda name: name != first)
    for name in order:
        meta = {"model": models[name], "fields": ("id",), "filterset_class": ring[name]}
        type(f"Ring{name.title()}Type", (DjangoType,), {"Meta": type("Meta", (), meta)})
    finalize_django_types()

    assert {name: set(fs.get_filters()) for name, fs in ring.items()} == _DESK_RING_FILTERS


@pytest.mark.parametrize("paused", sorted(_DESK_RING_FILTERS))
def test_a_get_filters_call_reentering_a_set_mid_build_gets_the_surface_the_build_publishes(
    paused: str,
) -> None:
    """A second thread reading a cycle member while its first expansion runs gets the whole surface.

    The reentry guard is class-level, so the second call sees the set mid-build;
    it gets the surface built again, unpublished, never the unexpanded filters.
    """
    inside, release = threading.Event(), threading.Event()
    builders: set[int] = set()
    pausing: list[type[FilterSet]] = []

    class PausingFilterSet(FilterSet):
        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, object]:
            if cls in pausing and threading.get_ident() in builders:
                inside.set()
                assert release.wait(5)
            return super().get_fields()

    ring = _desk_ring(PausingFilterSet)
    pausing.append(ring[paused])
    built: list[set[str]] = []

    def build() -> None:
        builders.add(threading.get_ident())
        built.append(set(ring[paused].get_filters()))

    builder = threading.Thread(target=build)
    builder.start()
    assert inside.wait(5)
    try:
        reentered = set(ring[paused].get_filters())
    finally:
        release.set()
        builder.join(5)

    assert reentered == _DESK_RING_FILTERS[paused]
    assert built == [reentered]


@pytest.mark.parametrize("member", sorted(_DESK_RING_FILTERS))
def test_a_get_filters_call_reentering_a_set_from_its_own_build_gets_the_surface_the_build_publishes(
    member: str,
) -> None:
    """A cycle member's build reading the member again gets the surface the build then publishes.

    ``get_fields`` runs inside the member's own expansion, so its ``get_filters`` call
    meets the member mid-build in the same thread.
    """
    observed: list[set[str]] = []
    reading: list[type[FilterSet]] = []

    class ReadingFilterSet(FilterSet):
        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, object]:
            if cls in reading and cls.__dict__.get(cls._lifecycle.guard):
                reading.remove(cls)
                observed.append(set(cls.get_filters()))
            return super().get_fields()

    ring = _desk_ring(ReadingFilterSet)
    reading.append(ring[member])

    published = set(ring[member].get_filters())

    assert observed == [_DESK_RING_FILTERS[member]]
    assert published == _DESK_RING_FILTERS[member]


@pytest.mark.parametrize("member", sorted(_DESK_RING_FILTERS))
def test_a_construction_inside_a_sets_own_build_copies_the_surface_the_build_publishes(
    member: str,
) -> None:
    """A set constructed while its first build runs copies the whole surface, not its class table.

    The set cannot publish while it builds, so the construction copies the surface the
    re-entering read answers, never the class-creation ``base_filters`` django-filter's
    metaclass stored (the set's own filters and ``RelatedFilter`` heads alone).
    """
    copied: list[set[str]] = []
    class_tables: list[set[str]] = []
    constructing: list[type[FilterSet]] = []

    class ConstructingFilterSet(FilterSet):
        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, object]:
            if cls in constructing and cls.__dict__.get(cls._lifecycle.guard):
                constructing.remove(cls)
                class_tables.append(set(cls.base_filters))
                copied.append(set(cls(data={}).filters))
            return super().get_fields()

    ring = _desk_ring(ConstructingFilterSet)
    constructing.append(ring[member])

    instance = ring[member](data={})

    assert copied == [_DESK_RING_FILTERS[member]]
    assert class_tables != copied
    assert set(instance.filters) == _DESK_RING_FILTERS[member]
    assert set(ring[member].base_filters) == _DESK_RING_FILTERS[member]


@pytest.mark.parametrize("paused", sorted(_DESK_RING_FILTERS))
def test_a_construction_racing_a_sets_first_build_copies_the_surface_the_build_publishes(
    paused: str,
) -> None:
    """A second thread constructing a set while its first build runs copies the whole surface.

    The first thread's construction holds the set mid-build; the second thread's
    construction finds it unpublished and copies the surface its re-entering read
    answers, as the first thread's instance copies the published table.
    """
    inside, release = threading.Event(), threading.Event()
    builders: set[int] = set()
    pausing: list[type[FilterSet]] = []

    class PausingFilterSet(FilterSet):
        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, object]:
            if cls in pausing and threading.get_ident() in builders:
                inside.set()
                assert release.wait(5)
            return super().get_fields()

    ring = _desk_ring(PausingFilterSet)
    pausing.append(ring[paused])
    built: list[set[str]] = []

    def build() -> None:
        builders.add(threading.get_ident())
        built.append(set(ring[paused](data={}).filters))

    builder = threading.Thread(target=build)
    builder.start()
    assert inside.wait(5)
    try:
        assert ring[paused]._expansion_snapshot() is None
        racing = set(ring[paused](data={}).filters)
    finally:
        release.set()
        builder.join(5)

    assert racing == _DESK_RING_FILTERS[paused]
    assert built == [racing]


def test_a_sets_constructions_publish_its_table_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a set's first construction publishes; every later one copies the published table.

    A plain subclass of a set publishes its own table (the parent's is not inherited), at
    its own first construction.
    """
    ring = _desk_ring()

    class PlainBranchFilter(ring["branch"]):
        pass

    publishes: list[type[FilterSet]] = []
    publish = FilterSet._publish_filters.__func__

    def counting_publish(cls: type[FilterSet], expansion: Mapping[str, Filter]) -> None:
        publishes.append(cls)
        publish(cls, expansion)

    monkeypatch.setattr(FilterSet, "_publish_filters", classmethod(counting_publish))

    tables = [set(PlainBranchFilter(data={}).filters) for _ in range(3)]

    assert publishes.count(PlainBranchFilter) == 1
    assert ring["branch"] in publishes
    snapshot = PlainBranchFilter._expansion_snapshot()
    parent_snapshot = ring["branch"]._expansion_snapshot()
    assert snapshot is not None
    assert parent_snapshot is not None
    assert tables == [set(snapshot.filters)] * 3
    # The cycle rule reads class identity: the path back to the parent does not end at the
    # subclass, so it expands one step further than the parent's own table.
    assert set(parent_snapshot.filters) == _DESK_RING_FILTERS["branch"]
    assert set(snapshot.filters) - _DESK_RING_FILTERS["branch"] == {
        "desks__shelf__branch__desks__name",
        "desks__shelf__branch__desks__shelf",
    }


# A two-set cycle with a ``RelatedFilter(None)`` placeholder on one set: the
# placeholder stays a head on its set and on every flat copy of that set.
_PLACEHOLDER_CYCLE_FILTERS = {
    "shelf": {
        "branch": {
            "name",
            "shelves",
            "shelves__code",
            "shelves__books",
            "shelves__branch",
            "shelves__branch__name",
            "shelves__branch__shelves",
        },
        "shelf": {
            "code",
            "books",
            "branch",
            "branch__name",
            "branch__shelves",
            "branch__shelves__code",
            "branch__shelves__books",
            "branch__shelves__branch",
        },
    },
    "branch": {
        "branch": {
            "name",
            "shelves",
            "desks",
            "shelves__code",
            "shelves__branch",
            "shelves__branch__name",
            "shelves__branch__shelves",
            "shelves__branch__desks",
        },
        "shelf": {
            "code",
            "branch",
            "branch__name",
            "branch__shelves",
            "branch__desks",
            "branch__shelves__code",
            "branch__shelves__branch",
        },
    },
}


@pytest.mark.parametrize("first", ["branch", "shelf"])
@pytest.mark.parametrize("owner", sorted(_PLACEHOLDER_CYCLE_FILTERS))
def test_a_related_filter_cycle_through_a_set_with_a_placeholder_declaration_expands_each_set(
    owner: str,
    first: str,
) -> None:
    """A ``RelatedFilter(None)`` placeholder inside a cycle reaches no set and expands nothing.

    The cycle still ends where a path reaches a set already on it, whichever set
    of the cycle declares the placeholder and whichever set expands first.
    """
    branch_attrs: dict[str, object] = {
        "shelves": RelatedFilter(lambda: sets["shelf"], field_name="shelves"),
        "Meta": type("Meta", (), {"model": library_models.Branch, "fields": {"name": ["exact"]}}),
    }
    shelf_attrs: dict[str, object] = {
        "branch": RelatedFilter(lambda: sets["branch"], field_name="branch"),
        "Meta": type("Meta", (), {"model": library_models.Shelf, "fields": {"code": ["exact"]}}),
    }
    if owner == "branch":
        branch_attrs["desks"] = RelatedFilter(None, field_name="circulation_desks")
    else:
        shelf_attrs["books"] = RelatedFilter(None, field_name="books")
    sets: dict[str, type[FilterSet]] = {
        "branch": type("PlaceholderBranchFilter", (FilterSet,), branch_attrs),
        "shelf": type("PlaceholderShelfFilter", (FilterSet,), shelf_attrs),
    }
    sets[first].get_filters()

    assert {name: set(fs.get_filters()) for name, fs in sets.items()} == (
        _PLACEHOLDER_CYCLE_FILTERS[owner]
    )


@pytest.mark.parametrize("relation", ["parent", "children"])
def test_a_self_referential_related_filter_ends_its_path_one_step_after_the_set(
    relation: str,
) -> None:
    """A set whose ``RelatedFilter`` targets the set itself publishes the target's filters once.

    The root is already on the path when its own declaration expands, so the
    target contributes its unexpanded filters, its ``RelatedFilter`` head included,
    and the path ends there.
    """
    self_referential = type(
        "SelfReferentialSpecimenFilter",
        (FilterSet,),
        {
            relation: RelatedFilter(lambda: self_referential, field_name=relation),
            "Meta": type(
                "Meta",
                (),
                {"model": scalar_models.ScalarSpecimen, "fields": {"label": ["exact"]}},
            ),
        },
    )

    assert set(self_referential.get_filters()) == {
        "label",
        relation,
        f"{relation}__label",
        f"{relation}__{relation}",
    }


def test_a_related_filter_target_off_the_path_contributes_its_own_get_filters() -> None:
    """A target whose declarations reach no set on the path copies its own ``get_filters()``.

    The target expands as it does alone, so a filter a consumer ``get_filters``
    override adds is published under the declaring set's relation too.
    """

    class OverridingShelfFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = OrderedDict(super().get_filters())
            filters["extra"] = CharFilter(field_name="topic", lookup_expr="icontains")
            return filters

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class OverriddenTargetBranchFilter(FilterSet):
        shelves = RelatedFilter(OverridingShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    assert set(OverriddenTargetBranchFilter.get_filters()) == {
        "name",
        "shelves",
        "shelves__code",
        "shelves__extra",
    }


def _without_code(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    reshaped = OrderedDict(filters)
    del reshaped["code"]
    return reshaped


def _delete_code_in_place(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    del filters["code"]
    return filters


def _code_as_kode(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    return OrderedDict(("kode" if name == "code" else name, f) for name, f in filters.items())


def _code_over_topic(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    reshaped = OrderedDict(filters)
    reshaped["code"] = CharFilter(field_name="topic", lookup_expr="icontains")
    return reshaped


def _deep_copies(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    return OrderedDict((name, copy.deepcopy(f)) for name, f in filters.items())


def _extra_in_place(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
    filters["extra"] = CharFilter(field_name="topic", lookup_expr="icontains")
    return filters


_Reshape: TypeAlias = Callable[[OrderedDict[str, Filter]], OrderedDict[str, Filter]]


#: Each ``get_filters()`` override over a ``code`` shelf set: what it does to
#: ``super().get_filters()``, the filter and value that then keep shelf ``S1``
#: (``None`` when it leaves none to send), and the key it drops.
_SHELF_OVERRIDES: dict[str, tuple[_Reshape, tuple[str, str] | None, str | None]] = {
    "remove": (_without_code, None, "code"),
    "delete-in-place": (_delete_code_in_place, None, "code"),
    "rename": (_code_as_kode, ("kode", "S1"), "code"),
    "replace": (_code_over_topic, ("code", "alp"), None),
    "deep-copies": (_deep_copies, ("code", "S1"), None),
    "add-in-place": (_extra_in_place, ("extra", "alp"), None),
}


_DROPPING_SHELF_OVERRIDES = [name for name, (_, _, dropped) in _SHELF_OVERRIDES.items() if dropped]


def _overridden_shelf_set(reshape: _Reshape, *, customize: bool) -> type[FilterSet]:
    """A ``code`` shelf set whose ``get_filters()`` returns ``reshape(super().get_filters())``.

    When ``customize`` it also overrides ``__init__``, so a parent projects its
    filters (``ProjectedChildFilter``), each running inside an instance of it.
    """

    class OverriddenShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return reshape(super().get_filters())

    if not customize:
        return OverriddenShelfFilter

    class CustomizedShelfFilter(OverriddenShelfFilter):
        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    return CustomizedShelfFilter


def _shelves_parent(child: type[FilterSet]) -> type[FilterSet]:
    """A branch set expanding ``shelves`` into ``child``."""

    class ShelvesBranchFilter(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return ShelvesBranchFilter


def _seed_two_shelved_branches() -> None:
    """Branch ``"B1"`` holds shelf ``S1`` (topic ``alpha``); ``"B2"`` holds ``S2`` (``beta``)."""
    _register_plain_types(library_models.Shelf, library_models.Branch)
    first = library_models.Branch.objects.create(name="B1")
    second = library_models.Branch.objects.create(name="B2")
    library_models.Shelf.objects.create(branch=first, code="S1", topic="alpha")
    library_models.Shelf.objects.create(branch=second, code="S2", topic="beta")


@pytest.mark.django_db
@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
@pytest.mark.parametrize("shape", _DROPPING_SHELF_OVERRIDES)
def test_a_key_a_get_filters_override_drops_is_absent_everywhere(
    shape: str,
    *,
    customize: bool,
) -> None:
    """A key the override removes or renames is no filter of the set, its parent or an instance.

    Every call returns the same table, an override deleting from what
    ``super().get_filters()`` returned included.
    """
    reshape, _probe, dropped = _SHELF_OVERRIDES[shape]
    assert dropped is not None
    child = _overridden_shelf_set(reshape, customize=customize)
    parent = _shelves_parent(child)
    flat = f"shelves__{dropped}"

    assert flat not in parent._filter_table()
    assert flat not in filter_lookup_table(parent).by_input_attr
    assert dropped not in child._filter_table()
    assert dropped not in child.base_filters
    assert dropped not in filter_lookup_table(child).by_input_attr
    assert list(child.get_filters()) == list(child.get_filters()) == list(child._filter_table())
    assert dropped not in child(queryset=library_models.Shelf.objects.none()).filters


@pytest.mark.django_db
@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
@pytest.mark.parametrize("shape", ["rename", "replace", "add-in-place"])
def test_a_directly_constructed_set_runs_the_filters_its_override_published(
    shape: str,
    *,
    customize: bool,
) -> None:
    """``Set(data, queryset).qs``, django-filter's own use, filters by the published table."""
    reshape, probe, _dropped = _SHELF_OVERRIDES[shape]
    assert probe is not None
    key, value = probe
    _seed_two_shelved_branches()
    child = _overridden_shelf_set(reshape, customize=customize)
    _ = _shelves_parent(child)._filter_table()

    filtered = child({key: value}, queryset=library_models.Shelf.objects.all()).qs
    assert sorted(filtered.values_list("code", flat=True)) == ["S1"]


@pytest.mark.parametrize("spelling", ["standalone", "flat", "nested"])
@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
def test_a_published_filter_read_does_not_repeat_the_consumer_override(
    spelling: str,
    *,
    customize: bool,
) -> None:
    """Publishing invokes the child override twice; each consumer path then reuses its published table.

    Callback counts are private. Runtime copied-filter payloads are owned by
    `examples/fakeshop/test_query/test_library_api.py::test_a_published_filter_override_runs_through_every_wire_spelling`.
    """
    calls: list[str] = []

    def counted(filters: OrderedDict[str, Filter]) -> OrderedDict[str, Filter]:
        calls.append("get_filters")
        return _deep_copies(filters)

    _register_plain_types(library_models.Shelf, library_models.Branch)
    child = _overridden_shelf_set(counted, customize=customize)
    parent = _shelves_parent(child)
    calls.clear()

    _ = parent._filter_table()
    assert calls == ["get_filters", "get_filters"]
    calls.clear()
    selected, criteria = {
        "standalone": (child, {"code": "S1"}),
        "flat": (parent, {"shelves__code": "S1"}),
        "nested": (parent, {"shelves": {"some": {"code": "S1"}}}),
    }[spelling]
    model = selected._meta.model
    assert model is not None
    selected.apply_sync(criteria, model._default_manager.all(), _make_info())
    assert calls == []


def _shelf_branch_cycle(reshape: _Reshape, *, customize: bool) -> tuple[type[FilterSet], ...]:
    """A shelf set (overriding ``get_filters()``) and a branch set expanding each other.

    Returns ``(shelf set, branch set)``; the branch's ``shelves`` resolves to the
    shelf set, its ``__init__`` overridden when ``customize``.
    """
    resolved: dict[str, type[FilterSet]] = {}

    class CycleBranchFilter(FilterSet):
        shelves = RelatedFilter(lambda: resolved["shelf"], field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class CycleShelfFilter(FilterSet):
        branch = RelatedFilter(CycleBranchFilter, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return reshape(super().get_filters())

    shelf: type[FilterSet] = CycleShelfFilter
    if customize:

        class CustomizedCycleShelfFilter(CycleShelfFilter):
            def __init__(
                self,
                data: QueryDict | dict[str, object] | None = None,
                queryset: QuerySet[django_models.Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        shelf = CustomizedCycleShelfFilter
    resolved["shelf"] = shelf
    return shelf, CycleBranchFilter


@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
@pytest.mark.parametrize(
    ("shape", "membership"),
    [
        pytest.param(
            "remove",
            {("branch", "shelves__code"): False, ("shelf", "branch__shelves__code"): False},
            id="remove",
        ),
        pytest.param(
            "rename",
            {
                ("branch", "shelves__code"): False,
                ("shelf", "branch__shelves__code"): False,
                ("shelf", "branch__shelves__kode"): True,
            },
            id="rename",
        ),
        pytest.param(
            "add-in-place",
            {("shelf", "branch__shelves__extra"): True},
            id="add-in-place",
        ),
    ],
)
def test_a_cycle_member_override_contributes_only_its_private_published_keys(
    shape: str,
    membership: dict[tuple[str, str], bool],
    *,
    customize: bool,
) -> None:
    """Every lap of a cycle retains the override's private keys and omits any key it removed.

    Native cyclic rename/add predicates live in test_filter_publication_api.py.
    """
    reshape, _probe, _dropped = _SHELF_OVERRIDES[shape]
    shelf, branch = _shelf_branch_cycle(reshape, customize=customize)

    tables = {"shelf": shelf._filter_table(), "branch": branch._filter_table()}
    assert {(owner, key): key in tables[owner] for owner, key in membership} == membership


def test_a_cycle_of_projected_copies_publishes_each_set_once_and_reexpands_it_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Around a cycle of projected copies each set publishes once and re-expands at most once.

    Every set overrides ``__init__``, so every flat copy is a ``ProjectedChildFilter``
    whose form field reads its child set's table: a set's copy keys read the next set's
    table around the ring and back to its own, each one published already.
    """

    class InitFilterSet(FilterSet):
        @override
        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    ring = _desk_ring(InitFilterSet)
    publishes: list[type[FilterSet]] = []
    root_expansions: list[type[FilterSet]] = []
    publish = FilterSet._publish_filters.__func__
    expand_along = FilterSet._expand_along.__func__

    def counting_publish(cls: type[FilterSet], expansion: Mapping[str, Filter]) -> None:
        publishes.append(cls)
        publish(cls, expansion)

    def counting_expand_along(
        cls: type[FilterSet],
        path: tuple[type[FilterSet], ...],
        scope: object,
    ) -> object:
        if path == (cls,):
            root_expansions.append(cls)
        return object_result(expand_along, cls, path, scope)

    monkeypatch.setattr(FilterSet, "_publish_filters", classmethod(counting_publish))
    monkeypatch.setattr(FilterSet, "_expand_along", classmethod(counting_expand_along))

    table = ring["branch"]._filter_table()

    assert isinstance(table["desks__shelf__code"], ProjectedChildFilter)
    assert set(table) == _DESK_RING_FILTERS["branch"]
    assert {name: _snapshot(member).copy_keys for name, member in ring.items()} == {
        name: {key: {key} for key in keys if "__" in key}
        for name, keys in _DESK_RING_FILTERS.items()
    }
    assert {member: publishes.count(member) for member in ring.values()} == dict.fromkeys(
        ring.values(),
        1,
    )
    # Its build, and every read re-entering it.
    assert [member for member in ring.values() if root_expansions.count(member) > 2] == []


def test_a_set_read_while_it_builds_answers_its_unpublished_get_filters() -> None:
    """A captured-branch check re-entering the set being built reads its ``get_filters()``.

    ``ReachingShelfFilter`` declares ``branch`` beside ``branch__shelves__books``, so
    its build checks whether ``branch``'s target reaches ``shelves__books``; that walk
    returns to ``ReachingShelfFilter`` through ``LoopBranchFilter.shelves`` while it is
    still building, where its filters (its override's ``extra`` included) answer
    unpublished. No path it reaches starts with ``books``, so the set publishes.
    """
    reads_while_building: list[bool] = []
    resolved: dict[str, type[FilterSet]] = {}

    class BooksTitleFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class LoopBranchFilter(FilterSet):
        shelves = RelatedFilter(lambda: resolved["shelf"], field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class ReachingShelfFilter(FilterSet):
        branch = RelatedFilter(LoopBranchFilter, field_name="branch")
        branch_books = RelatedFilter(BooksTitleFilter, field_name="branch__shelves__books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            reads_while_building.append(bool(cls.__dict__.get("_is_expanding_filters")))
            return _extra_in_place(super().get_filters())

    resolved["shelf"] = ReachingShelfFilter
    reads_while_building.clear()

    table = ReachingShelfFilter._filter_table()

    assert True in reads_while_building
    assert ReachingShelfFilter._expansion_snapshot() is not None
    assert {"code", "extra", "branch__shelves__extra"} <= set(table)


@pytest.mark.parametrize("target", ["apps.library.filters.ShelfFilter", "ShelfFilter"])
@pytest.mark.parametrize(
    ("overridden", "expected"),
    [
        pytest.param(False, ["name", "later"], id="plain"),
        pytest.param(True, ["name", "later", "extra"], id="overridden"),
    ],
)
def test_a_set_that_cannot_publish_answers_its_get_filters_on_every_read(
    target: str,
    *,
    overridden: bool,
    expected: list[str],
) -> None:
    """A model-less set whose ``RelatedFilter`` target is still a lazy string never publishes.

    Its expansion never resolves the target, so no read caches it; the set's table is
    its ``get_filters()`` result, a ``get_filters()`` override's ``extra`` included,
    read after read, and a construction copies that table and publishes nothing.
    """

    class UnpublishableFilter(FilterSet):
        name = CharFilter(field_name="name")
        later = RelatedFilter(target, field_name="later")

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            return _extra_in_place(filters) if overridden else filters

    assert list(UnpublishableFilter._filter_table()) == expected
    instance = UnpublishableFilter(data={}, queryset=library_models.Branch.objects.all())
    assert list(instance.filters) == expected
    assert list(UnpublishableFilter._filter_table()) == expected
    assert UnpublishableFilter._expansion_snapshot() is None


@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
def test_a_flat_copy_under_a_parents_own_generated_key_is_deferred(
    *,
    customize: bool,
) -> None:
    """The expansion snapshot defers a required copy even over a generated parent key.

    The live publication tests exercise the request verdicts. This row retains the private
    publication-table ownership verdict.
    """

    class RequiredCodeShelfFilter(FilterSet):
        code = CharFilter(field_name="code", required=True)

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    child: type[FilterSet] = RequiredCodeShelfFilter
    if customize:

        class CustomizedRequiredCodeShelfFilter(RequiredCodeShelfFilter):
            def __init__(
                self,
                data: QueryDict | dict[str, object] | None = None,
                queryset: QuerySet[django_models.Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = CustomizedRequiredCodeShelfFilter

    class CollidingBranchFilter(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"], "shelves__code": ["exact"]}

    _ = CollidingBranchFilter._filter_table()
    snapshot = CollidingBranchFilter._expansion_snapshot()
    assert snapshot is not None
    assert "shelves__code" in snapshot.deferred_copies


@pytest.mark.django_db
def test_a_filter_a_get_filters_override_adds_is_gated_on_its_name_and_its_field_name() -> None:
    """An added filter no class body declares fires ``check_<its name>`` and ``check_<field_name>``.

    ``extra`` filters ``topic``, so supplying it fires ``check_extra_permission``, the gate
    the same filter declared fires, and ``check_topic_permission``, a generated one's.
    """
    _register_plain_types(library_models.Shelf)

    class GatedOverriddenShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return _extra_in_place(super().get_filters())

        check_extra_permission = _gate("Shelf.extra")
        check_topic_permission = _gate("Shelf.topic")

    root = library_models.Shelf.objects.all()
    assert _fired_gates(GatedOverriddenShelfFilter, {"extra": "alp"}, root) == {
        "Shelf.extra",
        "Shelf.topic",
    }


def _flat_limit_message(
    root: type[FilterSet],
    crossing: str,
    trail: str,
    limit: int,
) -> str:
    """The ``ConfigurationError`` a set's expansion raises past ``MAX_FLAT_FILTERS``."""
    return (
        f"FilterSet {root.__qualname__}: its RelatedFilter expansion publishes more than "
        f"{limit} flat filters, crossed expanding {crossing} along {trail}. Mark "
        f"{crossing.rsplit('.', 1)[0]}'s RelatedFilter declarations flat=False, or raise "
        "DJANGO_STRAWBERRY_FRAMEWORK['MAX_FLAT_FILTERS']; a target behind a flat=False "
        "declaration still builds on its own."
    )


def _build_failure(filterset: type[FilterSet]) -> tuple[type[BaseException], str]:
    """The exception class and message ``filterset``'s build raises."""
    with pytest.raises(ConfigurationError) as excinfo:
        filterset.get_filters()
    return excinfo.type, str(excinfo.value)


@pytest.mark.parametrize("hide_flat_filters", [False, True])
def test_a_set_whose_expansion_reaches_max_flat_filters_builds(*, hide_flat_filters: bool) -> None:
    """A set publishes up to ``MAX_FLAT_FILTERS`` flat filters, under ``HIDE_FLAT_FILTERS`` too.

    Every ring set publishes eight flat filters, so a limit of eight builds the whole ring;
    ``test_a_set_whose_expansion_passes_max_flat_filters_fails_its_build`` holds one past it.
    """
    ring = _desk_ring()
    with override_settings(
        DJANGO_STRAWBERRY_FRAMEWORK={
            "MAX_FLAT_FILTERS": 8,
            "HIDE_FLAT_FILTERS": hide_flat_filters,
        },
    ):
        surfaces = {name: set(fs.get_filters()) for name, fs in ring.items()}
    assert surfaces == _DESK_RING_FILTERS


@pytest.mark.parametrize("hide_flat_filters", [False, True])
@pytest.mark.parametrize(
    ("limit", "crossing"),
    [
        (7, ("branch", "desks", ("branch",))),
        (5, ("desk", "shelf", ("branch", "desk"))),
    ],
    ids=["one-past-at-the-root", "past-on-an-inner-path"],
)
def test_a_set_whose_expansion_passes_max_flat_filters_fails_its_build(
    limit: int,
    crossing: tuple[str, str, tuple[str, ...]],
    *,
    hide_flat_filters: bool,
) -> None:
    """A set whose expansion publishes one flat filter past ``MAX_FLAT_FILTERS`` fails its build.

    Every ring set publishes eight flat filters. Past the limit, the walk stops at
    the first path whose flat filters pass it: a path's filters are copied onto
    every set before it, so an inner path past the limit names the root, the
    declaration being expanded and the path. ``HIDE_FLAT_FILTERS`` hides the flat
    fields from the schema only, so the limit holds under it too.
    """
    ring = _desk_ring()
    owner, declaration, path = crossing
    with (
        override_settings(
            DJANGO_STRAWBERRY_FRAMEWORK={
                "MAX_FLAT_FILTERS": limit,
                "HIDE_FLAT_FILTERS": hide_flat_filters,
            },
        ),
        pytest.raises(ConfigurationError) as excinfo,
    ):
        ring["branch"].get_filters()

    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == _flat_limit_message(
        ring["branch"],
        f"{ring[owner].__qualname__}.{declaration}",
        " -> ".join(ring[name].__qualname__ for name in path),
        limit,
    )
    # A failed build publishes nothing; the set builds once the limit admits it.
    assert ring["branch"].__dict__.get("_expanded_filters") is None
    assert set(ring["branch"].get_filters()) == _DESK_RING_FILTERS["branch"]


# Each ring with one set's declaration ``flat=False``: the path stops at that
# declaration, whose head stays the set's own filter.
_DESK_RING_DISABLED_FILTERS = {
    "branch": {
        "branch": {"name", "city", "desks"},
        "desk": {
            "name",
            "shelf",
            "shelf__code",
            "shelf__topic",
            "shelf__branch",
            "shelf__branch__name",
            "shelf__branch__city",
            "shelf__branch__desks",
        },
        "shelf": {
            "code",
            "topic",
            "branch",
            "branch__name",
            "branch__city",
            "branch__desks",
        },
    },
    "desk": {
        "branch": {
            "name",
            "city",
            "desks",
            "desks__name",
            "desks__shelf",
        },
        "desk": {"name", "shelf"},
        "shelf": {
            "code",
            "topic",
            "branch",
            "branch__name",
            "branch__city",
            "branch__desks",
            "branch__desks__name",
            "branch__desks__shelf",
        },
    },
    "shelf": {
        "branch": {
            "name",
            "city",
            "desks",
            "desks__name",
            "desks__shelf",
            "desks__shelf__code",
            "desks__shelf__topic",
            "desks__shelf__branch",
        },
        "desk": {
            "name",
            "shelf",
            "shelf__code",
            "shelf__topic",
            "shelf__branch",
        },
        "shelf": {"code", "topic", "branch"},
    },
}


@pytest.mark.parametrize("first", ["branch", "desk", "shelf"])
@pytest.mark.parametrize("disabled", sorted(_DESK_RING_DISABLED_FILTERS))
def test_a_flat_false_ring_edge_copies_nothing_whichever_set_expands_first(
    disabled: str,
    first: str,
) -> None:
    """A ``flat=False`` declaration cuts every path through it; each surface is order-free."""
    ring = _desk_ring(disabled=(disabled,))
    ring[first].get_filters()

    assert {name: set(fs.get_filters()) for name, fs in ring.items()} == (
        _DESK_RING_DISABLED_FILTERS[disabled]
    )


@pytest.mark.parametrize("first", ["branch", "desk", "shelf"])
@pytest.mark.parametrize("disabled", ["desk", "shelf"])
def test_flat_false_brings_a_ring_past_max_flat_filters_under_it(
    disabled: str,
    first: str,
) -> None:
    """At ``MAX_FLAT_FILTERS = 5`` the ring is refused; one disabled edge admits every set."""
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 5}):
        with pytest.raises(ConfigurationError):
            _desk_ring()[first].get_filters()
        ring = _desk_ring(disabled=(disabled,))
        ring[first].get_filters()
        surfaces = {name: set(fs.get_filters()) for name, fs in ring.items()}

    assert surfaces == _DESK_RING_DISABLED_FILTERS[disabled]


@pytest.mark.parametrize("first", ["branch", "desk", "shelf"])
def test_a_retained_target_behind_flat_false_is_capped_on_its_own(first: str) -> None:
    """A target behind a disabled declaration still builds, and is capped, on its own.

    With the branch's only declaration ``flat=False`` the branch copies nothing,
    yet the desk it retains publishes six flat filters: past ``MAX_FLAT_FILTERS =
    5``, every set's build fails naming the desk as root, whichever set builds
    first, and nothing is published until the limit admits it.
    """
    ring = _desk_ring(disabled=("branch",))
    message = _flat_limit_message(
        ring["desk"],
        f"{ring['desk'].__qualname__}.shelf",
        ring["desk"].__qualname__,
        5,
    )
    order = [first, *(name for name in ring if name != first)]
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 5}):
        failures = {name: _build_failure(ring[name]) for name in order}
    assert failures == dict.fromkeys(order, (ConfigurationError, message))
    assert {name: fs.__dict__.get("_expanded_filters") for name, fs in ring.items()} == (
        dict.fromkeys(ring)
    )
    assert {name: set(fs.get_filters()) for name, fs in ring.items()} == (
        _DESK_RING_DISABLED_FILTERS["branch"]
    )


def _code_topic_shelf_filter() -> type[FilterSet]:
    class CapShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

    return CapShelfFilter


def _replacing_branch_filter() -> type[FilterSet]:
    """A branch set declaring its own ``shelves__code`` beside a ``shelves`` copying it."""
    shelf = _code_topic_shelf_filter()

    class ReplacingBranchFilter(FilterSet):
        shelves = RelatedFilter(shelf, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"], "shelves__code": ["exact"]}

    return ReplacingBranchFilter


def test_a_copy_replacing_an_own_key_adds_nothing_to_max_flat_filters() -> None:
    """The budget is net key growth: a copy taking an own key's name adds none.

    The branch's own ``shelves__code`` is replaced by the copy; only
    ``shelves__topic`` is new, so one flat filter is admitted at a limit of one.
    """
    replacing = _replacing_branch_filter()
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 1}):
        surface = set(replacing.get_filters())
    assert surface == {
        "name",
        "shelves__code",
        "shelves",
        "shelves__topic",
    }


def test_a_copy_replacing_an_own_key_counts_its_new_key_against_max_flat_filters() -> None:
    """The copy's one new key, ``shelves__topic``, fails the build at a limit of zero."""
    replacing = _replacing_branch_filter()
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 0}):
        failure = _build_failure(replacing)
    name = replacing.__qualname__
    assert failure == (
        ConfigurationError,
        _flat_limit_message(replacing, f"{name}.shelves", name, 0),
    )


def _head_branch_filter() -> type[FilterSet]:
    """A branch copying a shelf's ``code`` and its ``flat=False`` ``books`` head."""

    class HeadBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class HeadShelfFilter(FilterSet):
        books = RelatedFilter(HeadBookFilter, field_name="books", flat=False)

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class HeadBranchFilter(FilterSet):
        shelves = RelatedFilter(HeadShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return HeadBranchFilter


def test_a_copied_related_filter_head_is_published_within_max_flat_filters() -> None:
    """At a limit of two the branch publishes ``shelves__code`` and the copied head ``shelves__books``."""
    head_branch = _head_branch_filter()
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 2}):
        surface = set(head_branch.get_filters())
    assert surface == {
        "name",
        "shelves",
        "shelves__code",
        "shelves__books",
    }


def test_a_copied_related_filter_head_counts_toward_max_flat_filters() -> None:
    """A copied ``RelatedFilter`` head is a flat filter: it counts, though no GraphQL field names it.

    The shelf's ``books`` is ``flat=False``, so the branch copies ``shelves__code``
    and the head ``shelves__books``: two flat filters, one past a limit of one.
    """
    head_branch = _head_branch_filter()
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 1}):
        failure = _build_failure(head_branch)
    name = head_branch.__qualname__
    assert failure == (
        ConfigurationError,
        _flat_limit_message(head_branch, f"{name}.shelves", name, 1),
    )


def _fan_branch_filter(*, desks_flat: bool) -> type[FilterSet]:
    """A branch fanning out to ``shelves`` (two flat filters) and ``desks`` (one, unless disabled)."""
    shelf = _code_topic_shelf_filter()

    class FanDeskFilter(FilterSet):
        class Meta:
            model = library_models.CirculationDesk
            fields = {"name": ["exact"]}

    class FanBranchFilter(FilterSet):
        shelves = RelatedFilter(shelf, field_name="shelves")
        desks = RelatedFilter(FanDeskFilter, field_name="circulation_desks", flat=desks_flat)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return FanBranchFilter


_FAN_SURFACE = {
    "name",
    "shelves",
    "desks",
    "shelves__code",
    "shelves__topic",
}


@pytest.mark.parametrize(
    ("limit", "desks_flat", "expected"),
    [
        pytest.param(3, True, {*_FAN_SURFACE, "desks__name"}, id="3-True"),
        pytest.param(2, False, _FAN_SURFACE, id="2-False"),
    ],
)
def test_an_acyclic_fan_out_within_max_flat_filters_publishes_every_flat_declaration(
    *,
    limit: int,
    desks_flat: bool,
    expected: set[str],
) -> None:
    """Sibling declarations share one set's budget; disabling one brings the fan-out under it."""
    fan_branch = _fan_branch_filter(desks_flat=desks_flat)
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": limit}):
        surface = set(fan_branch.get_filters())
    assert surface == expected


def test_an_acyclic_fan_out_is_capped_across_its_declarations() -> None:
    """Three flat filters across two sibling declarations fail a limit of two at the second."""
    fan_branch = _fan_branch_filter(desks_flat=True)
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 2}):
        failure = _build_failure(fan_branch)
    name = fan_branch.__qualname__
    assert failure == (
        ConfigurationError,
        _flat_limit_message(fan_branch, f"{name}.desks", name, 2),
    )


def test_a_get_filters_override_adding_keys_on_the_set_itself_is_outside_max_flat_filters() -> (
    None
):
    """The count is taken before a ``get_filters()`` override runs, so its own additions pass ``0``."""

    class OverrideShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["first_extra"] = CharFilter(field_name="topic")
            filters["second_extra"] = CharFilter(field_name="topic", lookup_expr="icontains")
            return filters

    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 0}):
        assert list(OverrideShelfFilter.get_filters()) == ["code", "first_extra", "second_extra"]


def test_max_flat_filters_zero_admits_a_set_that_publishes_no_flat_filter() -> None:
    """``MAX_FLAT_FILTERS = 0`` refuses any flat copy and admits a set with none."""

    class LoneShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": 0}):
        assert list(LoneShelfFilter.get_filters()) == ["code"]


@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        (True, "bool True"),
        (False, "bool False"),
        (-1, "int -1"),
        (-10_000, "int -10000"),
        (1.5, "float 1.5"),
        ("10", "str '10'"),
        (None, "NoneType None"),
    ],
    ids=[
        "true",
        "false",
        "negative",
        "large-negative",
        "float",
        "str",
        "none",
    ],
)
def test_max_flat_filters_must_be_a_non_negative_int(value: object, rendered: str) -> None:
    """A ``bool``, a negative or a non-``int`` ``MAX_FLAT_FILTERS`` fails the build, naming the key.

    There is no spelling that disables the limit: ``None`` is refused like any
    other non-``int``.
    """
    ring = _desk_ring()
    with (
        override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"MAX_FLAT_FILTERS": value}),
        pytest.raises(ConfigurationError) as excinfo,
    ):
        ring["branch"].get_filters()

    assert str(excinfo.value) == (
        f"DJANGO_STRAWBERRY_FRAMEWORK['MAX_FLAT_FILTERS'] must be a non-negative int; "
        f"got {rendered}."
    )


def _dense_library_filtersets(disabled: Collection[str] = ()) -> dict[str, type[FilterSet]]:
    """Six library filter sets, each declaring a ``RelatedFilter`` over every relation between them.

    Several cycles share sets (``shelf`` <-> ``desk``, ``branch`` -> ``shelf`` and
    ``branch`` -> ``desk``), so one set is reached along many paths through the same
    sets in different orders. Each ``set.attribute`` named in ``disabled`` is
    declared ``flat=False``.
    """

    class DenseBranchFilter(FilterSet):
        shelves = RelatedFilter(
            lambda: DenseShelfFilter,
            field_name="shelves",
            flat="branch.shelves" not in disabled,
        )
        desks = RelatedFilter(
            lambda: DenseDeskFilter,
            field_name="circulation_desks",
            flat="branch.desks" not in disabled,
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class DenseShelfFilter(FilterSet):
        branch = RelatedFilter(
            lambda: DenseBranchFilter,
            field_name="branch",
            flat="shelf.branch" not in disabled,
        )
        books = RelatedFilter(
            lambda: DenseBookFilter,
            field_name="books",
            flat="shelf.books" not in disabled,
        )
        desk = RelatedFilter(
            lambda: DenseDeskFilter,
            field_name="circulation_desk",
            flat="shelf.desk" not in disabled,
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class DenseDeskFilter(FilterSet):
        branch = RelatedFilter(
            lambda: DenseBranchFilter,
            field_name="branch",
            flat="desk.branch" not in disabled,
        )
        shelf = RelatedFilter(
            lambda: DenseShelfFilter,
            field_name="shelf",
            flat="desk.shelf" not in disabled,
        )

        class Meta:
            model = library_models.CirculationDesk
            fields = {"name": ["exact"]}

    class DenseBookFilter(FilterSet):
        shelf = RelatedFilter(
            lambda: DenseShelfFilter,
            field_name="shelf",
            flat="book.shelf" not in disabled,
        )
        loans = RelatedFilter(
            lambda: DenseLoanFilter,
            field_name="loans",
            flat="book.loans" not in disabled,
        )

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class DenseLoanFilter(FilterSet):
        book = RelatedFilter(
            lambda: DenseBookFilter,
            field_name="book",
            flat="loan.book" not in disabled,
        )
        patron = RelatedFilter(
            lambda: DensePatronFilter,
            field_name="patron",
            flat="loan.patron" not in disabled,
        )

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class DensePatronFilter(FilterSet):
        loans = RelatedFilter(
            lambda: DenseLoanFilter,
            field_name="loans",
            flat="patron.loans" not in disabled,
        )

        class Meta:
            model = library_models.Patron
            fields = {"email": ["exact"]}

    return {
        "branch": DenseBranchFilter,
        "shelf": DenseShelfFilter,
        "desk": DenseDeskFilter,
        "book": DenseBookFilter,
        "loan": DenseLoanFilter,
        "patron": DensePatronFilter,
    }


def _path_walk(filterset: type[FilterSet], path: tuple[type[FilterSet], ...] = ()) -> list[str]:
    """The flat surface by the cycle rule alone, walking every path afresh.

    Each declaration copies its target's names along the path; a target already on
    the path contributes its own names unexpanded, and a ``flat=False`` declaration
    copies nothing. A name copied twice keeps its first position, as ``dict.update``
    does.
    """
    path = (*path, filterset)
    names = dict.fromkeys(super(FilterSet, filterset).get_filters())
    declarations = class_namespace(filterset)["related_filters"]
    assert is_dict(declarations)
    for declaration_name, declaration in declarations.items():
        assert isinstance(declaration, RelatedFilter)
        if not declaration.flat:
            continue
        target = declaration.filterset
        assert target is not None
        child = (
            list(super(FilterSet, target).get_filters())
            if any(visited is target for visited in path)
            else _path_walk(target, path)
        )
        names.update(dict.fromkeys(f"{declaration_name}__{name}" for name in child))
    return list(names)


@pytest.mark.parametrize(
    "first",
    [
        "branch",
        "shelf",
        "desk",
        "book",
        "loan",
        "patron",
    ],
)
def test_a_dense_related_filter_graph_publishes_the_fresh_path_walk_whichever_set_builds_first(
    first: str,
) -> None:
    """Every set's surface, in order, is the walk that expands every path afresh.

    One build keeps each inner path's expansion by the set and the sets on its
    path and serves it to every other path through the same sets; the published
    surface is the one a walk recomputing every path yields, whichever set builds
    first.
    """
    dense = _dense_library_filtersets()
    _ = dense[first].get_filters()

    surfaces = {name: list(fs.get_filters()) for name, fs in dense.items()}
    expected = {name: _path_walk(fs) for name, fs in dense.items()}
    assert surfaces == expected
    assert {name: len(names) for name, names in surfaces.items()} == {
        "branch": 72,
        "shelf": 56,
        "desk": 72,
        "book": 55,
        "loan": 55,
        "patron": 54,
    }


# Every edge back toward the branch end of the graph, disabled.
_DENSE_REVERSE_EDGES = (
    "shelf.branch",
    "desk.branch",
    "desk.shelf",
    "book.shelf",
    "loan.book",
)


@pytest.mark.parametrize(
    "first",
    [
        "branch",
        "shelf",
        "desk",
        "book",
        "loan",
        "patron",
    ],
)
def test_a_dense_graph_with_flat_false_reverse_edges_publishes_the_fresh_path_walk(
    first: str,
) -> None:
    """With the reverse edges ``flat=False``, every surface is still the fresh path walk.

    The walk copies nothing through a disabled declaration; whichever set builds
    first, each set publishes what that walk yields.
    """
    dense = _dense_library_filtersets(_DENSE_REVERSE_EDGES)
    _ = dense[first].get_filters()

    surfaces = {name: list(fs.get_filters()) for name, fs in dense.items()}
    assert surfaces == {name: _path_walk(fs) for name, fs in dense.items()}
    assert not any(name.startswith("branch__") for name in surfaces["shelf"])
    assert not any(name.startswith("shelf__") for name in surfaces["desk"])


@pytest.mark.parametrize("first", ["parent", "subclass"])
def test_a_dense_subclass_entry_publishes_its_own_path_walk(first: str) -> None:
    """A subclass of a dense set walks its own path, the extra lap through its parent included."""
    dense = _dense_library_filtersets(("desk.branch",))

    class SubShelfFilter(dense["shelf"]):
        pass

    if first == "subclass":
        _ = SubShelfFilter.get_filters()
    assert list(SubShelfFilter.get_filters()) == _path_walk(SubShelfFilter)
    assert list(dense["shelf"].get_filters()) == _path_walk(dense["shelf"])


def _shelf_book_pair(disabled: str) -> tuple[type[FilterSet], type[FilterSet]]:
    """A two-set ``RelatedFilter`` cycle, shelf <-> book; ``disabled`` names the ``flat=False`` edge."""

    class PairShelfFilter(FilterSet):
        books = RelatedFilter(
            lambda: PairBookFilter,
            field_name="books",
            flat=disabled != "shelf.books",
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class PairBookFilter(FilterSet):
        shelf = RelatedFilter(PairShelfFilter, field_name="shelf", flat=disabled != "book.shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    return PairShelfFilter, PairBookFilter


@pytest.mark.parametrize(
    ("disabled", "parent", "extra"),
    [
        (
            "none",
            {
                "code",
                "books",
                "books__title",
                "books__shelf",
                "books__shelf__code",
                "books__shelf__books",
            },
            {"books__shelf__books__title", "books__shelf__books__shelf"},
        ),
        (
            "book.shelf",
            {
                "code",
                "books",
                "books__title",
                "books__shelf",
            },
            set[str](),
        ),
        ("shelf.books", {"code", "books"}, set[str]()),
    ],
)
def test_a_subclass_entry_takes_an_extra_lap_unless_a_flat_false_edge_cuts_it(
    disabled: str,
    parent: set[str],
    extra: set[str],
) -> None:
    """A subclass entering a cycle laps once more through its parent; a disabled lap edge cuts it.

    The subclass is not on the path when the walk reaches its parent, so the
    parent expands once more under it. With either edge of the cycle
    ``flat=False`` the lap copies nothing.
    """
    shelf, _book = _shelf_book_pair(disabled)

    class SubPairShelfFilter(shelf):
        pass

    assert set(shelf.get_filters()) == parent
    assert set(SubPairShelfFilter.get_filters()) == parent | extra


@pytest.mark.parametrize(
    ("books_flat", "expected"),
    [
        (
            True,
            {
                "name",
                "shelves",
                "shelves__code",
                "shelves__books__title",
                "shelves__books",
                "shelves__books__title__icontains",
            },
        ),
        (
            False,
            {
                "name",
                "shelves",
                "shelves__code",
                "shelves__books__title",
                "shelves__books",
            },
        ),
    ],
)
def test_an_own_traversal_across_a_flat_false_declaration_is_still_copied(
    *,
    books_flat: bool,
    expected: set[str],
) -> None:
    """A target's own ``Meta.fields`` traversal across its disabled declaration still reaches the parent."""

    class TraversalBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact", "icontains"]}

    class TraversalShelfFilter(FilterSet):
        books = RelatedFilter(TraversalBookFilter, field_name="books", flat=books_flat)

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"], "books__title": ["exact"]}

    class TraversalBranchFilter(FilterSet):
        shelves = RelatedFilter(TraversalShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    assert set(TraversalBranchFilter.get_filters()) == expected


_FS = TypeVar("_FS", bound=FilterSet)


def _pipeline_instance(
    filterset_class: type[_FS],
    *,
    data: Mapping[str, object] | None = None,
    queryset: QuerySet[django_models.Model] | None = None,
    request: HttpRequest | None = None,
    prefix: str | None = None,
) -> _FS:
    """Construct ``filterset_class`` as the package's request pipeline does, deferring flat copies."""
    return sets_module._pipeline_built(
        filterset_class,
        data=data,
        queryset=queryset,
        request=request,
        prefix=prefix,
    )


def _seed_desk_ring_rows() -> dict[str, int]:
    """Three branches, each with one shelf and one desk on it; returns the branch pks by name."""
    north = library_models.Branch.objects.create(name="North", city="Oslo")
    south = library_models.Branch.objects.create(name="South", city="Rome")
    east = library_models.Branch.objects.create(name="East", city="Kyiv")
    north_shelf = library_models.Shelf.objects.create(branch=north, code="N-1", topic="maps")
    south_shelf = library_models.Shelf.objects.create(branch=south, code="S-1", topic="law")
    east_shelf = library_models.Shelf.objects.create(branch=east, code="E-1", topic="art")
    library_models.CirculationDesk.objects.create(branch=north, shelf=north_shelf, name="Front")
    library_models.CirculationDesk.objects.create(branch=south, shelf=south_shelf, name="Back")
    library_models.CirculationDesk.objects.create(branch=east, shelf=east_shelf, name="Side")
    # Each hop's target needs a registered type; ``fields`` keeps the desk's
    # generic foreign key, which maps to no single GraphQL type, off it.
    for model in (library_models.Branch, library_models.CirculationDesk, library_models.Shelf):
        meta = {"model": model, "fields": ("id",)}
        type(f"Ring{model.__name__}Type", (DjangoType,), {"Meta": type("Meta", (), meta)})
    return {"North": saved_pk(north), "South": saved_pk(south), "East": saved_pk(east)}


def test_a_request_copies_the_sets_own_filters_and_the_flat_copies_its_data_names() -> None:
    """A pipeline instance copies its own filters and the named flat copies; ``filters`` copies all.

    The named copy is bound like every copy django-filter makes, and the copies
    already made are the ones ``filters`` returns, in the class's order.
    """
    branch = _desk_ring()["branch"]
    flat = sorted(set(branch.get_filters()) - {"name", "city", "desks"})
    assert _snapshot(branch).deferred_copies == frozenset(flat)

    instance = _pipeline_instance(
        branch,
        data={"desks__shelf__code": "N-1"},
        queryset=library_models.Branch.objects.all(),
    )
    copied = dict(instance._copied_filters)
    assert list(copied) == [
        "name",
        "city",
        "desks",
        "desks__shelf__code",
    ]
    named = copied["desks__shelf__code"]
    assert named is not branch.base_filters["desks__shelf__code"]
    assert vars(named)["parent"] is instance
    assert vars(named)["model"] is library_models.Branch

    filters = instance.filters
    assert list(filters) == list(branch.base_filters)
    assert filters["desks__shelf__code"] is named
    assert [name for name in copied if filters[name] is not copied[name]] == []
    copies = {
        name: (filters[name] is original, vars(filters[name])["parent"] is instance)
        for name, original in branch.base_filters.items()
    }
    assert copies == dict.fromkeys(branch.base_filters, (False, True))
    assert instance.filters is filters


def test_a_filter_copy_refuses_an_instance_whose_queryset_was_unset() -> None:
    """``__init__`` always defaults ``queryset``; an instance stripped of it copies no filter."""
    branch = _desk_ring()["branch"]
    branch.get_filters()
    instance = _pipeline_instance(
        branch,
        data={"name": "North"},
        queryset=library_models.Branch.objects.all(),
    )
    vars(instance)["queryset"] = None
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        instance._filter_named("desks__shelf__branch__city")


def test_a_flat_copy_read_by_name_is_copied_alone_and_kept() -> None:
    """A package read by name copies that one deferred filter; reading ``filters`` keeps it."""
    branch = _desk_ring()["branch"]
    branch.get_filters()
    instance = _pipeline_instance(
        branch,
        data={"name": "North"},
        queryset=library_models.Branch.objects.all(),
    )

    read = instance._filter_named("desks__shelf__branch__city")

    assert list(instance._copied_filters) == [
        "name",
        "city",
        "desks",
        "desks__shelf__branch__city",
    ]
    assert vars(read)["parent"] is instance
    assert instance.filters["desks__shelf__branch__city"] is read
    assert list(instance.filters) == list(branch.base_filters)


@pytest.mark.parametrize(
    ("member", "data", "copied"),
    [
        (
            "branch",
            {"desks__shelf__code": "N-1", "name": "North"},
            [
                "name",
                "city",
                "desks",
                "desks__shelf__code",
            ],
        ),
        (
            "shelf",
            {"branch__desks__name": "Front"},
            [
                "code",
                "topic",
                "branch",
                "branch__desks__name",
            ],
        ),
    ],
)
def test_a_bound_form_holds_the_copied_filters_and_an_unbound_one_every_filter(
    member: str,
    data: dict[str, object],
    copied: list[str],
) -> None:
    """A bound request's form holds what it copied, in the class's order; an unbound form all."""
    filterset = _desk_ring()[member]
    filterset.get_filters()
    model = filterset._meta.model
    assert model is not None

    bound = _pipeline_instance(filterset, data=data, queryset=model._default_manager.all())
    unbound = _pipeline_instance(filterset, queryset=model._default_manager.all())

    assert list(bound.form.fields) == copied
    assert list(unbound.form.fields) == list(filterset.base_filters)


class _DunderRangeWidget(SuffixedMultiWidget):
    """A two-box range widget reading ``<name>__low`` / ``<name>__high``, a ``__`` past the name."""

    suffixes: list[str] = ["_low", "_high"]

    def __init__(self, attrs: dict[str, object] | None = None) -> None:
        super().__init__((forms.TextInput, forms.TextInput), attrs)


@pytest.mark.parametrize(
    ("data", "prefix", "expected"),
    [
        ({"p-desks__shelf__code": "N-1"}, "p", ["desks__shelf__code"]),
        ({"desks__shelf__code": "N-1"}, "p", []),
        ({"desks__name_min": "A"}, None, ["desks__name"]),
        ({"desks__name": "A"}, None, []),
        ({"desks__span__low": "1"}, None, ["desks__span"]),
        ({"desks__probe_min": "x"}, None, ["desks__probe_min"]),
        ({"desks__shelf__code_0": "N", "desks__shelf": "1"}, None, []),
    ],
    ids=[
        "prefixed",
        "unprefixed-under-a-prefix",
        "widget-suffix",
        "multi-widget-bare-name",
        "dunder-widget-suffix",
        "suffix-head-is-not-a-name",
        "relation-heads-and-unread-suffixes",
    ],
)
def test_the_flat_copies_a_request_names_are_the_ones_whose_widgets_read_its_keys(
    data: dict[str, object],
    prefix: str | None,
    expected: list[str],
) -> None:
    """A form key names exactly the flat copies whose form field widget reads it, after the prefix.

    A multi-widget's copy is named by its own keys (``_min``, or a consumer's
    ``__low``), never by its bare name; a plain copy by its name. A key's head before a
    suffix or a relation separator names nothing, so ``desks__probe_min`` never names
    ``desks__probe``.
    """
    filters: dict[str, Filter] = {
        "desks__shelf__code": CharFilter(field_name="code"),
        "desks__name": django_filters.RangeFilter(field_name="name"),
        "desks__span": django_filters.RangeFilter(field_name="name", widget=_DunderRangeWidget),
        "desks__probe": CharFilter(field_name="name", required=True),
        "desks__probe_min": CharFilter(field_name="name"),
    }
    copy_keys = sets_module._copy_form_keys(filters, frozenset(filters))
    assert sorted(set(sets_module._named_flat_copies(data, copy_keys, prefix))) == expected


def test_a_prefixed_pipeline_instance_copies_its_named_flat_filter() -> None:
    """A prefixed pipeline instance copies the exact flat key its physical data names.

    This observes private copy membership. The real prefixed two-hop form is
    exercised by test_filter_publication_api.py.
    """
    branch = _desk_ring()["branch"]
    branch.get_filters()

    instance = _pipeline_instance(
        branch,
        data={"p-desks__shelf__code": "S-1"},
        queryset=library_models.Branch.objects.order_by("pk"),
        prefix="p",
    )

    assert "desks__shelf__code" in instance._copied_filters


def _split_code_branch_filter(monkeypatch: pytest.MonkeyPatch) -> type[FilterSet]:
    """A ``Branch`` set copying a shelf ``code__in`` filter whose widget is a size-2 ``SplitArrayWidget``.

    The widget sentinel points at the driver-free double before the set publishes, so
    its copy keys are read off the widget the published copy builds.
    """
    monkeypatch.setattr(widgets, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)

    class SplitShelfChild(FilterSet):
        arr = Filter(
            field_name="code",
            lookup_expr="in",
            widget=FakeSplitArrayWidget(forms.TextInput(), size=2),
        )

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    class SplitBranch(FilterSet):
        shelves = RelatedFilter(SplitShelfChild, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _register_plain_types(library_models.Shelf)
    SplitBranch.get_filters()
    return SplitBranch


@pytest.mark.parametrize("prefix", [None, "p"], ids=["unprefixed", "prefixed"])
def test_a_driver_free_split_widget_names_only_its_indexed_copy_keys(
    prefix: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deferred copy whose widget is a ``SplitArrayWidget`` is named by ``<name>_0`` / ``_1``.

    Only the frozen copy-key index and copied/unnamed ledgers remain here, using
    the optional widget classifier's driver-free shape. Public query results for
    the real widget, including pipeline apply and direct prefixed forms, live in
    ``examples/fakeshop/test_query/test_raw_filter_forms_api.py::test_a_real_split_array_widget_filters_under_its_actual_index_keys``.
    """
    branch_filter = _split_code_branch_filter(monkeypatch)
    assert _snapshot(branch_filter).copy_keys["shelves__arr_0"] == {"shelves__arr"}
    assert _snapshot(branch_filter).copy_keys["shelves__arr_1"] == {"shelves__arr"}
    assert "shelves__arr" not in _snapshot(branch_filter).copy_keys
    lead = f"{prefix}-" if prefix else ""

    instance = _pipeline_instance(
        branch_filter,
        data={f"{lead}shelves__arr_0": "A-1", f"{lead}shelves__arr_1": "Z-9"},
        queryset=library_models.Branch.objects.none(),
        prefix=prefix,
    )

    assert "shelves__arr" in instance._copied_filters
    assert "shelves__arr" not in instance._unnamed_copies


@pytest.mark.django_db
def test_a_supplied_split_array_leaf_is_read_by_its_prefixed_per_index_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directly built prefixed set reads ``p-shelves__arr_0`` / ``_1`` as the leaf's keys.

    Any per-index key present supplies the leaf; with none of them the leaf is absent.
    """
    branch_filter = _split_code_branch_filter(monkeypatch)

    def build(data: dict[str, object]) -> FilterSet:
        return branch_filter(
            data=data,
            queryset=library_models.Branch.objects.all(),
            request=HttpRequest(),
            prefix="p",
        )

    supplied = build({"p-shelves__arr_0": "A-1", "p-shelves__arr_1": "B-1"})
    assert not supplied._leaf_absent("shelves__arr")
    assert not build({"p-shelves__arr_1": "B-1"})._leaf_absent("shelves__arr")
    assert build({"p-shelves__arr": "A-1"})._leaf_absent("shelves__arr")
    assert build({})._leaf_absent("shelves__arr")


@pytest.mark.django_db
def test_a_leaf_whose_widget_reads_no_key_is_read_by_its_prefixed_name() -> None:
    """A ``MultiWidget`` with no sub-widget reads no key, so its leaf is read under its name.

    The bare prefixed key supplies the leaf; with none of it present the leaf is absent.
    """

    class EmptyShelfChild(FilterSet):
        bare = Filter(field_name="code", widget=forms.MultiWidget([]))

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    class EmptyBranch(FilterSet):
        shelves = RelatedFilter(EmptyShelfChild, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _register_plain_types(library_models.Shelf)
    EmptyBranch.get_filters()

    def build(data: dict[str, object]) -> FilterSet:
        return EmptyBranch(
            data=data,
            queryset=library_models.Branch.objects.all(),
            request=HttpRequest(),
            prefix="p",
        )

    assert not build({"p-shelves__bare": "A-1"})._leaf_absent("shelves__bare")
    assert build({})._leaf_absent("shelves__bare")


def test_a_copies_form_keys_are_every_key_its_widget_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_widget_keys`` answers each key the widget reads, recursively, else the bare name.

    A ``SplitArrayWidget`` reads one key per index; a ``MultiWidget`` nested in a
    ``MultiWidget`` reads its own sub-widgets' keys; a ``MultiWidget`` with no
    sub-widget reads none, so the copy is read under its name.
    """
    monkeypatch.setattr(widgets, "_SPLIT_ARRAY_WIDGET", FakeSplitArrayWidget)
    split = CharFilter(field_name="code", widget=FakeSplitArrayWidget(forms.TextInput(), size=3))
    nested = CharFilter(
        field_name="code",
        widget=forms.MultiWidget(
            [forms.MultiWidget([forms.TextInput, forms.TextInput]), forms.TextInput],
        ),
    )
    empty = CharFilter(field_name="code", widget=forms.MultiWidget([]))

    assert sets_module._widget_keys(split, "arr") == ["arr_0", "arr_1", "arr_2"]
    assert sets_module._widget_keys(nested, "pair") == ["pair_0_0", "pair_0_1", "pair_1"]
    assert sets_module._widget_keys(empty, "none") == ["none"]


_DEFERRED_EQUIVALENCE_INPUTS: dict[str, tuple[dict[str, object], list[str], int]] = {
    "own-leaf": ({"name": {"exact": "North"}}, ["North"], 1),
    "flat": ({"desks__shelf__code": {"exact": "S-1"}}, ["South"], 1),
    "deep-flat": ({"desks__shelf__branch__city": {"exact": "Oslo"}}, ["North"], 1),
    "nested": ({"desks": {"some": {"shelf": {"code": {"exact": "N-1"}}}}}, ["North"], 1),
    "or-of-flat": (
        {
            "or_": [
                {"desks__name": {"exact": "Back"}},
                {"desks__shelf__topic": {"exact": "maps"}},
            ],
        },
        ["North", "South"],
        1,
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("case", sorted(_DEFERRED_EQUIVALENCE_INPUTS))
def test_a_request_deferring_flat_copies_filters_as_one_copying_every_filter(
    case: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deferred copies change no result and no query: a set deferring none answers the same.

    The comparison set's snapshot defers nothing, so its instances copy every
    filter up front, as django-filter's own constructor does.
    """
    filter_input, expected_names, expected_queries = _DEFERRED_EQUIVALENCE_INPUTS[case]
    pks = _seed_desk_ring_rows()
    branch = _desk_ring()["branch"]
    branch.get_filters()

    def run() -> tuple[list[int], int]:
        with CaptureQueriesContext(connection) as ctx:
            rows = list(
                branch.apply_sync(
                    filter_input,
                    library_models.Branch.objects.order_by("pk"),
                    _make_info(),
                ).values_list("pk", flat=True),
            )
        return rows, len(ctx.captured_queries)

    deferring = run()
    monkeypatch.setattr(
        branch,
        "_expanded_snapshot",
        dataclasses.replace(_snapshot(branch), deferred_copies=frozenset()),
    )
    copying_all = run()

    assert deferring == copying_all == ([pks[name] for name in expected_names], expected_queries)


def test_a_constructor_instance_edit_leaves_the_class_filter_template_unchanged() -> None:
    """The class template is private; native constructor holders own the per-request lookup edit."""
    base_branch = _desk_ring()["branch"]

    class CaseFoldingBranchFilter(base_branch):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            self.filters["desks__shelf__code"].lookup_expr = "iexact"

    CaseFoldingBranchFilter.get_filters()
    _ = _pipeline_instance(
        CaseFoldingBranchFilter,
        data={"desks__shelf__code": "s-1"},
        queryset=library_models.Branch.objects.order_by("pk"),
    )

    assert CaseFoldingBranchFilter.base_filters["desks__shelf__code"].lookup_expr == "exact"


class _SettlingFilterSet(FilterSet):
    """A filter set whose ``__init__`` reads ``self.filters``, which copies every filter, named or not."""

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[django_models.Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        assert self.filters


def _required_child_branch_filter(
    base: type[FilterSet],
    method: str | None,
    *,
    flat: bool = True,
) -> type[FilterSet]:
    """A ``Branch`` filter set on ``base`` expanding ``shelves`` over a child with a required leaf.

    ``flat`` is the ``shelves`` declaration's.
    """

    class RequiredCodeShelfFilter(FilterSet):
        code_required = CharFilter(field_name="code", required=True, method=method)

        def filter_code(
            self,
            queryset: QuerySet[library_models.Shelf],
            name: str,
            value: str,
        ) -> QuerySet[library_models.Shelf]:
            return queryset.filter(**{name: value})

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

    class RequiredChildBranchFilter(base):
        shelves = RelatedFilter(RequiredCodeShelfFilter, field_name="shelves", flat=flat)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return RequiredChildBranchFilter


@pytest.mark.parametrize("parent_init", ["inherited", "reads-filters"])
@pytest.mark.parametrize("method", [None, "filter_code"], ids=["rebound", "projected"])
def test_a_required_child_leaf_is_recorded_as_a_deferred_parent_copy(
    method: str | None,
    parent_init: str,
) -> None:
    """The expansion snapshot defers a required child leaf for both parent declaration shapes.

    The live publication tests exercise form ownership over HTTP. This row retains the private
    deferred-copy metadata instead of repeating its payloads.
    """
    base = _SettlingFilterSet if parent_init == "reads-filters" else FilterSet
    parent = _required_child_branch_filter(base, method, flat=True)
    parent.get_filters()
    assert "shelves__code_required" in _snapshot(parent).deferred_copies


@pytest.mark.parametrize("parent_init", ["inherited", "reads-filters"])
@pytest.mark.parametrize("method", [None, "filter_code"], ids=["rebound", "projected"])
def test_a_flat_false_declaration_neither_holds_nor_defers_a_required_child_leaf(
    method: str | None,
    parent_init: str,
) -> None:
    """A ``flat=False`` declaration copies nothing, so the parent neither holds nor defers the leaf."""
    base = _SettlingFilterSet if parent_init == "reads-filters" else FilterSet
    parent = _required_child_branch_filter(base, method, flat=False)
    table = parent.get_filters()
    assert list(table) == ["name", "shelves"]
    assert _snapshot(parent).deferred_copies == frozenset()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("flat", "own_required", "errors"),
    [
        (True, False, {"shelf__topic_required": ["This field is required."]}),
        (True, True, {"shelf__topic_required": ["This field is required."]}),
        (False, False, {}),
        (False, True, {"shelf__topic_required": ["This field is required."]}),
    ],
)
def test_a_directly_built_set_takes_required_from_the_keys_owner(
    errors: dict[str, list[str]],
    *,
    flat: bool,
    own_required: bool,
) -> None:
    """Built directly, a key's ``required`` is its owner's: the copy's, or the restored own filter's.

    An enabled declaration copies the child's required leaf over the own key; a
    ``flat=False`` one leaves the parent's own filter, required or not.
    """

    class RequiredTopicShelfFilter(FilterSet):
        topic_required = CharFilter(field_name="topic", required=True)

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    parent = type(
        "RequiredTopicBookFilter",
        (FilterSet,),
        {
            "shelf": RelatedFilter(RequiredTopicShelfFilter, field_name="shelf", flat=flat),
            "shelf__topic_required": CharFilter(field_name="shelf__topic", required=own_required),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Book, "fields": {"title": ["exact"]}},
            ),
        },
    )
    instance = parent(data={}, queryset=library_models.Book.objects.all())
    assert instance.is_valid() is (not errors)
    assert {
        name: [str(m) for m in messages] for name, messages in instance.errors.items()
    } == errors


class _OpenIssuesOnlyFilter(CharFilter):
    """A consumer filter that constrains the rows even when its value is empty."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return qs.filter(embargoed=False)


class _UnembargoedOnlyFilter(BooleanFilter):
    """A consumer boolean filter that keeps only unembargoed rows whatever its value."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return qs.filter(embargoed=False)


class _AlwaysUnembargoedWidget(forms.NullBooleanSelect):
    """A consumer widget that reads every request as ``embargoed: false``, named or not."""

    @override
    def value_from_datadict(
        self,
        data: Mapping[str, object],
        files: object,
        name: str,
    ) -> bool | None:
        return False


def _issue_filter_whose_absence_filters(shape: str) -> type[FilterSet]:
    """An ``Issue`` filter set with one filter that constrains the rows when its key is absent."""
    absent_constrains: dict[str, Filter] = {
        # An absent checkbox key reads as ``False``, which is no empty value.
        "checkbox": BooleanFilter(field_name="embargoed", widget=forms.CheckboxInput),
        # A disabled field cleans to its ``initial`` whatever the data says.
        "disabled": BooleanFilter(field_name="embargoed", disabled=True, initial=False),
        "disabled-text": CharFilter(field_name="title", disabled=True, initial="B"),
        # Its ``filter`` is consumer code, which may act on an empty value.
        "consumer-filter": _OpenIssuesOnlyFilter(field_name="title"),
        "consumer-boolean-filter": _UnembargoedOnlyFilter(field_name="embargoed"),
        # A ``null_value`` equal to the absent key's cleaned value runs ``IS NULL``.
        "null-choice": ChoiceFilter(field_name="title", choices=[("B", "B")], null_value=""),
        "null-model-choice": ModelChoiceFilter(
            field_name="periodical",
            queryset=library_models.Periodical.objects.all(),
            null_value=None,
        ),
        # A consumer widget reads the data its own way.
        "consumer-widget": BooleanFilter(
            field_name="embargoed",
            widget=_AlwaysUnembargoedWidget,
        ),
    }
    return type(
        "AbsenceIssueFilter",
        (FilterSet,),
        {
            "open_only": absent_constrains[shape],
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Issue, "fields": {"title": ["exact"]}},
            ),
        },
    )


def _absence_periodical_filter(
    issue_filter: type[FilterSet],
    *,
    flat: bool = True,
    **namespace: object,
) -> type[FilterSet]:
    """A ``Periodical`` filter set expanding ``issues`` over ``issue_filter``, plus ``namespace``.

    ``flat`` is the ``issues`` declaration's.
    """
    return type(
        "AbsencePeriodicalFilter",
        (FilterSet,),
        {
            "issues": RelatedFilter(issue_filter, field_name="issues", flat=flat),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Periodical, "fields": {"name": ["exact"]}},
            ),
            **namespace,
        },
    )


_ABSENCE_SHAPES: list[str] = [
    "checkbox",
    "disabled",
    "disabled-text",
    "consumer-filter",
    "consumer-boolean-filter",
    "null-choice",
    "null-model-choice",
    "consumer-widget",
]


@pytest.mark.parametrize("shape", _ABSENCE_SHAPES)
def test_a_child_absence_leaf_is_deferred_on_the_parent(shape: str) -> None:
    """The parent snapshot defers every child declaration whose own missing value would act.

    Snapshot membership is private generation metadata. Live unnamed-copy isolation and
    each named spelling, nested sibling and direct child form are covered by
    ``examples/fakeshop/test_query/test_filter_absence_api.py`` over HTTP.
    """
    parent = _absence_periodical_filter(_issue_filter_whose_absence_filters(shape))
    _register_plain_types(library_models.Issue)
    parent.get_filters()
    assert "issues__open_only" in _snapshot(parent).deferred_copies


@pytest.mark.parametrize("shape", _ABSENCE_SHAPES)
def test_an_enabled_flat_copy_takes_an_own_keys_name_and_is_deferred(shape: str) -> None:
    """The parent declares its own ``issues__open_only``; the enabled child's absence leaf copies onto it.

    ``test_an_own_key_a_flat_copy_would_replace_is_the_own_filter_under_flat_false`` holds
    the disabled declaration leaving the own filter.
    """
    own = CharFilter(field_name="issues__number")
    child = _issue_filter_whose_absence_filters(shape)
    parent = _absence_periodical_filter(
        child,
        flat=True,
        issues__open_only=own,
    )
    _register_plain_types(library_models.Issue)
    restored = parent.get_filters()["issues__open_only"]
    assert _snapshot(parent).deferred_copies == frozenset(
        {"issues__title", "issues__open_only"},
    )
    assert restored is not own
    assert type(restored) is type(child.declared_filters["open_only"])
    assert restored.field_name == f"issues__{child.declared_filters['open_only'].field_name}"


@pytest.mark.parametrize("shape", _ABSENCE_SHAPES)
def test_an_own_key_a_flat_copy_would_replace_is_the_own_filter_under_flat_false(
    shape: str,
) -> None:
    """A disabled declaration copies nothing onto the parent's own ``issues__open_only``."""
    own = CharFilter(field_name="issues__number")
    child = _issue_filter_whose_absence_filters(shape)
    parent = _absence_periodical_filter(
        child,
        flat=False,
        issues__open_only=own,
    )
    _register_plain_types(library_models.Issue)
    table = parent.get_filters()
    assert list(table) == ["name", "issues__open_only", "issues"]
    assert _snapshot(parent).deferred_copies == frozenset()
    assert table["issues__open_only"] is own


@pytest.mark.parametrize(
    "filter_input",
    [{}, {"name": {"exact": "Open Review"}}],
    ids=["nothing", "own-leaf"],
)
def test_an_unnamed_flat_copy_calls_no_async_hop_visibility_hook(
    filter_input: dict[str, object],
) -> None:
    """An unnamed flat copy invokes no async target hook.

    The exact private callback list stays empty. Consumer absence payloads are
    owned by test_filter_absence_api.py.
    """
    calls: list[str] = []

    class AsyncOnlyIssueType(DjangoType):
        class Meta:
            model = library_models.Issue
            fields = ("id", "title")

        @classmethod
        @override
        # basedpyright: an ``async def get_queryset`` is a supported hook, awaited on the async path,
        # but the base hook has one signature, and its return cannot admit both a sync child's
        # ``QuerySet`` and an async child's coroutine without breaking every sync caller that
        # reads ``super().get_queryset(...)`` as a ``QuerySet``
        async def get_queryset(  # pyright: ignore[reportIncompatibleMethodOverride]
            cls,
            queryset: QuerySet[library_models.Issue],
            info: object,
            **kwargs: object,
        ) -> QuerySet[library_models.Issue]:
            calls.append("get_queryset")
            return await sync_to_async(lambda: queryset)()

    assert registry.get(library_models.Issue) is AsyncOnlyIssueType
    periodical_filter = _absence_periodical_filter(_issue_filter_whose_absence_filters("checkbox"))
    periodical_filter.get_filters()

    asyncio.run(
        periodical_filter.apply_async(
            filter_input,
            library_models.Periodical.objects.order_by("name"),
            _make_info(),
        ),
    )

    assert calls == []


def test_only_a_named_flat_copy_dispatches_its_child_gate() -> None:
    """Only the named flat copy dispatches the private child callback.

    Checkbox filtering and unnamed-copy absence outcomes are owned by
    test_filter_absence_api.py.
    """
    fired: list[str] = []

    class GatedIssueFilter(FilterSet):
        open_only = BooleanFilter(field_name="embargoed", widget=forms.CheckboxInput)

        class Meta:
            model = library_models.Issue
            fields = {"title": ["exact"]}

        def check_open_only_permission(self, _request: object) -> None:
            fired.append("open_only")

    periodical_filter = _absence_periodical_filter(GatedIssueFilter)
    _register_plain_types(library_models.Issue)
    periodical_filter.get_filters()

    periodical_filter.apply_sync({}, library_models.Periodical.objects.none(), _make_info())
    assert fired == []
    named = {"issues__open_only": {"exact": True}}
    periodical_filter.apply_sync(named, library_models.Periodical.objects.none(), _make_info())
    assert fired == ["open_only"]


class _DunderRangeIssueFilter(FilterSet):
    """An ``Issue`` filter set whose range widget reads ``number__low`` / ``number__high``."""

    span = django_filters.RangeFilter(field_name="number", widget=_DunderRangeWidget)

    class Meta:
        model = library_models.Issue
        fields = {"title": ["exact"]}


def test_a_deferred_range_copy_indexes_each_double_underscore_widget_key() -> None:
    """The expansion snapshot maps both physical widget keys to their deferred copy.

    ``test_filter_copy_keys_api.py`` owns the named and unnamed HTTP row verdicts;
    the snapshot's exact reverse index is private construction metadata.
    """
    _register_plain_types(library_models.Issue)
    periodical_filter = _absence_periodical_filter(_DunderRangeIssueFilter)
    periodical_filter.get_filters()
    keys = _snapshot(periodical_filter).copy_keys
    assert keys["issues__span__low"] == {"issues__span"}
    assert keys["issues__span__high"] == {"issues__span"}


def test_a_consumer_meta_form_preserves_the_deferred_copy_metadata() -> None:
    """Deferred-copy metadata is private; the native Meta.form holder owns named-field cleaning."""

    class ReadingForm(forms.Form):
        pass

    branch = _desk_ring()["branch"]
    branch.get_filters()
    meta = {"model": library_models.Branch, "fields": branch._meta.fields, "form": ReadingForm}
    own_form = type("OwnFormFilter", (branch,), {"Meta": type("Meta", (), meta)})
    own_form.get_filters()
    own = set(super(FilterSet, own_form).get_filters())
    assert _snapshot(own_form).deferred_copies == frozenset(set(own_form.base_filters) - own)


@pytest.mark.parametrize(
    "seam",
    [
        "filter_queryset",
        "qs",
        "form",
        "get_form_class",
        "errors",
        "is_valid",
        "meta-form",
    ],
)
def test_a_set_overriding_a_form_reading_seam_defers_every_flat_copy(seam: str) -> None:
    """A set overriding a seam that reads its form defers every flat copy, as any set does.

    An override of a seam that reads ``self.form`` / ``cleaned_data``, or its own
    ``Meta.form``, finds the set's own filters and the flat copies a request
    names; it reads any other copy's key with ``.get``.
    """

    class ReadingForm(forms.Form):
        pass

    branch = _desk_ring()["branch"]
    branch.get_filters()
    assert _snapshot(branch).deferred_copies
    meta: dict[str, object] = {"model": library_models.Branch, "fields": branch._meta.fields}
    namespace: dict[str, object] = {}
    if seam == "meta-form":
        meta["form"] = ReadingForm
    else:
        namespace[seam] = getattr(FilterSet, seam)
        if callable(namespace[seam]):
            original = cast("Callable[..., object]", namespace[seam])

            def overridden(self: FilterSet, *args: object) -> object:
                return original(self, *args)

            namespace[seam] = overridden
        else:
            namespace[seam] = property(cast("property", namespace[seam]).fget)
    namespace["Meta"] = type("Meta", (), meta)

    reading = type("ReadingBranchFilter", (branch,), namespace)
    reading.get_filters()
    own = set(super(FilterSet, reading).get_filters())
    assert _snapshot(reading).deferred_copies == frozenset(set(reading.base_filters) - own)


def test_a_consumer_filter_queryset_sees_only_its_named_copy_in_cleaned_data() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_relation_filter_defaults_api.py``.
    """
    for model in (library_models.Branch, library_models.CirculationDesk, library_models.Shelf):
        meta = {"model": model, "fields": ("id",)}
        type(f"Ring{model.__name__}Type", (DjangoType,), {"Meta": type("Meta", (), meta)})
    base_branch = _desk_ring()["branch"]
    seen: list[tuple[object, bool]] = []

    class ReadingBranchFilter(base_branch):
        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            cleaned_data: dict[str, object] = self.form.cleaned_data
            seen.append((cleaned_data.get("desks__shelf__code"), "desks__name" in cleaned_data))
            return super().filter_queryset(queryset)

    ReadingBranchFilter.get_filters()
    instance = _pipeline_instance(
        ReadingBranchFilter,
        data={"name": "North", "desks__shelf__code": "N-1"},
        queryset=library_models.Branch.objects.order_by("pk"),
        request=HttpRequest(),
    )

    _ = instance.qs
    assert seen == [("N-1", False)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("member", "own", "flat"),
    [
        ("branch", ["name", "city", "desks"], "desks__shelf__code"),
        ("shelf", ["code", "topic", "branch"], "branch__desks__name"),
    ],
)
def test_a_set_built_outside_the_package_pipeline_copies_and_renders_every_filter(
    member: str,
    own: list[str],
    flat: str,
) -> None:
    """A direct construction (a django-filter view, DRF's backend) copies every filter.

    Its form, bound or unbound, holds and renders every flat field, as django-filter's
    own constructor makes it; only an instance the package's request pipeline builds
    defers.
    """
    filterset = _desk_ring()[member]
    filterset.get_filters()
    model = filterset._meta.model
    assert model is not None

    bound = filterset(data=QueryDict(""), queryset=model._default_manager.all())
    unbound = filterset(queryset=model._default_manager.all())
    deferring = _pipeline_instance(
        filterset,
        data=QueryDict(""),
        queryset=model._default_manager.all(),
    )

    assert list(bound.form.fields) == list(filterset.base_filters)
    assert list(unbound.form.fields) == list(filterset.base_filters)
    assert f'name="{flat}"' in bound.form.as_p()
    assert list(deferring.form.fields) == own


def _customizing_issue_filter(edit: str) -> type[FilterSet]:
    """An ``Issue`` filter set whose ``__init__`` edits a filter so its absence constrains."""

    class CustomizingIssueFilter(FilterSet):
        open_only = BooleanFilter(field_name="embargoed")
        title_required = CharFilter(field_name="title")

        class Meta:
            model = library_models.Issue
            fields = {"title": ["exact"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            if edit == "required":
                self.filters["title_required"].extra["required"] = True
            else:
                self.filters["open_only"].extra["widget"] = forms.CheckboxInput

    return CustomizingIssueFilter


@pytest.mark.parametrize(
    ("edit", "edited"),
    [
        pytest.param("required", "issues__title_required", id="required"),
        pytest.param("checkbox", "issues__open_only", id="checkbox"),
    ],
)
def test_constructor_edited_child_leaves_remain_deferred_parent_copies(
    edit: str,
    edited: str,
) -> None:
    """Constructor-customized child leaves remain in the parent's exact deferred-copy metadata.

    Real named/unnamed fields and the required/checkbox edits themselves are
    exercised by test_filter_publication_api.py.
    """
    issue_filter = _customizing_issue_filter(edit)

    class EditedPeriodicalFilter(FilterSet):
        issues = RelatedFilter(issue_filter, field_name="issues")

        class Meta:
            model = library_models.Periodical
            fields = {"name": ["exact"]}

    EditedPeriodicalFilter.get_filters()
    assert edited in _snapshot(EditedPeriodicalFilter).deferred_copies


@pytest.mark.parametrize("read", ["by-name", "settled"])
def test_a_late_copied_filter_binds_to_the_instance_model(read: str) -> None:
    """Every late copy carries the exact parent model identity, whether read by name or by the full mapping.

    A real consumer reading the dynamic choice field over HTTP lives in
    test_filter_publication_api.py; upstream choice tuples are not repeated here.
    """

    class TitlesIssueFilter(FilterSet):
        any_title = AllValuesFilter(field_name="title")

        class Meta:
            model = library_models.Issue
            fields = {"number": ["exact"]}

    class TitlesPeriodicalFilter(FilterSet):
        issues = RelatedFilter(TitlesIssueFilter, field_name="issues")

        class Meta:
            model = library_models.Periodical
            fields = {"name": ["exact"]}

    TitlesPeriodicalFilter.get_filters()
    assert "issues__any_title" in _snapshot(TitlesPeriodicalFilter).deferred_copies
    instance = _pipeline_instance(
        TitlesPeriodicalFilter,
        data={"name": "Review"},
        queryset=library_models.Periodical.objects.all(),
    )

    copy_ = (
        instance._filter_named("issues__any_title")
        if read == "by-name"
        else instance.filters["issues__any_title"]
    )

    assert vars(copy_)["model"] is library_models.Periodical


@pytest.mark.django_db
@pytest.mark.parametrize("pipeline", [False, True], ids=["raw", "pipeline"])
def test_a_walked_terminal_binds_the_target_model_and_leaves_the_sets_copy_as_bound(
    *,
    pipeline: bool,
) -> None:
    """The walked copy of a flat ``AllValuesMultipleFilter`` reads its target; the set's copy stays.

    The rows and the terminal's binding are the live tier's
    (``examples/fakeshop/test_query/test_flat_copy_binding_api.py``); this pins the instance
    state a request leaves: the flat copy the set holds keeps its parent model and the
    choices its own ``field`` read (codes some book's shelf holds), while the terminal's
    ``field`` read of the shelf codes lands in the terminal's own ``extra``.
    """

    class ValuesShelfFilter(FilterSet):
        code_values = django_filters.AllValuesMultipleFilter(field_name="code")

        class Meta:
            model = library_models.Shelf
            fields = ()

    class ValuesBookFilter(FilterSet):
        shelf = RelatedFilter(ValuesShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = ()

    _register_plain_types(library_models.Shelf, library_models.Book)
    ValuesBookFilter.get_filters()
    branch = library_models.Branch.objects.create(name="North", city="Oslo")
    held = library_models.Shelf.objects.create(branch=branch, code="A-1")
    library_models.Shelf.objects.create(branch=branch, code="B-2")
    library_models.Book.objects.create(title="Dune", shelf=held)
    data = QueryDict("shelf__code_values=A-1")
    queryset = library_models.Book.objects.all()
    instance = (
        _pipeline_instance(ValuesBookFilter, data=data, queryset=queryset)
        if pipeline
        else ValuesBookFilter(data=data, queryset=queryset)
    )
    held_copy = instance.filters["shelf__code_values"]

    matched: QuerySet[library_models.Book] = instance.qs
    assert list(matched.values_list("title", flat=True)) == ["Dune"]
    assert vars(held_copy)["model"] is library_models.Book
    assert held_copy.extra["choices"] == [("A-1", "A-1")]


def test_filterset_get_fields_includes_pk_for_all_fields_shorthand() -> None:
    class ItemFilter(FilterSet):
        class Meta:
            model = Item
            fields = "__all__"
            # ``Item.attachment`` is a ``FileField`` (spec-038) that
            # ``django-filter`` has no default filter for; the ``"__all__"``
            # sweep would otherwise raise on it. Excluding it keeps this test
            # focused on its intent: the shorthand adds the PK column.
            exclude = ("attachment",)

    fields = ItemFilter.get_fields()
    pk_name = Item._meta.pk.name
    assert pk_name in fields


def test_filterset_get_fields_excludes_m2m_for_all_fields_shorthand() -> None:
    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = "__all__"

    fields = BookFilter.get_fields()
    # `Book.genres` is an M2M relation; it must be excluded.
    assert "genres" not in fields


class _TagManager(django_models.ForeignObject[object, object]):
    """A many-to-many field that is no ``ManyToManyField``, as taggit's ``TaggableManager`` is.

    It joins the model the way taggit's does: ``Options.add_field`` files it under
    ``Options.many_to_many``, the list django-filter's whole-set sweep reads. It is a
    ``ForeignObject`` (taggit's is a ``RelatedField``) only because django-stubs types a
    relation's ``field`` as one.
    """

    many_to_many = True
    many_to_one = False
    one_to_many = False
    one_to_one = False

    def __init__(self, to: type[django_models.Model]) -> None:
        super().__init__(
            to,
            on_delete=django_models.CASCADE,
            from_fields=[],
            to_fields=[],
            rel=django_models.ForeignObjectRel(self, to, related_name="+"),
        )

    @override
    def contribute_to_class(
        self,
        cls: type[django_models.Model],
        name: str,
        private_only: bool = False,
        **kwargs: object,
    ) -> None:
        self.set_attributes_from_name(name)
        self.model = cls
        cls._meta.add_field(self)
        setattr(cls, name, self)


@isolate_apps("apps.library")
def test_filterset_get_fields_excludes_an_m2m_field_outside_many_to_many_field() -> None:
    """``fields = "__all__"`` drops every many-to-many field upstream's sweep added.

    The sweep removes the names in ``Options.many_to_many``, so a third-party M2M field
    that does not subclass ``ManyToManyField`` leaves the swept keys like the built-in one,
    and building the filters no longer refuses it as a path that is no traversable relation.
    """

    class _Tagged(django_models.Model):
        name: django_models.TextField[str, str] = django_models.TextField()
        tags = _TagManager(library_models.Genre)

        class Meta:
            app_label = "library"

    class TaggedFilter(FilterSet):
        class Meta:
            model = _Tagged
            fields = "__all__"

    assert list(TaggedFilter.get_fields()) == ["name", "id"]
    assert set(TaggedFilter.get_filters()) == {"name", "id"}


class _SweepModel(NamedTuple):
    """One model the whole-set sweep runs over, and the filter keys ``fields = "__all__"`` yields."""

    model: type[django_models.Model]
    keys: frozenset[str]
    pk: str
    column: str
    m2m: str | None
    other_column: str


_SWEEP_MODELS: dict[str, _SweepModel] = {
    # ``archive_genres`` is an ``editable=False`` many-to-many beside the editable ``genres``.
    "auto-pk-with-m2m": _SweepModel(
        library_models.Book,
        frozenset(
            {
                "id",
                "title",
                "subtitle",
                "circulation_status",
                "shelf",
            },
        ),
        "id",
        "title",
        "archive_genres",
        "subtitle",
    ),
    "auto-pk-with-two-m2m": _SweepModel(
        library_models.Printing,
        frozenset(
            {
                "id",
                "edition",
                "publisher_2",
                "licensor",
                "series",
                "run_size",
            },
        ),
        "id",
        "run_size",
        "co_publishers",
        "edition",
    ),
    "non-auto-pk": _SweepModel(
        library_models.Edition,
        frozenset(
            {
                "isbn_13",
                "isbn_10",
                "imprint",
                "publisher",
                "publisher_2",
            },
        ),
        "isbn_13",
        "imprint",
        None,
        "isbn_10",
    ),
    "mti-child": _SweepModel(
        library_models.LendingDesk,
        frozenset(
            {
                "venue_ptr",
                "name",
                "opened_on",
                "window_count",
                "lead_ticket",
            },
        ),
        "venue_ptr",
        "name",
        None,
        "window_count",
    ),
    "no-m2m": _SweepModel(
        library_models.Branch,
        frozenset(
            {
                "id",
                "name",
                "city",
                "isil",
            },
        ),
        "id",
        "city",
        None,
        "name",
    ),
}


def _sweep_exclude(spec: _SweepModel, excluded: str) -> list[str]:
    """Return the ``Meta.exclude`` list one grid row declares."""
    if excluded == "nothing":
        return []
    if excluded == "column":
        return [spec.column]
    if excluded == "pk":
        return [spec.pk]
    assert spec.m2m is not None
    return [spec.m2m]


_SWEEP_GRID = [
    pytest.param(model_key, excluded, id=f"{model_key}-exclude-{excluded}")
    for model_key, spec in _SWEEP_MODELS.items()
    for excluded in (
        "nothing",
        "column",
        "pk",
        "m2m",
    )
    if excluded != "m2m" or spec.m2m is not None
]


@pytest.mark.parametrize(("model_key", "excluded"), _SWEEP_GRID)
@pytest.mark.parametrize(
    "fields",
    [pytest.param(None, id="exclude-only"), pytest.param("__all__", id="all-fields")],
)
def test_filterset_whole_set_sweep_publishes_the_same_keys_for_both_spellings(
    fields: str | None,
    model_key: str,
    excluded: str,
) -> None:
    """``Meta.exclude`` alone and ``fields = "__all__"`` with it publish one key set.

    The sweep adds the primary key (an MTI child's parent link included) unless
    ``Meta.exclude`` names it, never keeps a many-to-many, and drops every excluded name.
    """
    spec = _SWEEP_MODELS[model_key]
    exclude = _sweep_exclude(spec, excluded)
    meta: dict[str, object] = {"model": spec.model, "exclude": exclude}
    if fields is not None:
        meta["fields"] = fields
    probe = type("SweepProbe", (FilterSet,), {"Meta": type("Meta", (), meta)})

    expected = spec.keys - set(exclude)
    assert set(probe.get_fields()) == expected
    assert set(probe.base_filters) == expected


@pytest.mark.parametrize(
    "name",
    [pytest.param("pk", id="pk-alias"), pytest.param("no_such_field", id="unknown-name")],
)
@pytest.mark.parametrize("model_key", list(_SWEEP_MODELS))
@pytest.mark.parametrize(
    "fields",
    [pytest.param(None, id="exclude-only"), pytest.param("__all__", id="all-fields")],
)
def test_filterset_whole_set_sweep_refuses_an_exclude_name_no_field_carries(
    fields: str | None,
    model_key: str,
    name: str,
) -> None:
    """An exclude naming no model field is refused at class creation, naming the set.

    A typo would exclude nothing and leave the column it meant filterable; ``"pk"`` is
    not an alias of the primary key's name, so it is no field either.
    """
    spec = _SWEEP_MODELS[model_key]
    meta: dict[str, object] = {"model": spec.model, "exclude": [name]}
    if fields is not None:
        meta["fields"] = fields

    with pytest.raises(ConfigurationError) as excinfo:
        type("SweepProbe", (FilterSet,), {"Meta": type("Meta", (), meta)})
    message = str(excinfo.value)
    assert message.startswith(
        f"FilterSet SweepProbe.Meta.exclude names unknown fields: [{name!r}]. Available: [",
    )
    assert message.endswith(
        f"Exclude only a field of {spec.model.__name__} or a Meta.fields entry.",
    )


@pytest.mark.parametrize("model_key", list(_SWEEP_MODELS))
def test_filterset_explicit_field_list_with_exclude_is_not_swept(model_key: str) -> None:
    """A field list beside ``Meta.exclude`` publishes exactly the listed names it keeps.

    A listed many-to-many stays, no primary key is added, and the excluded name drops out.
    """
    spec = _SWEEP_MODELS[model_key]
    listed = [spec.column, spec.other_column] + ([spec.m2m] if spec.m2m is not None else [])
    meta = {"model": spec.model, "fields": listed, "exclude": [spec.other_column]}
    probe = type("ListProbe", (FilterSet,), {"Meta": type("Meta", (), meta)})

    assert set(probe.get_fields()) == set(listed) - {spec.other_column}


@pytest.mark.parametrize("model_key", list(_SWEEP_MODELS))
def test_filterset_explicit_field_list_excluding_its_pk_answers_as_django_filter(
    model_key: str,
) -> None:
    """A field list naming the primary key and excluding it publishes the rest, as upstream does."""
    spec = _SWEEP_MODELS[model_key]
    meta = {"model": spec.model, "fields": [spec.pk, spec.column], "exclude": [spec.pk]}
    probe = type("ListProbe", (FilterSet,), {"Meta": type("Meta", (), meta)})

    assert set(probe.get_fields()) == {spec.column}


def test_filterset_dict_fields_with_exclude_is_not_swept() -> None:
    """A dict ``Meta.fields`` beside ``Meta.exclude`` publishes its kept keys and no primary key."""

    class DictProbe(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"], "subtitle": ["exact"]}
            exclude = ("subtitle",)

    assert dict(DictProbe.get_fields()) == {"title": ["exact"]}


def _relay_sweep_filters(fields: str | None, exclude: tuple[str, ...]) -> OrderedDict[str, Filter]:
    """The filters a whole-set sweep of ``Book`` excluding ``exclude`` generates under a Relay owner."""
    RelayBookType = _register_relay_target(library_models.Book)
    meta: dict[str, object] = {"model": library_models.Book, "exclude": exclude}
    if fields is not None:
        meta["fields"] = fields
    probe = type("RelaySweepProbe", (FilterSet,), {"Meta": type("Meta", (), meta)})
    probe._owner_definition = RelayBookType.__django_strawberry_definition__
    return probe.get_filters()


_RELAY_SWEEP_KEYS = {
    "id",
    "title",
    "subtitle",
    "circulation_status",
    "shelf",
}


@pytest.mark.parametrize(
    "exclude",
    [
        pytest.param((), id="exclude-nothing"),
        pytest.param(("subtitle",), id="exclude-column"),
    ],
)
@pytest.mark.parametrize(
    "fields",
    [pytest.param(None, id="exclude-only"), pytest.param("__all__", id="all-fields")],
)
def test_filterset_whole_set_sweep_under_a_relay_owner_keeps_the_pk_global_id(
    fields: str | None,
    exclude: tuple[str, ...],
) -> None:
    """Under a Relay owner the swept primary key is the GlobalID filter."""
    generated = _relay_sweep_filters(fields, exclude)

    assert set(generated) == _RELAY_SWEEP_KEYS - set(exclude)
    assert type(generated["id"]) is GlobalIDFilter


@pytest.mark.parametrize(
    "fields",
    [pytest.param(None, id="exclude-only"), pytest.param("__all__", id="all-fields")],
)
def test_filterset_whole_set_sweep_under_a_relay_owner_drops_an_excluded_pk(
    fields: str | None,
) -> None:
    """Under a Relay owner an excluded primary key publishes no GlobalID filter."""
    generated = _relay_sweep_filters(fields, ("id",))

    assert set(generated) == _RELAY_SWEEP_KEYS - {"id"}


@pytest.mark.parametrize(
    "fields",
    [pytest.param(None, id="exclude-only"), pytest.param("__all__", id="all-fields")],
)
def test_related_filter_flattens_a_whole_set_sweep_target_alike_for_both_spellings(
    fields: str | None,
) -> None:
    """A ``RelatedFilter`` into an exclude-only set flattens the ``"__all__"`` keys.

    The target's swept primary key becomes a flat ``books__id`` key and no many-to-many
    leaf reaches the parent.
    """
    meta: dict[str, object] = {"model": library_models.Book, "exclude": ("subtitle",)}
    if fields is not None:
        meta["fields"] = fields
    child = type("SweptBookFilter", (FilterSet,), {"Meta": type("Meta", (), meta)})

    class SweptShelfFilter(FilterSet):
        books = RelatedFilter(child, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    assert set(SweptShelfFilter.get_filters()) == {
        "code",
        "books",
        "books__id",
        "books__title",
        "books__circulation_status",
        "books__shelf",
    }


def test_filterset_get_fields_does_not_alter_explicit_dict_meta() -> None:
    class ItemFilter(FilterSet):
        class Meta:
            model = Item
            fields = {"name": ["exact"]}

    fields = ItemFilter.get_fields()
    # Explicit dict is returned by `super().get_fields()` unchanged.
    assert set(fields.keys()) == {"name"}


def test_filterset_get_fields_rejects_one_shot_iterator_at_class_creation() -> None:
    """``Meta.fields`` as a one-shot iterator fails closed at class creation.

    ``FilterSetOptions`` stores the declaration verbatim and upstream
    ``get_fields`` consumes it into a fresh ``OrderedDict`` per call, so a
    generator expands correctly ONCE and then silently re-expands to an EMPTY
    field map on every later pass -- exactly the divergence the
    lazy-``RelatedFilter`` re-expansion exists to serve
    (``should_cache_expansion`` refuses the first cache write while a string
    target is unresolved). The gate fires BEFORE the first consumption, so the
    declaration is rejected at the metaclass instead of diverging at
    finalization time. Mirrors the order family's ``_expand_meta_fields`` gate.
    """
    with pytest.raises(ConfigurationError) as excinfo:

        @definition_raises
        class ShelfFilter(FilterSet):
            class Meta:
                model = library_models.Shelf
                fields = (f for f in ["code"])

    message = str(excinfo.value)
    assert "ShelfFilter" in message
    assert "Meta.fields" in message
    # The message names what was RECEIVED and enumerates what IS accepted, so
    # it never describes a wider contract than the gate enforces.
    assert "generator" in message
    assert "'__all__', a lookup-bag dict, or a re-readable collection of field names" in message
    assert "dict keys/values" in message
    assert "not a one-shot iterator or generator" in message


def test_filterset_get_fields_rejects_builtin_iterator_too() -> None:
    with pytest.raises(ConfigurationError):

        @definition_raises
        class ShelfFilter(FilterSet):
            class Meta:
                model = library_models.Shelf
                fields = iter(["code"])


def test_filterset_fields_alias_carried_generator_hits_the_gate() -> None:
    """An alias-carried one-shot ``filter_fields`` iterator hits the re-readability gate.

    ``filter_fields`` promotes onto ``Meta.fields`` at the metaclass, so the alias
    carries the same one-shot iterator the gate refuses.
    """
    with pytest.raises(ConfigurationError):

        @definition_raises
        class ShelfFilter(FilterSet):
            class Meta:
                model = library_models.Shelf
                filter_fields = (f for f in ["code"])


@pytest.mark.parametrize("declared_fields", ["__all__", ["title"], {"title": ["exact"]}])
def test_filterset_rejects_an_abstract_model_at_class_build(declared_fields: object) -> None:
    """An abstract ``Meta.model`` fails at the class statement, naming the model.

    django-filter resolves every generated lookup through the model's default
    manager, which an abstract model does not have, so each ``Meta.fields`` shape
    would otherwise die in ``resolve_field`` with an ``AttributeError`` on ``None``.
    """
    with pytest.raises(ConfigurationError, match=r"Meta.model TitledEntry is an abstract model"):

        @definition_raises
        class TitledEntryFilter(FilterSet):
            class Meta:
                model = library_models.TitledEntry
                fields = declared_fields


# Every ``Shelf`` field ``fields = "__all__"`` reads.
_SHELF_ALL_FIELDS = {
    "code",
    "code_length",
    "topic",
    "topic_length",
    "condition",
    "tier",
    "branch",
    "id",
}


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        pytest.param({"fields": ["code"]}, {"code"}, id="list"),
        pytest.param({"fields": ("code",)}, {"code"}, id="tuple"),
        pytest.param({"fields": {"code"}}, {"code"}, id="set"),
        pytest.param({"fields": frozenset({"code"})}, {"code"}, id="frozenset"),
        pytest.param({"fields": {"code": ["exact"]}}, {"code"}, id="mapping"),
        pytest.param({"fields": "__all__"}, _SHELF_ALL_FIELDS, id="all"),
        pytest.param(
            {"exclude": ["code"]},
            {
                "code_length",
                "topic",
                "topic_length",
                "condition",
                "tier",
                "branch",
                "id",
            },
            id="exclude-only",
        ),
    ],
)
def test_filterset_get_fields_re_readables_still_expand(
    meta: dict[str, object],
    expected: set[str],
) -> None:
    """Each supported re-readable field declaration expands consistently on repeated reads."""
    probe = type(
        "ReadableShelfFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": library_models.Shelf, **meta})},
    )
    first = probe.get_fields()
    assert probe.get_fields() == first
    assert set(first) == expected


@pytest.mark.parametrize(
    "shape",
    ["keys-view", "custom-collection"],
    ids=["keys-view", "custom-collection"],
)
def test_filterset_accepts_a_computed_re_readable_collection(shape: str) -> None:
    """A ``dict`` view or a custom ``Collection`` is a legal declaration.

    The contract is re-readability, not membership of a builtin allow-list: a
    consumer computing ``Meta.fields`` from a mapping's keys or from a project
    container holds the field names just as a list does, so the expansion
    re-runs to the same result and the declaration must be accepted.
    """

    class _NameSet:
        def __init__(self, *names: str) -> None:
            super().__init__()
            self._names = names

        def __iter__(self) -> Iterator[str]:
            return iter(self._names)

        def __len__(self) -> int:
            return len(self._names)

        def __contains__(self, item: object) -> bool:
            return item in self._names

    fields = {"code": ["exact"]}.keys() if shape == "keys-view" else _NameSet("code")
    probe = type(
        "ComputedShelfFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": library_models.Shelf, "fields": fields})},
    )
    assert set(probe.get_fields()) == {"code"}
    assert set(probe.get_fields()) == {"code"}


def _category_filter_with_exclude(exclude: Callable[[], object]) -> type[FilterSet]:
    """Build a ``Category`` FilterSet whose only declaration is ``Meta.exclude``."""
    meta = type("Meta", (), {"model": Category, "exclude": exclude()})
    return type("ExcludeProbeFilter", (FilterSet,), {"Meta": meta})


@pytest.mark.parametrize(
    ("exclude", "received"),
    [
        pytest.param(lambda: (n for n in ["is_private"]), "generator", id="generator"),
        pytest.param(lambda: iter(["is_private"]), "list_iterator", id="iter"),
        pytest.param(lambda: map(str, ["is_private"]), "map", id="map"),
        pytest.param(lambda: "is_private", "str", id="bare-str"),
        pytest.param(lambda: gettext_lazy("is_private"), "__proxy__", id="lazy-str"),
        pytest.param(lambda: gettext_lazy("is_priv"), "__proxy__", id="lazy-str-substring"),
    ],
)
def test_filterset_rejects_a_meta_exclude_that_cannot_be_re_read(
    exclude: Callable[[], object],
    received: str,
) -> None:
    """A one-shot or bare-string ``Meta.exclude`` fails closed at class creation.

    Upstream ``get_fields`` keeps a field when ``f not in exclude``: a one-shot
    exclude is exhausted by the first membership test, so every later field
    (the excluded column included) would become a client-queryable filter, and
    a bare string answers by substring. Both are refused before upstream reads
    the declaration, naming ``Meta.exclude``. A lazy translation string is a
    bare string whose proxy class is no ``str``: it would drop ``is_private``
    as the name it spells and exclude nothing as a substring of one, so it is
    refused as the plain string is.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        _category_filter_with_exclude(exclude)

    message = str(excinfo.value)
    assert message.startswith(
        "FilterSet ExcludeProbeFilter.Meta.exclude must be a re-readable collection of "
        f"field names; got {received} (",
    )
    assert message.endswith("not a one-shot iterator or generator, and not a bare string.")


@pytest.mark.parametrize(
    "exclude",
    [
        pytest.param(["is_private"], id="list"),
        pytest.param(("is_private",), id="tuple"),
        pytest.param({"is_private"}, id="set"),
        pytest.param(frozenset({"is_private"}), id="frozenset"),
        pytest.param({"is_private": None}.keys(), id="dict-keys"),
        pytest.param({"field": "is_private"}.values(), id="dict-values"),
        pytest.param(SimpleLazyObject(lambda: ["is_private"]), id="lazy-list"),
    ],
)
def test_filterset_meta_exclude_re_readable_collection_drops_the_column(exclude: object) -> None:
    """Every re-readable ``Meta.exclude`` keeps the excluded column out of ``base_filters``."""
    probe = _category_filter_with_exclude(lambda: exclude)

    assert "is_private" not in probe.base_filters
    assert "name" in probe.base_filters
    # A second expansion reads the same declaration to the same field map.
    assert "is_private" not in probe.get_fields()


def test_filterset_meta_fields_lazy_translation_string_reads_as_the_plain_string() -> None:
    """A lazy translation ``Meta.fields`` takes the text exemption the plain string takes.

    ``"__all__"`` spelled lazily is the whole-set sweep, and any other lazy string
    reaches django-filter's own ``TypeError`` for a bare-string ``Meta.fields``,
    exactly as the plain string it stands for does.
    """
    swept = _category_filter_with_meta(fields=gettext_lazy("__all__"))
    plain = _category_filter_with_meta(fields="__all__")
    assert set(swept.base_filters) == set(plain.base_filters)

    with pytest.raises(TypeError) as lazy_error:
        _category_filter_with_meta(fields=gettext_lazy("name"))
    with pytest.raises(TypeError) as plain_error:
        _category_filter_with_meta(fields="name")
    assert str(lazy_error.value) == str(plain_error.value)


def test_filterset_meta_exclude_accepts_a_listed_path() -> None:
    """A ``Meta.fields`` path is a legal ``Meta.exclude`` name though it is no model field.

    Upstream excludes a listed path before it resolves it, so the exclude removes it.
    """
    probe = type(
        "ExcludeNamesFilter",
        (FilterSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": Category, "fields": ["name", "items__name"], "exclude": ["items__name"]},
            ),
        },
    )

    assert set(probe.get_fields()) == {"name"}
    assert set(probe.base_filters) == {"name"}


def _declared_exclude_parent() -> type[FilterSet]:
    """Return a ``Category`` set declaring a filter and a ``RelatedFilter`` for a child to inherit."""
    item_filter = type(
        "ItemExcludeProbeFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": Item, "fields": ["name"]})},
    )
    return type(
        "DeclaredParentFilter",
        (FilterSet,),
        {
            "search": CharFilter(field_name="name"),
            "items": RelatedFilter(item_filter, field_name="items"),
            "Meta": type("Meta", (), {"model": Category, "fields": ["name"]}),
        },
    )


@pytest.mark.parametrize(
    "shape",
    [
        "own filter",
        "own filter over a model field",
        "inherited filter",
        "inherited related filter",
    ],
)
def test_filterset_meta_exclude_refuses_a_declared_name(shape: str) -> None:
    """An exclude naming a declared filter fails at class creation, naming the remedy.

    django-filter publishes every declared filter whatever ``Meta.exclude`` says, so the
    exclude would remove nothing and leave the filter it meant published; a declaration
    over a model field's own name is no exception. The remedy is DRF's: remove the
    declaration, or disable an inherited one with ``name = None``.
    """
    base: type[FilterSet] = FilterSet
    attrs: dict[str, object] = {}
    meta: dict[str, object] = {"model": Category, "fields": ["name"]}
    if shape == "own filter":
        attrs["search"] = CharFilter(field_name="name")
        name = "search"
    elif shape == "own filter over a model field":
        attrs["name"] = CharFilter(field_name="name", lookup_expr="icontains")
        meta["fields"] = "__all__"
        name = "name"
    else:
        base = _declared_exclude_parent()
        name = "search" if shape == "inherited filter" else "items"
    meta["exclude"] = [name]

    with pytest.raises(ConfigurationError) as excinfo:
        type("DeclaredExcludeFilter", (base,), {**attrs, "Meta": type("Meta", (), meta)})
    assert str(excinfo.value) == (
        f"FilterSet DeclaredExcludeFilter.Meta.exclude names declared filters: [{name!r}]. "
        "An exclude never removes a declaration: remove it, or disable an inherited one with "
        f"`{name} = None` in the class body."
    )


def test_filterset_meta_exclude_accepts_the_field_name_of_a_tombstoned_declaration() -> None:
    """A declaration disabled with ``name = None`` is no declaration, so its field excludes."""
    parent = type(
        "OverrideParentFilter",
        (FilterSet,),
        {
            "name": CharFilter(field_name="name", lookup_expr="icontains"),
            "Meta": type("Meta", (), {"model": Category, "fields": ["name", "description"]}),
        },
    )
    child = type(
        "TombstoneChildFilter",
        (parent,),
        {
            "name": None,
            "Meta": type(
                "Meta",
                (),
                {"model": Category, "fields": ["name", "description"], "exclude": ["name"]},
            ),
        },
    )

    assert set(child.base_filters) == {"description"}


_NON_STRING_ENTRIES = [
    pytest.param(None, "NoneType (None)", id="none"),
    pytest.param(b"name", "bytes (b'name')", id="bytes"),
    pytest.param(7, "int (7)", id="int"),
    pytest.param(("name",), "tuple (('name',))", id="tuple"),
]


def _non_string_entry_meta(shape: str, entry: object) -> dict[str, object]:
    """Return the ``Meta`` declarations one non-string-entry row builds around ``entry``."""
    if shape == "exclude":
        return {"exclude": [entry]}
    if shape == "all-exclude":
        return {"fields": "__all__", "exclude": ["name", entry]}
    if shape == "fields-list":
        return {"fields": ["name", entry]}
    return {"fields": {"name": ["exact"], entry: ["exact"]}}


@pytest.mark.parametrize(("entry", "received"), _NON_STRING_ENTRIES)
@pytest.mark.parametrize(
    ("shape", "attr"),
    [
        pytest.param("exclude", "exclude", id="exclude"),
        pytest.param("all-exclude", "exclude", id="all-exclude"),
        pytest.param("fields-list", "fields", id="fields-list"),
        pytest.param("fields-dict", "fields", id="fields-dict"),
    ],
)
def test_filterset_meta_refuses_a_non_string_field_name_entry(
    shape: str,
    attr: str,
    entry: object,
    received: str,
) -> None:
    """A ``Meta.fields`` / ``Meta.exclude`` entry that is no string fails closed by name.

    In an exclude it would match no field (a silent no-op); in a field list it would reach
    upstream as a raw ``AttributeError`` / ``TypeError``. The gate is the order family's.
    """
    declared = _non_string_entry_meta(shape, entry)

    with pytest.raises(ConfigurationError) as excinfo:
        _category_filter_with_meta(**declared)
    assert str(excinfo.value) == (
        f"FilterSet MetaProbeFilter.Meta.{attr} entries must be field-name strings; "
        f"got {received}."
    )


_MALFORMED_LOOKUP_VALUE_PREFIX = "FilterSet MetaProbeFilter.Meta.fields['name']"


_NOT_A_LOOKUP_BAG = " must be '__all__' or a re-readable collection of lookup-name strings; got "


_NOT_A_LOOKUP_NAME = " entries must be lookup-name strings; got "


@pytest.mark.parametrize(
    ("lookups", "message"),
    [
        pytest.param([1], f"{_NOT_A_LOOKUP_NAME}int (1).", id="int-member"),
        pytest.param([None], f"{_NOT_A_LOOKUP_NAME}NoneType (None).", id="none-member"),
        pytest.param([b"exact"], f"{_NOT_A_LOOKUP_NAME}bytes (b'exact').", id="bytes-member"),
        pytest.param([["exact"]], f"{_NOT_A_LOOKUP_NAME}list (['exact']).", id="list-member"),
        pytest.param(None, f"{_NOT_A_LOOKUP_BAG}NoneType (None).", id="none"),
        pytest.param("exact", f"{_NOT_A_LOOKUP_BAG}str ('exact').", id="bare-str"),
        pytest.param(
            gettext_lazy("exact"),
            f"{_NOT_A_LOOKUP_BAG}__proxy__ ('exact').",
            id="bare-lazy",
        ),
        pytest.param(
            [gettext_lazy("exact")],
            f"{_NOT_A_LOOKUP_NAME}__proxy__ ('exact').",
            id="lazy-member",
        ),
    ],
)
def test_filterset_meta_refuses_a_malformed_lookup_value(lookups: object, message: str) -> None:
    """A lookup-bag value that is no ``"__all__"`` or lookup-name collection fails closed by name.

    django-filter walks the value as the field's lookups: a bare string letter by letter
    (``"exact"`` becomes the unsupported lookup ``"e"``) and a non-string member into a raw
    ``TypeError``. ``test_filterset_meta_refuses_a_one_shot_lookup_value_naming_its_kind``
    holds the one-shot iterators.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        _category_filter_with_meta(fields={"name": lookups})
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == _MALFORMED_LOOKUP_VALUE_PREFIX + message


@pytest.mark.parametrize(
    ("lookups", "kind"),
    [
        pytest.param((lookup for lookup in ["exact"]), "generator", id="generator"),
        pytest.param(iter(["exact"]), "list_iterator", id="iterator"),
    ],
)
def test_filterset_meta_refuses_a_one_shot_lookup_value_naming_its_kind(
    lookups: object,
    kind: str,
) -> None:
    """A one-shot iterator lookup bag fails closed naming its kind and its own repr.

    django-filter would walk it once, publishing no filters on every later expansion.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        _category_filter_with_meta(fields={"name": lookups})
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        f"{_MALFORMED_LOOKUP_VALUE_PREFIX}{_NOT_A_LOOKUP_BAG}{kind} ({lookups!r})."
    )


def test_filterset_meta_admits_a_lazy_all_lookup_value() -> None:
    """A lazy translation string spelling ``"__all__"`` is the per-field shorthand it spells."""
    lazy_filter = _category_filter_with_meta(fields={"name": gettext_lazy("__all__")})
    plain_filter = _category_filter_with_meta(fields={"name": "__all__"})
    assert list(lazy_filter.get_filters()) == list(plain_filter.get_filters())
    assert "name" in lazy_filter.get_filters()


_META_KEY_REFUSALS: dict[str, tuple[object, str]] = {
    "unknown key": (
        type("Meta", (), {"model": Category, "fields": ["name"], "bogus": True}),
        "FilterSet MetaKeyFilter.Meta has unknown keys: ['bogus'].",
    ),
    "misspelt fields": (
        type("Meta", (), {"model": Category, "fields": ["name"], "fiels": ["name"]}),
        "FilterSet MetaKeyFilter.Meta has unknown keys: ['fiels'].",
    ),
    "key the package does not apply": (
        type("Meta", (), {"model": Category, "fields": ["name"], "search_fields": ["name"]}),
        "FilterSet MetaKeyFilter.Meta has unknown keys: ['search_fields'].",
    ),
    "non-class Meta": (
        SimpleNamespace(model=Category, fields=["name"]),
        "FilterSet MetaKeyFilter.Meta must be a class; got namespace(",
    ),
}


@pytest.mark.parametrize("shape", list(_META_KEY_REFUSALS))
def test_filterset_meta_refuses_an_unknown_key_at_class_creation(shape: str) -> None:
    """An own ``Meta`` declaring a key a filterset does not read fails at class creation.

    django-filter ignores a key its options object does not store, so a typo would
    narrow nothing. The guard is the one every write flavor runs.
    """
    meta, message = _META_KEY_REFUSALS[shape]

    with pytest.raises(ConfigurationError) as excinfo:
        type("MetaKeyFilter", (FilterSet,), {"Meta": meta})
    assert str(excinfo.value).startswith(message)


def test_filterset_meta_accepts_every_key_django_filter_reads_and_the_fields_synonym() -> None:
    """Every ``FilterSetOptions`` key and ``filter_fields`` build; the audited set is pinned.

    The allowed set is asked of upstream's options object; the literal below is the set
    audited across the supported django-filter range, so a key upstream adds fails here
    until it is audited.
    """
    assert {
        "model",
        "fields",
        "exclude",
        "filter_overrides",
        "form",
        "unknown_field_behavior",
        "filter_fields",
    } == sets_module._ALLOWED_FILTERSET_META_KEYS

    probe = type(
        "EveryKeyFilter",
        (FilterSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": Category,
                    "filter_fields": ["name"],
                    "exclude": ["description"],
                    "filter_overrides": {},
                    "form": forms.Form,
                    "unknown_field_behavior": UnknownFieldBehavior.RAISE,
                },
            ),
        },
    )

    assert set(probe.base_filters) == {"name"}


@pytest.mark.parametrize(
    ("meta", "declaration"),
    [
        pytest.param({"fields": "__all__"}, "Meta.fields = '__all__'", id="all-fields"),
        pytest.param(
            {"exclude": ["name"]},
            "Meta.exclude without Meta.fields (the '__all__' sweep minus exclude)",
            id="exclude-only",
        ),
        pytest.param(
            {"exclude": []},
            "Meta.exclude without Meta.fields (the '__all__' sweep minus exclude)",
            id="empty-exclude",
        ),
    ],
)
@pytest.mark.parametrize("related", [False, True], ids=["plain", "with-related-filter"])
def test_filterset_model_less_sweep_is_refused_by_name_and_a_subclass_supplies_the_model(
    meta: dict[str, object],
    declaration: str,
    *,
    related: bool,
) -> None:
    """A model-less sweep raises ``ConfigurationError`` naming the set, never upstream's crash.

    The refusal runs where the sweep is expanded, so the model-less base still builds and
    a subclass whose ``Meta`` adds ``Meta.model`` sweeps that model.
    """
    attrs: dict[str, object] = {"Meta": type("Meta", (), meta)}
    if related:
        item_filter = type(
            "ItemProbeFilter",
            (FilterSet,),
            {"Meta": type("Meta", (), {"model": Item, "fields": ["name"]})},
        )
        attrs["items"] = RelatedFilter(item_filter, field_name="items")
    base = type("ModelLessSweepFilter", (FilterSet,), attrs)

    with pytest.raises(ConfigurationError) as excinfo:
        base.get_fields()
    assert str(excinfo.value) == (
        f"ModelLessSweepFilter.{declaration} requires Meta.model so the filter field names "
        "can be derived from model._meta.get_fields()."
    )

    base_meta = introspection.mro_attr(base, "Meta")
    assert is_class(base_meta)
    child = type(
        "ModelSweepFilter",
        (base,),
        {"Meta": type("Meta", (base_meta,), {"model": Category})},
    )
    fields = child.get_fields()
    assert "id" in fields
    assert ("name" in fields) is (meta.get("exclude") != ["name"])


def _category_filter_with_meta(**meta: object) -> type[FilterSet]:
    """Build a ``Category`` FilterSet over the given ``Meta`` declarations."""
    return type(
        "MetaProbeFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": Category, **meta})},
    )


_Namer: TypeAlias = Callable[[str], str]


class _StrSubclassMetaShape(NamedTuple):
    """One ``Meta`` spelling a ``str``-subclass name and the filter it must generate and apply."""

    meta: Callable[[_Namer], dict[str, object]]
    applied: str  # the generated filter the row applies
    lookup: str  # its operator-bag key in the filter input
    absent: frozenset[str] = frozenset()  # model fields the declaration must NOT generate


def _meta_list(n: _Namer) -> dict[str, object]:
    return {"fields": [n("name")]}


def _meta_tuple(n: _Namer) -> dict[str, object]:
    return {"fields": (n("name"),)}


def _meta_set(n: _Namer) -> dict[str, object]:
    return {"fields": {n("name")}}


def _meta_dict_key(n: _Namer) -> dict[str, object]:
    return {"fields": {n("name"): ["exact", "icontains"]}}


def _meta_dict_lookup(n: _Namer) -> dict[str, object]:
    return {"fields": {"name": [n("icontains")]}}


def _meta_dict_all(n: _Namer) -> dict[str, object]:
    return {"fields": {"name": n("__all__")}}


def _meta_alias(n: _Namer) -> dict[str, object]:
    return {"filter_fields": [n("name")]}


def _meta_all(n: _Namer) -> dict[str, object]:
    return {"fields": n("__all__")}


def _meta_exclude(n: _Namer) -> dict[str, object]:
    return {"fields": "__all__", "exclude": [n("name")]}


def _meta_exclude_view(n: _Namer) -> dict[str, object]:
    return {"fields": "__all__", "exclude": {n("name"): None}.keys()}


_STR_SUBCLASS_FILTER_SHAPES: dict[str, _StrSubclassMetaShape] = {
    "list": _StrSubclassMetaShape(_meta_list, "name", "exact"),
    "tuple": _StrSubclassMetaShape(_meta_tuple, "name", "exact"),
    "set": _StrSubclassMetaShape(_meta_set, "name", "exact"),
    "dict key": _StrSubclassMetaShape(_meta_dict_key, "name__icontains", "i_contains"),
    "dict lookup value": _StrSubclassMetaShape(_meta_dict_lookup, "name__icontains", "i_contains"),
    "dict per-field __all__": _StrSubclassMetaShape(
        _meta_dict_all,
        "name__icontains",
        "i_contains",
    ),
    "filter_fields alias": _StrSubclassMetaShape(_meta_alias, "name", "exact"),
    "top-level __all__": _StrSubclassMetaShape(_meta_all, "name", "exact"),
    "exclude": _StrSubclassMetaShape(
        _meta_exclude,
        "description",
        "exact",
        absent=frozenset({"name"}),
    ),
    "exclude dict view": _StrSubclassMetaShape(
        _meta_exclude_view,
        "description",
        "exact",
        absent=frozenset({"name"}),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_STR_SUBCLASS_FILTER_SHAPES))
def test_filterset_meta_names_a_field_through_a_str_subclass_by_its_text(
    shape: str,
    kind: str,
) -> None:
    """A ``str``-subclass name in ``Meta.fields`` / ``filter_fields`` / ``Meta.exclude`` is its text.

    Every generated filter is keyed by plain ``str`` and carries a plain ``str``
    ``field_name`` / ``lookup_expr``, the filter applies to the rows its text
    names, an excluded name is excluded, and no dunder of the subclass runs.
    """
    services.seed_data(1)
    category = Category.objects.order_by("pk").first()
    assert category is not None
    spec = _STR_SUBCLASS_FILTER_SHAPES[shape]
    calls: list[str] = []
    meta = type(
        "Meta",
        (),
        {"model": Category, **spec.meta(lambda text: str_subclass_name(kind, text, calls))},
    )
    calls.clear()

    probe = type("StrSubclassProbe", (FilterSet,), {"Meta": meta, "__module__": __name__})
    filters = probe.get_filters()
    assert issubclass(probe, FilterSet)
    value = category.description if spec.applied == "description" else category.name
    head = spec.applied.split("__", maxsplit=1)[0]
    rows = probe.apply_sync({head: {spec.lookup: value}}, Category.objects.all(), _make_info())

    assert calls == []
    assert all(type(name) is str for name in filters)
    generated = [fltr for fltr in filters.values() if fltr.field_name is not None]
    assert generated
    assert all(type(fltr.field_name) is str for fltr in generated)
    assert all(type(fltr.lookup_expr) is str for fltr in generated)
    assert spec.applied in filters
    assert spec.absent & filters.keys() == set()
    expected = Category.objects.filter(**{spec.applied: value}).order_by("pk")
    assert expected.exists()
    assert list(rows.order_by("pk")) == list(expected)


class _FieldNames:
    """Field names behind ``__iter__`` / ``__len__`` / ``__contains__``, with no ``list`` / ``tuple`` base.

    A ``collections.abc.Collection`` by structure only (it does not subclass it).
    """

    def __init__(self, *names: str) -> None:
        super().__init__()
        self._names = names

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)

    def __contains__(self, item: object) -> bool:
        return item in self._names


def _declared_filter_probe_error(fields: object) -> str:
    """The error declaring a set with a ``custom`` declared filter named in ``fields`` raises."""
    meta = type("Meta", (), {"model": Category, "fields": fields})
    namespace = {"custom": CharFilter(field_name="name"), "Meta": meta, "__module__": __name__}
    with pytest.raises(TypeError, match="must not contain non-model field names") as exc_info:
        _ = type("DeclaredInFieldsProbe", (FilterSet,), namespace)
    return str(exc_info.value)


_DECLARED_NAME_COLLECTIONS: dict[str, Callable[[_Namer], object]] = {
    "custom Collection": lambda n: _FieldNames(n("name"), "custom"),
    "dict_keys": lambda n: {n("name"): None, "custom": None}.keys(),
}


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_DECLARED_NAME_COLLECTIONS))
def test_a_str_subclass_name_keeps_a_collection_out_of_the_declared_filter_allowance(
    shape: str,
    kind: str,
) -> None:
    """Reading the names as plain text never changes which declared filters ``Meta.fields`` may name.

    django-filter lets a ``list`` / ``tuple`` ``Meta.fields`` name a declared
    filter and refuses one in any other collection. A collection holding a
    ``str``-subclass name is refused exactly as its plain twin is: the plain-text
    copy is no ``list`` / ``tuple`` either.
    """
    calls: list[str] = []
    declare = _DECLARED_NAME_COLLECTIONS[shape]
    fields = declare(lambda text: str_subclass_name(kind, text, calls))
    calls.clear()

    assert _declared_filter_probe_error(fields) == _declared_filter_probe_error(declare(str))
    assert calls == []


def test_a_str_enum_class_meta_fields_is_refused_a_declared_filter_like_a_collection() -> None:
    """A ``StrEnum`` class as ``Meta.fields`` is a collection of its members' text, not a list."""
    names = STR_ENUM("FieldNames", {"NAME": "name", "CUSTOM": "custom"})

    assert _declared_filter_probe_error(names) == _declared_filter_probe_error(
        _FieldNames("name", "custom"),
    )


class _CanonicalOrderRow(NamedTuple):
    """One unordered ``Meta`` declaration and the order it must expand in."""

    meta: dict[str, object]
    # ``(field name, lookups)`` in the expected order: each lookup a ``base_filters`` entry.
    expected: list[tuple[str, list[str]]]


_RowBuilder: TypeAlias = Callable[[], _CanonicalOrderRow]


def _names_meta(key: str, kind: type[set[str] | frozenset[str]]) -> _RowBuilder:
    def build() -> _CanonicalOrderRow:
        names = scrambled(kind, CATEGORY_COLUMNS)
        return _CanonicalOrderRow(
            {key: names},
            [(name, ["exact"]) for name in canonical_order(names)],
        )

    return build


def _excluded_meta() -> _CanonicalOrderRow:
    kept = tuple(name for name in CATEGORY_COLUMNS if name != "updated_date")
    names = scrambled(set, kept, drop=("updated_date",))
    return _CanonicalOrderRow(
        {"fields": names, "exclude": {"updated_date"}},
        [(name, ["exact"]) for name in canonical_order(names) if name != "updated_date"],
    )


def _lookup_set_meta() -> _CanonicalOrderRow:
    lookups = scrambled(set, NAME_LOOKUPS)
    return _CanonicalOrderRow(
        {"fields": {"name": lookups, "description": ["exact"]}},
        [("name", canonical_order(lookups)), ("description", ["exact"])],
    )


_CANONICAL_ORDER_ROWS: dict[str, _RowBuilder] = {
    "fields set": _names_meta("fields", set),
    "fields frozenset": _names_meta("fields", frozenset),
    "filter_fields set": _names_meta("filter_fields", set),
    "filter_fields frozenset": _names_meta("filter_fields", frozenset),
    "set beside a set exclude": _excluded_meta,
    "set of lookups in a dict": _lookup_set_meta,
}


@pytest.mark.parametrize("row", list(_CANONICAL_ORDER_ROWS))
def test_unordered_meta_fields_canonicalize_the_private_table_without_rewriting_meta(
    row: str,
) -> None:
    """Unordered Meta declarations sort the private filter table without replacing their original value.

    Actual GraphQL field and lookup order is owned by
    test_filter_publication_api.py.
    """
    declared, expected = _CANONICAL_ORDER_ROWS[row]()
    name = "CanonicalOrder" + "".join(word.title() for word in row.replace("_", " ").split())
    meta = type("Meta", (), {"model": Category, **declared})
    probe = type(name, (FilterSet,), {"Meta": meta, "__module__": __name__})
    assert issubclass(probe, FilterSet)

    assert list(probe.base_filters) == [
        field if lookup == "exact" else f"{field}__{lookup}"
        for field, lookups in expected
        for lookup in lookups
    ]
    assert read_attr(read_attr(probe, "_meta"), "fields") is next(iter(declared.values()))


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        pytest.param(
            ["updated_date", "name", "is_private"],
            ["updated_date", "name", "is_private"],
            id="list",
        ),
        pytest.param(
            ("updated_date", "name", "is_private"),
            ["updated_date", "name", "is_private"],
            id="tuple",
        ),
        pytest.param(
            {"name": ["istartswith", "exact", "icontains"]},
            ["name__istartswith", "name", "name__icontains"],
            id="dict of lists",
        ),
    ],
)
def test_an_ordered_meta_fields_keeps_its_declared_order(
    fields: object,
    expected: list[str],
) -> None:
    """Positive control: a declaration out of canonical order but ordered is expanded as declared."""
    meta = type("Meta", (), {"model": Category, "fields": fields})
    probe = type("DeclaredOrderProbe", (FilterSet,), {"Meta": meta, "__module__": __name__})
    assert issubclass(probe, FilterSet)

    assert list(probe.base_filters) == expected
    assert read_attr(read_attr(probe, "_meta"), "fields") is fields


@pytest.mark.parametrize("kind", [set, frozenset])
def test_an_unordered_meta_fields_stays_out_of_the_declared_filter_allowance(
    kind: Callable[[Iterable[str]], Collection[str]],
) -> None:
    """The canonical reorder never turns a set into the ``list`` django-filter lets name a declared filter."""
    assert "'Meta.fields' must not contain non-model field names: custom" in (
        _declared_filter_probe_error(kind(["name", "custom"]))
    )


_Wrap: TypeAlias = Callable[[Callable[[], object]], object]


def _lazy_meta_outcome(meta: dict[str, object]) -> object:
    """The filters a set with a ``custom`` declared filter generates from ``meta``, or its error text."""
    namespace = {
        "custom": CharFilter(field_name="name"),
        "Meta": type("Meta", (), {"model": Category, **meta}),
        "__module__": __name__,
    }
    try:
        probe = type("LazyMetaProbe", (FilterSet,), namespace)
    except TypeError as exc:
        return str(exc)
    assert issubclass(probe, FilterSet)
    return {
        name: (type(fltr).__name__, fltr.field_name, fltr.lookup_expr)
        for name, fltr in probe.base_filters.items()
    }


_LAZY_FILTER_META: dict[str, Callable[[_Wrap], dict[str, object]]] = {
    "fields list": lambda w: {"fields": w(lambda: ["name", "custom"])},
    "fields tuple": lambda w: {"fields": w(lambda: ("name", "custom"))},
    "fields set": lambda w: {"fields": w(lambda: {"name", "custom"})},
    "fields frozenset": lambda w: {"fields": w(lambda: frozenset({"name", "custom"}))},
    "fields set of model names": lambda w: {"fields": w(lambda: {"name", "is_private"})},
    "fields dict": lambda w: {"fields": w(lambda: {"name": ["exact", "icontains"]})},
    "fields dict lazy lookups": lambda w: {"fields": {"name": w(lambda: ["exact", "in"])}},
    "fields str-enum member": lambda w: {
        "fields": w(lambda: [STR_ENUM("Names", {"NAME": "name"})["NAME"], "custom"]),
    },
    "fields nested lazy": lambda w: {"fields": w(lambda: w(lambda: ["name", "custom"]))},
    "filter_fields alias": lambda w: {"filter_fields": w(lambda: ["name"])},
    "exclude list": lambda w: {"exclude": w(lambda: ["name"])},
    "exclude tuple": lambda w: {"exclude": w(lambda: ("name",))},
    "exclude set": lambda w: {"exclude": w(lambda: {"name"})},
    "exclude frozenset": lambda w: {"exclude": w(lambda: frozenset({"name"}))},
}


@pytest.mark.parametrize("shape", list(_LAZY_FILTER_META))
def test_filterset_reads_a_lazy_meta_declaration_as_the_object_it_stands_for(shape: str) -> None:
    """A ``SimpleLazyObject`` ``Meta.fields`` / ``filter_fields`` / ``Meta.exclude`` is its target.

    Each lazy declaration generates exactly the filters its evaluated twin does,
    and django-filter's declared-filter allowance (a ``list`` / ``tuple`` may name
    a declared filter, any other collection may not) answers as it does for the
    twin.
    """
    meta = _LAZY_FILTER_META[shape]

    assert _lazy_meta_outcome(meta(SimpleLazyObject)) == _lazy_meta_outcome(
        meta(lambda target: target()),
    )


def test_filter_for_field_on_a_model_less_set_adds_no_fan_out_distinct() -> None:
    """A set without ``Meta.model`` has no relation path to classify, so no ``distinct`` is added."""

    class ModelLessProbe(FilterSet):
        pass

    generated = ModelLessProbe.filter_for_field(Item._meta.get_field("name"), "name", "exact")

    assert generated is not None
    assert generated.distinct is False


def test_filter_for_field_preserves_upstream_none_contract_for_unrecognized_field() -> None:
    """An unrecognized model field returns ``None`` under WARN / IGNORE behavior.

    django-filter's ``filter_for_field`` returns ``None`` for a model field
    with no ``FILTER_DEFAULTS`` entry (``Item.attachment`` is a ``FileField``)
    whenever ``Meta.unknown_field_behavior`` is ``WARN`` or ``IGNORE``; upstream
    ``get_filters`` then skips the leaf. The package override dereferences
    ``default.distinct`` / ``default.field_name`` / ``default.extra``, so it
    MUST return the ``None`` verbatim instead of crashing with a raw
    ``AttributeError`` on a field type the package deliberately does not
    filter. The default (``RAISE``) behavior keeps upstream's assertion.
    """

    class AttachmentProbe(FilterSet):
        class Meta:
            model = Item
            fields = ["name", "attachment"]
            unknown_field_behavior = UnknownFieldBehavior.IGNORE

    filters = AttachmentProbe.get_filters()
    assert set(filters) == {"name"}
    assert type(filters["name"]) is CharFilter
    assert filters["name"].field_name == "name"
    assert filters["name"].lookup_expr == "exact"

    attachment_field = Item._meta.get_field("attachment")
    assert AttachmentProbe.filter_for_field(attachment_field, "attachment", "exact") is None
    assert AttachmentProbe.filter_for_field(attachment_field, "attachment", "in") is None

    with pytest.raises(
        AssertionError,
        match=r"RaiseProbe resolved field 'attachment'.*unrecognized field type FileField",
    ):

        @definition_raises
        class RaiseProbe(FilterSet):
            class Meta:
                model = Item
                fields = ["name", "attachment"]


def test_filter_for_field_picks_global_id_filter_for_relay_forward_fk_target() -> None:
    """A forward FK to a Relay-Node-shaped target maps to `GlobalIDFilter`.

    Complement of the M2M case above - single-valued relations pick the
    single-value Relay primitive.
    """
    _register_relay_target(library_models.Shelf)

    ShelfFilter = _shelf_filter()

    class BookFilter(FilterSet):
        shelf = RelatedFilter(ShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Book._meta.get_field("shelf")
    resolved = BookFilter.filter_for_field(field, "shelf")
    assert isinstance(resolved, GlobalIDFilter)
    assert not isinstance(resolved, GlobalIDMultipleChoiceFilter)


def test_filter_for_field_marks_non_pk_to_field_relation_globalid_with_pk_path() -> None:
    """A forward FK on a non-pk ``to_field`` gets the pk-qualification flag.

    The generated ``GlobalIDFilter`` must carry the boolean
    ``_GLOBALID_RELATION_PK_ATTR`` flag set ``True`` so its predicate derives
    ``f"{field_name}__pk"`` and compares the target's primary key (which a Relay
    GlobalID carries) rather than the raw FK-stored ``name`` column of
    ``PatronProfile.favorite_genre``.
    """
    _register_relay_target(library_models.Genre)

    class ChildFilter(FilterSet):
        class Meta:
            model = library_models.PatronProfile
            fields = {"postal_code": ["exact"]}

    field = library_models.PatronProfile._meta.get_field("favorite_genre")
    resolved = ChildFilter.filter_for_field(field, "favorite_genre")
    assert isinstance(resolved, GlobalIDFilter)
    assert getattr(resolved, _GLOBALID_RELATION_PK_ATTR, None) is True


def test_filter_for_field_fk_to_pk_relation_globalid_carries_no_marker() -> None:
    """An ordinary FK-to-pk GlobalID relation filter must NOT carry the marker."""
    _register_relay_target(library_models.Shelf)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Book._meta.get_field("shelf")
    resolved = BookFilter.filter_for_field(field, "shelf")
    assert isinstance(resolved, GlobalIDFilter)
    assert getattr(resolved, _GLOBALID_RELATION_PK_ATTR, False) is not True


def test_generated_forward_fk_in_is_multiple_choice_over_fk_to_pk() -> None:
    """Forward Relay FK ``in`` over an ordinary FK-to-pk generates a list filter.

    The generated ``shelf__in`` leaf must be ``GlobalIDMultipleChoiceFilter`` with a
    ``list[str]`` input annotation, while the sibling ``shelf`` (exact) leaf stays the
    scalar ``GlobalIDFilter`` -- proving only the lookup-aware ``in`` shape is a list and
    the cardinality-selected non-``in`` shape stays scalar.
    """
    _register_relay_target(library_models.Shelf)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf": ["exact", "in"]}

    field = library_models.Book._meta.get_field("shelf")
    generated = BookFilter.get_filters()

    in_leaf = generated["shelf__in"]
    assert isinstance(in_leaf, GlobalIDMultipleChoiceFilter)
    assert convert_filter_to_input_annotation(in_leaf, field, None, BookFilter) == list[str] | None
    # An ordinary FK-to-pk relation carries no pk-qualification marker.
    assert getattr(in_leaf, _GLOBALID_RELATION_PK_ATTR, False) is not True

    exact_leaf = generated["shelf"]
    assert isinstance(exact_leaf, GlobalIDFilter)
    assert not isinstance(exact_leaf, GlobalIDMultipleChoiceFilter)
    assert convert_filter_to_input_annotation(exact_leaf, field, None, BookFilter) == str | None


def test_generated_forward_fk_in_uses_globalid_multiple_choice_filter() -> None:
    """A generated Relay forward-FK membership keeps its concrete Python filter class."""
    _register_relay_target(library_models.Shelf)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf": ["in"]}

    in_leaf = BookFilter.get_filters()["shelf__in"]
    assert isinstance(in_leaf, GlobalIDMultipleChoiceFilter)


def test_generated_forward_fk_to_field_in_is_pk_qualified_multiple_choice() -> None:
    """Forward Relay FK ``in`` over a non-pk ``to_field`` is pk-qualified.

    ``PatronProfile.favorite_genre`` binds on ``Genre.name`` (a non-pk column), so the
    generated ``favorite_genre__in`` leaf must be a ``GlobalIDMultipleChoiceFilter``
    that STILL carries the boolean ``_GLOBALID_RELATION_PK_ATTR`` marker (stamped after
    the lookup-aware class is chosen) so its predicate derives
    ``favorite_genre__pk__in`` and compares the genre primary key a Relay GlobalID
    carries. The sibling exact leaf
    keeps the marked scalar ``GlobalIDFilter`` shape.
    """
    _register_relay_target(library_models.Genre)

    class ChildFilter(FilterSet):
        class Meta:
            model = library_models.PatronProfile
            fields = {"favorite_genre": ["exact", "in"]}

    field = library_models.PatronProfile._meta.get_field("favorite_genre")
    generated = ChildFilter.get_filters()

    in_leaf = generated["favorite_genre__in"]
    assert isinstance(in_leaf, GlobalIDMultipleChoiceFilter)
    assert getattr(in_leaf, _GLOBALID_RELATION_PK_ATTR, None) is True
    assert (
        convert_filter_to_input_annotation(in_leaf, field, None, ChildFilter) == list[str] | None
    )

    exact_leaf = generated["favorite_genre"]
    assert isinstance(exact_leaf, GlobalIDFilter)
    assert not isinstance(exact_leaf, GlobalIDMultipleChoiceFilter)
    assert getattr(exact_leaf, _GLOBALID_RELATION_PK_ATTR, None) is True


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("child_name", "marked"),
    [("LnkSlugObjectChild", True), ("LnkPairChild", True), ("LnkColumnChild", False)],
    ids=["one_column_fo_non_pk_target", "two_column_fo", "one_column_fo_pk_target"],
)
def test_generated_foreign_object_filter_keeps_its_pk_qualification_marker(
    child_name: str,
    *,
    marked: bool,
) -> None:
    """Generated ForeignObject filters keep their Python class and per-shape pk marker."""
    child_model = read_attr(_link_models, child_name)
    assert isinstance(child_model, type)
    assert issubclass(child_model, django_models.Model)

    class LnkParentType(DjangoType):
        class Meta:
            model = _link_models.LnkParent
            fields = ("id", "label")
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(LnkParentType, LnkParentType.__django_strawberry_definition__)

    child_filter = type(
        "ChildFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": child_model, "fields": {"parent": ["exact"]}})},
    )
    leaf = child_filter.get_filters()["parent"]
    assert isinstance(leaf, GlobalIDFilter)
    assert getattr(leaf, _GLOBALID_RELATION_PK_ATTR, False) is marked


@pytest.mark.django_db
def test_expanded_globalid_leaf_keeps_its_live_path_and_marker() -> None:
    """The expanded filter copy retains its full live path and boolean pk-qualification marker."""
    _register_relay_target(library_models.Genre)

    class ChildFilter(FilterSet):
        class Meta:
            model = library_models.PatronProfile
            fields = {"favorite_genre": ["exact"]}

    class ParentFilter(FilterSet):
        favoring_profiles = RelatedFilter(ChildFilter)

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    # (a) The expanded leaf's LIVE field_name is the full relation path, and the
    # boolean pk-qualification flag rode the deepcopy through unchanged.
    expanded_leaf = ParentFilter.get_filters()["favoring_profiles__favorite_genre"]
    assert isinstance(expanded_leaf, GlobalIDFilter)
    assert expanded_leaf.field_name == "favoring_profiles__favorite_genre"
    assert getattr(expanded_leaf, _GLOBALID_RELATION_PK_ATTR, False) is True


def _register_relay_target(model: type[django_models.Model]) -> type[DjangoType]:
    """Register ``model`` as a Relay-Node-shaped ``DjangoType`` for relation resolution.

    A relation key's target type is ``registry.get`` of its related model, so a
    relation to ``model`` resolves to a Relay node and the Relay wire-shape policy
    applies. Each call builds a fresh type; ``isolate_global_registry`` clears it
    between tests.
    """
    django_type = type(
        f"{model.__name__}RelayType",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model, "interfaces": (strawberry.relay.Node,)})},
    )
    apply_interfaces(django_type, django_type.__django_strawberry_definition__)
    return django_type


def _register_plain_types(*models: type[django_models.Model]) -> None:
    """Register a plain ``DjangoType`` per model, the visibility a declared hop's target needs.

    A flat leaf walking a declared ``RelatedFilter`` hop applies the target
    type's ``get_queryset`` exactly as the nested branch does, so the target
    model needs a registered type (the default ``get_queryset`` hides nothing).
    """
    for model in models:
        type(
            f"{model.__name__}PlainType",
            (DjangoType,),
            {"Meta": type("Meta", (), {"model": model})},
        )


@pytest.mark.parametrize("lookup", ["gt", "lt"], ids=["gt", "lt"])
def test_framework_relay_forward_fk_unsupported_lookup_raises_at_build(lookup: str) -> None:
    """An unsupported ordering lookup on a framework-owned forward FK is rejected."""
    _register_relay_target(library_models.Shelf)

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class BookFilter(FilterSet):
            class Meta:
                model = library_models.Book
                fields = {"shelf": [lookup]}

    message = str(exc_info.value)
    assert "BookFilter" in message
    assert "shelf" in message
    assert lookup in message


def test_framework_relay_m2m_unsupported_lookup_raises_at_build() -> None:
    """An unsupported pattern lookup on a framework-owned M2M relation is rejected."""
    _register_relay_target(library_models.Genre)

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class BookFilter(FilterSet):
            class Meta:
                model = library_models.Book
                fields = {"genres": ["icontains"]}

    message = str(exc_info.value)
    assert "BookFilter" in message
    assert "genres" in message
    assert "icontains" in message


def test_framework_relay_reverse_relation_unsupported_lookup_raises_at_build() -> None:
    """An unsupported ordering lookup on a framework-owned reverse relation is rejected."""
    _register_relay_target(library_models.Loan)

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class BookFilter(FilterSet):
            class Meta:
                model = library_models.Book
                fields = {"loans": ["gt"]}

    message = str(exc_info.value)
    assert "BookFilter" in message
    assert "loans" in message
    assert "gt" in message


def test_framework_raw_pk_relation_unsupported_lookup_raises_at_build() -> None:
    """An ordering lookup on a non-Relay relation key fails at build and points at RelatedFilter."""
    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class BookFilter(FilterSet):
            class Meta:
                model = library_models.Book
                fields = {"shelf": ["gt"]}

    message = str(exc_info.value)
    assert "BookFilter" in message
    assert "'shelf'" in message
    assert "'gt'" in message
    assert "primary key" in message
    assert "RelatedFilter" in message
    assert "SCALAR_MAP" not in message


def test_related_filter_target_relay_relation_unsupported_lookup_raises_at_build() -> None:
    """A RelatedFilter target declaring an unsupported relay-relation lookup fails at build.

    The parent references the child (the expansion target) by string, so it
    defines successfully with an unresolved lazy target. The child's own
    ``Meta.fields`` then declares an unsupported ordering lookup on its
    framework-owned relay relation. Because the child's filters are generated at
    the child's class creation -- the SAME generation pass
    ``_expand_related_filter`` consumes when the parent expands it -- the corrupt
    relay-relation leaf is rejected there rather than becoming an expanded leaf
    that fails only at query execution.
    """
    _register_relay_target(library_models.Patron)

    class BookParentFilter(FilterSet):
        loans = RelatedFilter("LoanTargetFilter", field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    assert BookParentFilter._expansion_snapshot() is None

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class LoanTargetFilter(FilterSet):
            class Meta:
                model = library_models.Loan
                fields = {"patron": ["gt"]}

    message = str(exc_info.value)
    assert "LoanTargetFilter" in message
    assert "patron" in message
    assert "gt" in message


def test_framework_relay_relation_supported_lookups_generate_without_raising() -> None:
    """Positive controls: exact/in/isnull on framework-owned relay relations still build.

    ``exact`` is cardinality-selected (``GlobalIDFilter`` single-valued /
    ``GlobalIDMultipleChoiceFilter`` many-side), ``in`` is always the list-shaped
    ``GlobalIDMultipleChoiceFilter``, and ``isnull`` stays the upstream Boolean --
    none of them raise.
    """
    _register_relay_target(library_models.Shelf)
    _register_relay_target(library_models.Genre)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf": ["exact", "in", "isnull"], "genres": ["exact", "in", "isnull"]}

    generated = BookFilter.get_filters()

    # Single-valued forward FK: exact -> scalar GlobalIDFilter.
    shelf_exact = generated["shelf"]
    assert isinstance(shelf_exact, GlobalIDFilter)
    assert not isinstance(shelf_exact, GlobalIDMultipleChoiceFilter)
    # Many-side M2M: exact -> list GlobalIDMultipleChoiceFilter.
    assert isinstance(generated["genres"], GlobalIDMultipleChoiceFilter)
    # ``in`` is list-shaped for BOTH cardinalities.
    assert isinstance(generated["shelf__in"], GlobalIDMultipleChoiceFilter)
    assert isinstance(generated["genres__in"], GlobalIDMultipleChoiceFilter)
    # ``isnull`` is the upstream Boolean, never a GlobalID.
    isnull_names = ("shelf__isnull", "genres__isnull")
    assert {name: type(generated[name]) for name in isnull_names} == dict.fromkeys(
        isnull_names,
        BooleanFilter,
    )


def test_consumer_override_relation_nonstandard_lookup_not_rejected() -> None:
    """A consumer-owned relation override implementing a nonstandard lookup is NOT rejected.

    Ownership is decided before the wire-shape policy: a ``Meta.filter_overrides``
    entry selecting a custom filter class means the consumer owns the wire shape,
    so ``filter_for_lookup`` returns the consumer's class unchanged and never
    raises -- even for a lookup outside ``{exact, in, isnull}``.
    """
    _register_relay_target(library_models.Genre)

    class CustomM2M(ModelMultipleChoiceFilter):
        """Consumer filter class governing the M2M relation selection."""

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Genre.objects.all()}

    class OverrideFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["gt"]}
            filter_overrides = {
                dj_models.ManyToManyField: {"filter_class": CustomM2M, "extra": _override_extra},
            }

    genres_field = library_models.Book._meta.get_field("genres")
    # ``filter_for_lookup`` short-circuits on the consumer-owned origin and returns
    # the consumer's class unchanged -- no ConfigurationError.
    selected_class, _params = OverrideFilter.filter_for_lookup(genres_field, "gt")
    assert selected_class is CustomM2M
    # The full generation path also builds without raising and keeps the consumer class.
    leaf = OverrideFilter.get_filters()["genres__gt"]
    assert isinstance(leaf, CustomM2M)


@pytest.mark.django_db
def test_generated_to_field_scalar_candidate_filters_by_one_routed_exists() -> None:
    """A routable generated to-field scalar candidate filters by one outer-rooted ``EXISTS``."""

    class GenreType(DjangoType):
        class Meta:
            model = library_models.Genre
            fields = ("id", "name")
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(GenreType, GenreType.__django_strawberry_definition__)
    finalize_django_types()

    class ParentFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"], "favoring_profiles__favorite_genre": ["exact"]}

    # Publish the atomic expansion snapshot (sets ``base_filters`` + routed
    # names). The traversal to_field leaf is an eligible, pk-marked, ROUTABLE candidate.
    ParentFilter.get_filters()
    assert _eligibility(ParentFilter, "favoring_profiles__favorite_genre") is True
    assert "favoring_profiles__favorite_genre" in _snapshot(ParentFilter).routed

    target = library_models.Genre.objects.create(name="C1")
    query = ParentFilter(
        data={"favoring_profiles__favorite_genre": global_id_for(GenreType, saved_pk(target))},
        queryset=library_models.Genre.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    assert len(_routed_exists(query)) == 1


@pytest.mark.django_db
def test_generated_to_field_membership_keeps_its_marker_annotation_and_routed_exists() -> None:
    """A generated membership copy retains its Python annotation, marker and one outer-rooted ``EXISTS``."""

    class GenreType(DjangoType):
        class Meta:
            model = library_models.Genre
            fields = ("id", "name")
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(GenreType, GenreType.__django_strawberry_definition__)
    finalize_django_types()

    class ParentFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"], "favoring_profiles__favorite_genre": ["in"]}

    ParentFilter.get_filters()
    assert _eligibility(ParentFilter, "favoring_profiles__favorite_genre__in") is True
    assert "favoring_profiles__favorite_genre__in" in _snapshot(ParentFilter).routed

    expanded_leaf = ParentFilter.get_filters()["favoring_profiles__favorite_genre__in"]
    assert isinstance(expanded_leaf, GlobalIDMultipleChoiceFilter)
    assert getattr(expanded_leaf, _GLOBALID_RELATION_PK_ATTR, None) is True
    child_target_field = library_models.PatronProfile._meta.get_field("favorite_genre")
    assert (
        convert_filter_to_input_annotation(expanded_leaf, child_target_field, None, ParentFilter)
        == list[str] | None
    )

    first = library_models.Genre.objects.create(name="C1")
    second = library_models.Genre.objects.create(name="C2")
    bound = ParentFilter(
        data={
            "favoring_profiles__favorite_genre__in": [
                global_id_for(GenreType, saved_pk(row)) for row in (first, second)
            ],
        },
        queryset=library_models.Genre.objects.order_by("id"),
        request=HttpRequest(),
    )
    query = bound.qs
    live = bound.filters["favoring_profiles__favorite_genre__in"]
    assert getattr(live, _GLOBALID_RELATION_PK_ATTR, None) is True
    assert len(_routed_exists(query)) == 1
    _ = str(query.query)
    outer_tables = sorted({join.table_name for join in query.query.alias_map.values()})
    assert outer_tables == [library_models.Genre._meta.db_table]


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["exact", "membership", "empty"])
def test_declared_to_field_branch_routes_no_generated_exists(case: str) -> None:
    """Declared relation branches add no routed flat-leaf ``EXISTS``."""

    class GenreType(DjangoType):
        class Meta:
            model = library_models.Genre
            fields = ("id", "name")
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(GenreType, GenreType.__django_strawberry_definition__)

    class ProfileType(DjangoType):
        class Meta:
            model = library_models.PatronProfile
            fields = ("postal_code",)

    finalize_django_types()
    assert registry.get(library_models.PatronProfile) is ProfileType

    class ChildFilter(FilterSet):
        class Meta:
            model = library_models.PatronProfile
            fields = {"favorite_genre": ["exact", "in"]}

    class ParentFilter(FilterSet):
        favoring_profiles = RelatedFilter(ChildFilter)

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    ParentFilter.get_filters()
    first = library_models.Genre.objects.create(name="C1")
    second = library_models.Genre.objects.create(name="C2")
    encoded = [global_id_for(GenreType, saved_pk(row)) for row in (first, second)]
    options: dict[str, dict[str, object]] = {
        "exact": {"favoring_profiles__favorite_genre": encoded[0]},
        "membership": {"favoring_profiles__favorite_genre__in": encoded},
        "empty": {"favoring_profiles__favorite_genre__in": []},
    }
    data = options[case]
    query = ParentFilter(
        data=data,
        queryset=library_models.Genre.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    assert _routed_exists(query) == []


def test_direct_m2m_relation_override_on_relay_target_is_honored() -> None:
    """A ``Meta.filter_overrides`` M2M relation filter over a Relay target is kept."""
    _register_relay_target(library_models.Genre)

    class CustomRelationFilter(django_filters.ModelMultipleChoiceFilter):
        pass

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Genre._default_manager.all()}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}
            filter_overrides = {
                django_models.ManyToManyField: {
                    "filter_class": CustomRelationFilter,
                    "extra": _override_extra,
                },
            }

    leaf = BookFilter.get_filters()["genres"]
    # The consumer's class survives -- NOT replaced by GlobalIDMultipleChoiceFilter.
    assert isinstance(leaf, CustomRelationFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    # override_generated is not framework-generated, so its eligibility is ``None``.
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "genres") is None


def test_direct_forward_fk_relation_override_on_relay_target_is_honored() -> None:
    """A ``Meta.filter_overrides`` forward-FK filter over a Relay target is kept."""
    _register_relay_target(library_models.Shelf)

    class CustomFKFilter(django_filters.ModelChoiceFilter):
        pass

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Shelf._default_manager.all()}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf": ["exact"]}
            filter_overrides = {
                django_models.ForeignKey: {
                    "filter_class": CustomFKFilter,
                    "extra": _override_extra,
                },
            }

    leaf = BookFilter.get_filters()["shelf"]
    assert isinstance(leaf, CustomFKFilter)
    assert not isinstance(leaf, GlobalIDFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "shelf") is None


def test_filter_defaults_shadow_relation_override_on_relay_target_is_honored() -> None:
    """A shadowed class-level ``FILTER_DEFAULTS`` relation override is honored too.

    A ``FILTER_DEFAULTS`` shadow makes the class non-capable
    (``_is_generation_capable``), which declines routing but not the Relay
    conversion: the ownership oracle is what keeps the consumer's class, stamping
    ``override_generated`` instead of ``package_replacement``.
    """
    _register_relay_target(library_models.Genre)

    class CustomRelationFilter(django_filters.ModelMultipleChoiceFilter):
        pass

    def _override_extra(_f: object) -> dict[str, object]:
        return {
            "queryset": library_models.Genre._default_manager.all(),
        }

    class BookFilter(FilterSet):
        # Shallow-copy the public table: untouched entries retain their framework
        # identity, while the replacement M2M entry is consumer-owned.
        FILTER_DEFAULTS = {
            **FilterSet.FILTER_DEFAULTS,
            django_models.ManyToManyField: {
                "filter_class": CustomRelationFilter,
                "extra": _override_extra,
            },
        }

        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}

    leaf = BookFilter.get_filters()["genres"]
    assert isinstance(leaf, CustomRelationFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    assert BookFilter._is_generation_capable() is False
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "genres") is None


def test_related_filter_expansion_preserves_child_relation_override() -> None:
    """An expanded ``<related>__<relation>`` leaf inherits the child's override.

    The child ``BookFilter`` overrides its own Relay-node M2M relation
    (``genres``) via ``Meta.filter_overrides``. When a parent expands it across
    ``book`` (Loan -> Book), the expanded ``book__genres`` leaf must keep the
    consumer's class and its ``override_generated`` origin, so it never becomes a
    correlated-EXISTS candidate.
    """
    _register_relay_target(library_models.Genre)

    class CustomRelationFilter(django_filters.ModelMultipleChoiceFilter):
        pass

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Genre._default_manager.all()}

    class ChildBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}
            filter_overrides = {
                django_models.ManyToManyField: {
                    "filter_class": CustomRelationFilter,
                    "extra": _override_extra,
                },
            }

    class LoanParentFilter(FilterSet):
        book = RelatedFilter(ChildBookFilter, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    expanded = LoanParentFilter.get_filters()
    leaf = expanded["book__genres"]
    assert isinstance(leaf, CustomRelationFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    snapshot = LoanParentFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(LoanParentFilter, "book__genres") is None


def test_a_consumer_relation_override_has_no_leaf_eligibility() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    _register_relay_target(library_models.Genre)

    class CustomRelationFilter(django_filters.ModelMultipleChoiceFilter):
        pass

    def _override_extra(_f: object) -> dict[str, object]:
        return {
            "queryset": library_models.Genre._default_manager.all(),
        }

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}
            filter_overrides = {
                django_models.ManyToManyField: {
                    "filter_class": CustomRelationFilter,
                    "extra": _override_extra,
                },
            }

    BookFilter.get_filters()
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "genres") is None


def test_filter_for_field_picks_scalar_filter_for_non_relay_target() -> None:
    """A non-Relay `DjangoType` target yields the raw-pk pair, typed from the target pk column."""

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf

    assert registry.get(library_models.Shelf) is ShelfType

    ShelfFilter = _shelf_filter()

    class BookFilter(FilterSet):
        shelf = RelatedFilter(ShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Book._meta.get_field("shelf")
    resolved = BookFilter.filter_for_field(field, "shelf")
    assert isinstance(resolved, RelationPkFilter)
    assert convert_filter_to_input_annotation(resolved, field, None, BookFilter) == (int | None)
    resolved_in = BookFilter.filter_for_field(field, "shelf", "in")
    assert isinstance(resolved_in, RelationPkMultipleFilter)
    assert convert_filter_to_input_annotation(resolved_in, field, None, BookFilter) == (
        list[int] | None
    )


def test_filter_for_field_types_raw_pk_when_target_model_not_registered() -> None:
    """No registered `DjangoType` for the target -> the raw-pk filter, typed from the pk column."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Book._meta.get_field("shelf")
    resolved = BookFilter.filter_for_field(field, "shelf")
    assert isinstance(resolved, RelationPkFilter)
    assert convert_filter_to_input_annotation(resolved, field, None, BookFilter) == (int | None)


@pytest.mark.parametrize(
    ("model_class", "field_name"),
    [
        (Category, "items__name"),
        (library_models.Book, "genres__name"),
        (library_models.Genre, "books__title"),
    ],
)
def test_filter_for_field_marks_generated_to_many_paths_distinct(
    model_class: type[django_models.Model],
    field_name: str,
) -> None:
    class GeneratedFilter(FilterSet):
        class Meta:
            model = model_class
            fields = {field_name: ["icontains"]}

    filter_instance = GeneratedFilter.get_filters()[f"{field_name}__icontains"]

    assert filter_instance.distinct is True


def test_a_flattened_related_copy_keeps_its_python_path_and_distinct_flag() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    _register_plain_types(library_models.Genre)
    leaf = BookFilter.get_filters()["genres__name__icontains"]
    assert leaf.field_name == "genres__name"
    assert leaf.distinct is False


@pytest.mark.django_db
def test_invoke_suppressing_helper_restores_distinct_after_success() -> None:
    """The helper restores the per-instance ``distinct`` flag after a successful apply."""

    class BookGenreFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

    bare = BookGenreFilter(
        data={"genres__name__icontains": "cardio"},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    )
    filter_instance = bare.filters["genres__name__icontains"]
    assert filter_instance.distinct is True

    inner_root = correlated_inner_root(library_models.Book.objects.all())
    result = FilterSet._invoke_suppressing_framework_distinct(
        filter_instance,
        inner_root,
        "cardio",
    )
    assert isinstance(result, QuerySet)
    assert result.model is library_models.Book
    # Restored to the original live value after a successful invocation.
    assert filter_instance.distinct is True


@pytest.mark.django_db
def test_invoke_suppressing_helper_restores_distinct_after_exception() -> None:
    """The helper restores ``distinct`` even when the wrapped invocation raises."""

    class BookGenreFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

    bare = BookGenreFilter(
        data={"genres__name__icontains": "cardio"},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    )
    filter_instance = bare.filters["genres__name__icontains"]
    assert filter_instance.distinct is True

    boom = RuntimeError("decode failure mid-invocation")

    def _raising_filter(qs: QuerySet[django_models.Model], value: object) -> NoReturn:
        del qs, value  # assigned over Filter.filter, whose typed signature fixes both names
        # The flag is suppressed at this point; prove it, then blow up.
        assert filter_instance.distinct is False
        raise boom

    filter_instance.filter = _raising_filter
    inner_root = correlated_inner_root(library_models.Book.objects.all())
    with pytest.raises(RuntimeError, match="decode failure"):
        FilterSet._invoke_suppressing_framework_distinct(filter_instance, inner_root, "cardio")
    # Restored to the original live value despite the exception.
    assert filter_instance.distinct is True


def test_an_active_candidate_gets_only_its_one_routed_exists() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_raw_filter_forms_api.py``.
    """

    class MultiBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"], "loans__note": ["icontains"]}

    MultiBookFilter.get_filters()
    bare = MultiBookFilter(
        data={"genres__name__icontains": "cardio"},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    )
    result = bare.qs
    assert len(_routed_exists(result)) == 1


def test_sixteen_inactive_candidates_build_their_inner_roots_without_routed_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_raw_filter_forms_api.py``.
    """
    lookups = [
        "icontains",
        "exact",
        "iexact",
        "startswith",
    ]

    class ManyInactiveBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {
                "genres__name": lookups,
                "loans__note": lookups,
                "loans__patron__email": lookups,
                "loans__patron__name": lookups,
            }

    ManyInactiveBookFilter.get_filters()
    real_inner_root = correlated_inner_root
    builds = {"n": 0}

    def _counting_inner_root(queryset: QuerySet[_M]) -> QuerySet[_M]:
        builds["n"] += 1
        return real_inner_root(queryset)

    monkeypatch.setattr(sets_module, "correlated_inner_root", _counting_inner_root)
    base = library_models.Book.objects.order_by("id")
    inactive = ManyInactiveBookFilter(data={}, queryset=base, request=HttpRequest())
    inactive_qs = inactive.qs
    assert len(inactive.form.cleaned_data) == 16
    assert builds["n"] == 16
    assert _routed_exists(inactive_qs) == []


def test_restrictive_empty_membership_keeps_its_routed_exists() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_raw_filter_forms_api.py``.
    """

    class BookGenreInFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__id": ["in"]}

    BookGenreInFilter.get_filters()
    bare = BookGenreInFilter(
        # A member past SQLite's signed-64-bit range drops, leaving an empty but
        # RESTRICTIVE membership (``_match_none_queryset``), as an explicit [] is.
        data={"genres__id__in": [99999999999999999999999]},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    )
    result = bare.qs
    assert len(_routed_exists(result)) == 1


@pytest.mark.django_db
def test_a_forced_missing_expansion_snapshot_keeps_the_leaf_on_the_outer_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A private missing-snapshot state retains the outer query metadata instead of routing a leaf.

    Ordinary constructors publish their snapshot; this forced fallback is a private
    state. Real consumer multiplicity and SQL live in test_filter_querysets_api.py.
    """

    class BookGenreFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

    # Expand ``base_filters`` (so the flat leaf is a real form field) THEN force
    # the pre-snapshot state.
    BookGenreFilter.get_filters()

    def _no_snapshot(_cls: type[FilterSet]) -> None:
        return None

    monkeypatch.setattr(BookGenreFilter, "_expansion_snapshot", classmethod(_no_snapshot))
    bare = BookGenreFilter(
        data={"genres__name__icontains": "cardio"},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    )
    result = bare.qs

    assert _routed_exists(result) == []
    assert result.query.distinct is True
    assert "EXISTS" not in str(result.query).upper()


def test_generated_reverse_fk_text_keeps_filter_class_and_distinct_provenance() -> None:
    """Generated text leaves retain their Python filter class and framework distinct provenance."""

    class BookLoanFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    leaf = BookLoanFilter.get_filters()["loans__note__icontains"]
    assert isinstance(leaf, CharFilter)
    assert leaf.distinct is True


def test_generated_generic_relation_keeps_filter_class_and_distinct_provenance() -> None:
    """Generated text leaves retain their Python filter class and framework distinct provenance."""

    class BranchTagFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"tags__tag": ["icontains"]}

    leaf = BranchTagFilter.get_filters()["tags__tag__icontains"]
    assert isinstance(leaf, CharFilter)
    assert leaf.distinct is True


def test_generated_reverse_to_field_filter_keeps_framework_distinct_provenance() -> None:
    """The generated reverse to-field leaf retains framework distinct provenance on its filter object."""

    class TargetChildrenFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"favoring_profiles__postal_code": ["icontains"]}

    leaf = TargetChildrenFilter.get_filters()["favoring_profiles__postal_code__icontains"]
    assert leaf.distinct is True


@pytest.mark.django_db
def test_generated_independent_leaf_exists_preserve_invocation_order() -> None:
    """Two independently active generated leaves filter by two outer-rooted ``EXISTS`` in invocation order."""

    class TwoLeafFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"], "genres__id": ["gt"]}

    TwoLeafFilter.get_filters()
    result = TwoLeafFilter(
        data={"genres__name__icontains": "cardio", "genres__id__gt": 7},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    terms = _routed_exists(result)
    lookups = [read_attr(term.query.where.children[-1], "lookup_name") for term in terms]
    assert lookups == ["icontains", "gt"]


def _make_scalar_specimen(
    label: str,
    parent: scalar_models.ScalarSpecimen | None = None,
) -> scalar_models.ScalarSpecimen:
    """Create a ``ScalarSpecimen`` with all required non-null scalar fields set."""
    return scalar_models.ScalarSpecimen.objects.create(
        label=label,
        occurred_on=datetime.date(2020, 1, 1),
        occurred_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        occurred_time=datetime.time(1, 2, 3),
        external_id=uuid.uuid4(),
        parent=parent,
    )


@pytest.mark.parametrize(
    "name",
    [
        "title",
        "title__icontains",
        "genres__name__icontains",
        "genres__name__in",
        "loans__note__icontains",
        "loans__id__range",
        "loans__id__gt",
    ],
)
def test_generated_flat_leaves_never_carry_exclude(name: str) -> None:
    """Each generated representative leaf carries provenance and never embeds logical negation."""

    class RepresentativeFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {
                "title": ["exact", "icontains"],
                "genres__name": ["icontains", "in"],
                "loans__note": ["icontains"],
                "loans__id": ["range", "gt"],
            }

    generated = RepresentativeFilter.get_filters()
    assert generated  # the representative leaves were actually produced
    leaf = generated[name]
    assert filter_generation_provenance(leaf) is not None
    assert leaf.exclude is False


@pytest.mark.parametrize("key", ["genres", "genres__in"], ids=["exact", "in"])
def test_flat_relay_m2m_leaf_builds_form_field_without_model_choice_extras(key: str) -> None:
    """Each Relay M2M replacement has the plain multiple-choice field class and no model-choice kwargs."""
    _register_relay_target(library_models.Genre)

    class FlatBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact", "in"]}

    generated = FlatBookFilter.get_filters()
    leaf = generated[key]
    assert isinstance(leaf, GlobalIDMultipleChoiceFilter)
    assert _MODEL_CHOICE_ONLY_EXTRAS.isdisjoint(leaf.extra)
    assert isinstance(leaf.field, _GlobalIDMultipleChoiceField)


def test_flat_relay_fk_leaf_builds_form_field_without_model_choice_extras() -> None:
    """The single-valued Relay FK replacement strips the extras too.

    Upstream's FK default carries ``queryset`` AND ``to_field_name`` /
    ``empty_label`` / ``null_label``, none of which ``GlobalIDFilter``'s plain
    ``CharField`` accepts.
    """
    _register_relay_target(library_models.Book)

    class FlatLoanFilter(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"book": ["exact"]}

    leaf = FlatLoanFilter.get_filters()["book"]
    assert isinstance(leaf, GlobalIDFilter)
    assert _MODEL_CHOICE_ONLY_EXTRAS.isdisjoint(leaf.extra)
    _ = leaf.field


@pytest.mark.django_db
def test_generated_relay_membership_keeps_candidate_and_outer_query_state() -> None:
    """Relay membership retains candidate eligibility and exact private outer-query ownership."""

    class GenreType(DjangoType):
        class Meta:
            model = library_models.Genre
            # ``books`` (reverse M2M -> Book) is excluded so finalization does
            # not demand a registered Book type; the filter targets Genre ids.
            fields = ("id", "name")
            interfaces = (strawberry.relay.Node,)

    finalize_django_types()

    class FlatBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["in"]}

    first = library_models.Genre.objects.create(name="gid-alpha")
    second = library_models.Genre.objects.create(name="gid-beta")
    FlatBookFilter.get_filters()
    snapshot = FlatBookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(FlatBookFilter, "genres__in") is True
    result = FlatBookFilter(
        data={"genres__in": [global_id_for(GenreType, saved_pk(row)) for row in (first, second)]},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    assert result.query.distinct is False
    assert len(_routed_exists(result)) == 1
    outer_tables = {join.table_name for join in result.query.alias_map.values()}
    assert "library_book_genres" not in outer_tables
    assert "library_genre" not in outer_tables


def test_consumer_owned_filters_route_no_exists() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    outer = library_models.Book.objects.order_by("id")

    class DeclaredDistinctFilter(FilterSet):
        loan_note = CharFilter(field_name="loans__note", lookup_expr="icontains", distinct=True)

        class Meta:
            model = library_models.Book
            fields = []

    DeclaredDistinctFilter.get_filters()
    declared = DeclaredDistinctFilter(
        data={"loan_note": "cardio"},
        queryset=outer,
        request=HttpRequest(),
    ).qs
    assert _routed_exists(declared) == []
    assert declared.query.distinct is True

    class MethodFilter(FilterSet):
        loan_note = CharFilter(method="filter_note")

        class Meta:
            model = library_models.Book
            fields = []

        def filter_note(
            self,
            queryset: QuerySet[library_models.Book],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Book]:
            return queryset.filter(loans__note__icontains=value).distinct()

    MethodFilter.get_filters()
    method = MethodFilter(
        data={"loan_note": "cardio"},
        queryset=outer,
        request=HttpRequest(),
    ).qs
    assert _routed_exists(method) == []

    class CustomLoanNoteFilter(CharFilter):
        """A declared custom ``CharFilter`` subclass (ineligible: not generated)."""

    class CustomSubclassFilter(FilterSet):
        loan_note = CustomLoanNoteFilter(
            field_name="loans__note",
            lookup_expr="icontains",
            distinct=True,
        )

        class Meta:
            model = library_models.Book
            fields = []

    CustomSubclassFilter.get_filters()
    custom = CustomSubclassFilter(
        data={"loan_note": "cardio"},
        queryset=outer,
        request=HttpRequest(),
    ).qs
    assert _routed_exists(custom) == []

    def _override_extra(_f: object) -> dict[str, object]:
        return {"lookup_expr": "icontains"}

    class OverridesFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}
            filter_overrides = {
                library_models.Loan._meta.get_field("note").__class__: {
                    "filter_class": CharFilter,
                    "extra": _override_extra,
                },
            }

    OverridesFilter.get_filters()
    overridden = OverridesFilter(
        data={"loans__note__icontains": "cardio"},
        queryset=outer,
        request=HttpRequest(),
    ).qs
    assert _routed_exists(overridden) == []


_BOOK_GENRE_LEAF_SHAPES = ("routed", "branch")


def _apply_book_genre_leaf(
    queryset: QuerySet[library_models.Book],
    shape: str,
) -> QuerySet[library_models.Book]:
    """Apply the ``genres__name`` icontains leaf via the consumer-shaped-queryset seam.

    Constructing the filter set with ``queryset=<shaped input>`` is exactly the
    consumer-shaped-queryset seam production uses; form validation is
    transparent (the flat leaf name is a valid form key). ``shape`` picks the
    routed traversal or the ``BookFilter`` expansion that runs as its branch.
    """
    if shape == "routed":

        class RoutedBookGenreFilter(FilterSet):
            class Meta:
                model = library_models.Book
                fields = {"genres__name": ["icontains"]}

        filterset_cls = RoutedBookGenreFilter
    else:
        _register_plain_types(library_models.Genre)
        filterset_cls = BookFilter
    filterset_cls.get_filters()
    return filterset_cls(
        data={"genres__name__icontains": "cardio"},
        queryset=queryset,
        request=HttpRequest(),
    ).qs


@pytest.mark.django_db
@pytest.mark.parametrize("shape", _BOOK_GENRE_LEAF_SHAPES)
def test_non_fanned_input_keeps_the_query_distinct_flag_off(shape: str) -> None:
    """The raw Query distinct flag survives the framework restriction."""
    result = _apply_book_genre_leaf(library_models.Book.objects.order_by("id"), shape)
    assert result.query.distinct is False


@pytest.mark.django_db
@pytest.mark.parametrize("shape", _BOOK_GENRE_LEAF_SHAPES)
def test_pre_fanned_input_keeps_the_query_distinct_flag_off(shape: str) -> None:
    """The raw Query distinct flag survives the framework restriction."""
    shaped = library_models.Book.objects.filter(genres__name__icontains="o").order_by("id")
    result = _apply_book_genre_leaf(shaped, shape)
    assert result.query.distinct is False


@pytest.mark.django_db
@pytest.mark.parametrize("shape", _BOOK_GENRE_LEAF_SHAPES)
def test_consumer_distinct_query_flag_is_preserved(shape: str) -> None:
    """The raw Query distinct flag survives the explicit consumer DISTINCT."""
    shaped = (
        library_models.Book.objects.filter(genres__name__icontains="o").order_by("id").distinct()
    )
    result = _apply_book_genre_leaf(shaped, shape)
    assert result.query.distinct is True


@pytest.mark.django_db
@pytest.mark.parametrize("shape", _BOOK_GENRE_LEAF_SHAPES)
def test_custom_filter_input_keeps_the_query_distinct_flag_off(shape: str) -> None:
    """The raw Query distinct flag survives the framework restriction."""

    class ConsumerFanFilter(FilterSet):
        genres_fan = CharFilter(
            field_name="genres__name",
            lookup_expr="icontains",
            distinct=False,
        )

        class Meta:
            model = library_models.Book
            fields = []

    ConsumerFanFilter.get_filters()
    shaped = ConsumerFanFilter(
        data={"genres_fan": "cardio"},
        queryset=library_models.Book.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    result = _apply_book_genre_leaf(shaped, shape)
    assert result.query.distinct is False


def _routed_deep_loan_filter() -> type[FilterSet]:
    """A ``Loan`` filter set whose deep ``book__loans__patron__email`` leaf routes."""

    class RoutedDeepLoanFilter(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"book__loans__patron__email": ["icontains"]}

    return RoutedDeepLoanFilter


@pytest.mark.django_db
def test_generated_deep_loan_query_keeps_only_the_outer_root_alias() -> None:
    """A generated deep predicate keeps the raw outer alias map rooted only in Loan."""
    DeepLoanFilter = _routed_deep_loan_filter()
    DeepLoanFilter.get_filters()
    result = DeepLoanFilter(
        data={"book__loans__patron__email__icontains": "Cardio"},
        queryset=library_models.Loan.objects.order_by("id"),
        request=HttpRequest(),
    ).qs
    root_tables = [join.table_name for join in result.query.alias_map.values()]
    assert root_tables == ["library_loan"]
    assert "library_patron" not in root_tables
    assert result.query.distinct is False


def test_request_from_info_uses_context_request_attribute() -> None:
    CategoryFilter = _category_filter()

    request = HttpRequest()
    info = _make_info(request)
    assert CategoryFilter._request_from_info(info) is request


def test_request_from_info_falls_back_to_bare_http_request() -> None:
    CategoryFilter = _category_filter()

    class _Info:
        def __init__(self) -> None:
            super().__init__()
            self.context = HttpRequest()

    info = _Info()
    assert CategoryFilter._request_from_info(info) is info.context


def test_normalize_input_returns_empty_dict_for_none() -> None:
    CategoryFilter = _category_filter()

    assert CategoryFilter._normalize_input(None) == {}


def test_normalize_input_skips_none_valued_attrs() -> None:
    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"], "description": ["icontains"]}

    data = CategoryFilter._normalize_input({"name": None, "description": {"i_contains": "foo"}})
    assert data == {"description__icontains": "foo"}


def test_normalize_input_maps_in_python_attr_to_in_form_data_key() -> None:
    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["in"]}

    data = CategoryFilter._normalize_input({"name": {"in_": ["a", "b"]}})
    assert data == {"name__in": ["a", "b"]}


def test_normalize_input_maps_logic_keys_to_short_form() -> None:
    CategoryFilter = _category_filter()

    data = CategoryFilter._normalize_input(
        {"and_": [{"name": "foo"}], "or_": [{"name": "bar"}], "not_": {"name": "baz"}},
    )
    assert data["and"] == [{"name": "foo"}]
    assert data["or"] == [{"name": "bar"}]
    assert data["not"] == {"name": "baz"}


def test_normalize_input_walks_strawberry_dataclass() -> None:
    """A dataclass-shaped input (Strawberry input) is walked via `__dataclass_fields__`."""

    @strawberry.input
    class _Input:
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        name: str | None = strawberry.UNSET  # pyright: ignore[reportAny]

    value = _Input(name="hello")
    # `__dataclass_fields__` carries the declared field names.

    CategoryFilter = _category_filter()

    data = CategoryFilter._normalize_input(value)
    assert data.get("name") == "hello"


def test_normalize_input_inner_bag_loop_skips_unset_lookups() -> None:
    """Partial operator bags don't leak ``UNSET`` into form data.

    An operator bag whose lookups (``exact``, ``i_contains``, ``in_``, ...)
    declare ``strawberry.UNSET`` as their default carries ``UNSET`` for each
    omitted lookup. The bag loop in ``_leaf_form_entries`` must skip UNSET
    the same way the outer loop does; otherwise the UNSET sentinel
    reaches ``normalize_input_value`` and either raises
    ``TypeError: argument of type 'UNSET' is not iterable`` (list-like
    filters) or lands in ``data[form_key]`` as a bogus value (scalar
    filters). The common case is a consumer who supplies one lookup
    but not the others - partially-supplied bags must not break.
    """

    @strawberry.input
    class _Bag:
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        exact: str | None = strawberry.UNSET  # pyright: ignore[reportAny]
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        i_contains: str | None = strawberry.UNSET  # pyright: ignore[reportAny]

    @strawberry.input
    class _Input:
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        name: _Bag | None = strawberry.UNSET  # pyright: ignore[reportAny]

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact", "icontains"]}

    # Bag with only ``i_contains`` supplied; ``exact`` defaults to UNSET.
    bag = _Bag(i_contains="foo")
    data = CategoryFilter._normalize_input(_Input(name=bag))
    # The UNSET ``exact`` does NOT pollute form-data as ``name=UNSET``.
    assert "name" not in data
    # The supplied ``i_contains`` lands at its django-filter form key.
    assert data.get("name__icontains") == "foo"


def test_normalize_input_skips_strawberry_unset_attrs() -> None:
    """``strawberry.UNSET`` attrs are skipped the same as ``None``.

    An input field declaring ``strawberry.UNSET`` as its default carries
    ``UNSET`` when omitted. Leaving it in ``data`` would route it
    through the parent form and surface as a spurious "missing /
    invalid" form error for fields the consumer never sent.
    """

    @strawberry.input
    class _Input:
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        name: str | None = strawberry.UNSET  # pyright: ignore[reportAny]

    CategoryFilter = _category_filter()

    data = CategoryFilter._normalize_input(_Input())
    assert "name" not in data


def test_run_permission_checks_fires_only_for_active_input_fields() -> None:
    fired: list[str] = []

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            fired.append("name")

    CategoryFilter._run_permission_checks({}, request=HttpRequest())
    assert fired == []

    CategoryFilter._run_permission_checks({"name": "anything"}, request=HttpRequest())
    assert fired == ["name"]


def test_run_permission_checks_skips_unset_related_branch() -> None:
    """``strawberry.UNSET`` on a related branch is treated as "not supplied".

    An input field declaring ``strawberry.UNSET`` as its default carries
    ``UNSET`` when omitted. The active-branch detection in
    ``iter_active_fields`` must collapse UNSET so the parent
    per-branch permission gate does not fire for fields the consumer
    never sent.
    """
    fired: list[str] = []

    ShelfFilter = _shelf_filter()

    @strawberry.input
    class BranchInput:
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        name: str | None = strawberry.UNSET  # pyright: ignore[reportAny]
        # basedpyright: Strawberry types UNSET Any; an input field defaults to it under its
        # declared GraphQL annotation, which no typed sentinel satisfies
        shelves: object = strawberry.UNSET  # pyright: ignore[reportAny]

    class BranchFilter(FilterSet):
        shelves = RelatedFilter(ShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def check_shelves_permission(self, _request: object) -> None:
            fired.append("shelves")

    BranchFilter._run_permission_checks(BranchInput(), request=HttpRequest())
    assert fired == []


def test_run_permission_checks_recurses_into_active_related_branch() -> None:
    fired: list[str] = []

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def check_code_permission(self, _request: object) -> None:
            fired.append("shelf.code")

    BranchFilter = _branch_filter(ShelfFilter)

    BranchFilter._run_permission_checks({"name": "x"}, request=HttpRequest())
    assert fired == []

    BranchFilter._run_permission_checks(
        {"shelves": {"some": {"code": "anything"}}},
        request=HttpRequest(),
    )
    assert "shelf.code" in fired


@pytest.mark.parametrize(
    "logic_input",
    [
        {"and_": [{"name": "foo"}, {"name": "bar"}]},
        {"or_": [{"name": "foo"}, {"name": "bar"}]},
        {"not_": {"name": "baz"}},
    ],
    ids=["and", "or", "not"],
)
def test_run_permission_checks_recurses_into_logical_branches(
    logic_input: dict[str, object],
) -> None:
    """Per-call dedup: a gate fires once even when the field appears in many branches.

    The recursion correctly walks ``and`` / ``or`` / ``not`` sub-trees
    so a nested field is gated the same as a top-level one. The dedup
    keys on ``check_<field>_permission`` method names for the lifetime
    of one top-level call; a field appearing in multiple ``or`` arms
    fires its gate ONCE per call (the gate's logic is idempotent, so
    multi-firing is functionally harmless but produces duplicate audit
    log entries, which the per-call dedup avoids).
    """
    fired: list[str] = []

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            fired.append("name")

    CategoryFilter._run_permission_checks(logic_input, request=HttpRequest())
    assert fired == ["name"]
    CategoryFilter._run_permission_checks(logic_input, request=HttpRequest())
    assert fired == ["name", "name"]


@pytest.mark.parametrize(
    ("logic_input", "message"),
    list(
        zip(
            [{"or_": {"name": "foo"}}, {"and_": ["bad_scalar"]}, {"not_": [{"name": "foo"}]}],
            [
                "takes a list of filter inputs",
                "must be a dict or filter-input",
                "takes a single filter input",
            ],
            strict=True,
        ),
    ),
    ids=["mapping-for-sequence", "scalar-element", "sequence-for-single"],
)
def test_run_permission_checks_rejects_malformed_logical_branch_before_hooks(
    logic_input: dict[str, object],
    message: str,
) -> None:
    """Malformed logical input is rejected before check_*_permission gates fire."""
    fired: list[str] = []

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            fired.append("name")

    with pytest.raises(ConfigurationError, match=message):
        CategoryFilter._run_permission_checks(logic_input, request=HttpRequest())
    assert fired == []


def test_run_permission_checks_dedups_child_gate_across_sibling_branches() -> None:
    """A child filterset gate fires once even when entered from sibling ``or`` arms.

    The ``_fired`` map is keyed by ``FilterSet`` class and shared across
    BOTH the logical-branch recursion and the child-filterset recursion.
    So ``or: [{shelves: {some: {...}}}, {shelves: {some: {...}}}]`` enters ``ShelfFilter``
    twice (once per arm) but its ``check_code_permission`` fires only
    once - the per-class set keyed on ``ShelfFilter`` dedups the second
    entry. The parent's per-branch ``check_shelves_permission`` likewise
    fires once (deduped on the parent's per-class set).
    """
    fired: list[str] = []

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def check_code_permission(self, _request: object) -> None:
            fired.append("shelf.code")

    class BranchFilter(FilterSet):
        shelves = RelatedFilter(ShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def check_shelves_permission(self, _request: object) -> None:
            fired.append("branch.shelves")

    BranchFilter._run_permission_checks(
        {
            "or_": [{"shelves": {"some": {"code": "a"}}}, {"shelves": {"some": {"code": "b"}}}],
        },
        request=HttpRequest(),
    )
    # Parent per-branch gate fires once; child class gate fires once -
    # NOT once per arm.
    assert fired.count("branch.shelves") == 1
    assert fired.count("shelf.code") == 1


@pytest.mark.django_db
def test_logic_arms_preserve_request_context() -> None:
    captured_requests: list[object] = []

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            captured_requests.append(self.request)
            return super().filter_queryset(queryset)

    request = HttpRequest()
    info = _make_info(request)
    CategoryFilter.apply_sync(
        {"and_": [{"name": "alpha"}]},
        Category.objects.all(),
        info,
    )
    assert captured_requests
    # First entry in captured_requests is from the parent category filter,
    # and subsequent are from the nested logic branch evaluation.
    # All of them must preserve the same HttpRequest object.
    assert all(req is request for req in captured_requests)


def test_permission_checks_run_only_through_apply_entrypoint() -> None:
    """``apply_*`` is the sole permission-aware entry; the bare ``.qs`` path does not gate.

    Permission hooks fire from ``_run_permission_checks``, which
    ``apply_sync`` / ``apply_async`` invoke up-front (recursing into nested
    branches). The tree-composition path
    (``filter_queryset`` -> ``_rows_for_branch`` -> ``.qs``) deliberately does
    NOT re-run permission checks -- it relies on that up-front call. This
    pins the contract: bypassing
    ``apply_*`` by constructing the filterset and reading ``.qs`` directly
    skips the gate, so ``apply_*`` must remain the only permission-aware
    entry point. If a future refactor moves filtering off ``apply_*`` this
    test fails loudly, so permissions are re-wired rather than silently lost.
    """
    fired: list[str] = []

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            fired.append("name")

    BranchFilter.apply_sync({"name": "alpha"}, library_models.Branch.objects.none(), _make_info())
    assert fired == ["name"]
    fired.clear()
    bare = BranchFilter(
        data={"name": "alpha"},
        queryset=library_models.Branch.objects.none(),
        request=HttpRequest(),
    )
    list(bare.qs)
    assert fired == []


@pytest.mark.parametrize(
    ("filter_input", "expected"),
    [
        pytest.param(
            {"shelves": {"some": {"code": {"exact": "AAA"}}}},
            ["branch.shelves"],
            id="one-hop",
        ),
        pytest.param(
            {"shelves": {"some": {"books": {"some": {"title": {"i_contains": "T"}}}}}},
            ["branch.shelves", "shelf.books", "title"],
            id="two-hops",
        ),
    ],
)
def test_apply_sync_nested_related_gate_fires_once_not_per_level(
    filter_input: dict[str, object],
    expected: list[str],
) -> None:
    """A nested ``RelatedFilter`` child gate fires exactly once through ``apply_sync``.

    Call-count has no wire shape. Nested denial over HTTP:
    ``test_products_api.py::test_products_items_related_category_name_permission_fires_for_anonymous``.

    The related-visibility derivation invokes the child filterset's
    ``apply_*``, and the top-level dedicated ``_run_permission_checks`` pass
    ALSO recurses into the child. Were the child to run its own
    ``_run_permission_checks`` too, a nested ``check_<field>_permission`` gate
    would fire once per enclosing level (twice at one level of relation
    nesting, three times at two levels, compounding with depth), breaking the
    documented contract that the derivation / tree-composition paths do NOT
    re-run permission checks (only the single up-front pass fires gates) and
    double-invoking side-effectful gates (audit logging, rate limiting,
    metrics). The derivation threads ``run_permissions=False`` into the
    child's ``apply_*`` calls so the child's gates fire only via the top-level
    pass.
    """
    fired: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    class BookType(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")

    assert registry.get(library_models.Book) is BookType

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact", "icontains"]}

        def check_title_permission(self, _request: object) -> None:
            fired.append("title")

    class ShelfFilter(FilterSet):
        books = RelatedFilter(BookFilter, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def check_books_permission(self, _request: object) -> None:
            fired.append("shelf.books")

    class BranchFilter(FilterSet):
        shelves = RelatedFilter(ShelfFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def check_shelves_permission(self, _request: object) -> None:
            fired.append("branch.shelves")

    BranchFilter.apply_sync(filter_input, library_models.Branch.objects.all(), _make_info())
    assert sorted(fired) == sorted(expected)


def test_apply_async_nested_related_gate_fires_once() -> None:
    """The async related derivation invokes the nested gate exactly once.

    Only the private callback count remains. HTTP denial and successful filtering
    belong to test_filter_apply_arguments_api.py and test_products_api.py.
    """
    fired: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact", "icontains"]}

        def check_code_permission(self, _request: object) -> None:
            fired.append("code")

    BranchFilter = _branch_filter(ShelfFilter)

    asyncio.run(
        BranchFilter.apply_async(
            {"shelves": {"some": {"code": {"i_contains": "AAA"}}}},
            library_models.Branch.objects.all(),
            _make_info(),
        ),
    )
    assert fired == ["code"]


@pytest.mark.django_db
def test_apply_sync_passes_constrained_queryset_to_filterset_instance() -> None:
    """Pipeline ordering - constraints land in `self.queryset`.

    `apply_sync` must apply `_apply_related_constraints` BEFORE
    constructing the `FilterSet` instance so the explicit
    `RelatedFilter(queryset=...)` ledger and the visibility queryset
    propagate through to `.qs` via `self.queryset`. A future refactor
    that instantiates first and mutates `self._queryset` afterwards
    would not carry the constraint through `BaseFilterSet`'s internal
    `filter_queryset` path; this test pins the order.
    """
    branch = library_models.Branch.objects.create(name="alpha")
    library_models.Shelf.objects.create(branch=branch, code="active")

    explicit_qs = library_models.Shelf.objects.filter(code="active")

    ShelfFilter = _shelf_filter()

    class ShelfType(DjangoType):
        """Registered target so the active ``shelves`` branch resolves."""

        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    captured: dict[str, list[QuerySet[django_models.Model] | None]] = {}
    real_init = FilterSet.__init__

    def spy_init(
        self: FilterSet,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[django_models.Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        # Record the `queryset` kwarg every consumer-`FilterSet` subclass
        # receives during this call. The active `shelves` branch's
        # visibility scoping constructs the child `ShelfFilter` first
        # (its `apply_sync` runs during `_derive_related_visibility_*`),
        # so the calls list interleaves child + parent constructions; the
        # test selects the parent (Branch-model) call by queryset model
        # rather than assuming a position.
        captured.setdefault("calls", []).append(queryset)
        real_init(self, data=data, queryset=queryset, request=request, prefix=prefix)

    class BranchFilter(FilterSet):
        shelves = RelatedFilter(ShelfFilter, field_name="shelves", queryset=explicit_qs)

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    FilterSet.__init__ = spy_init
    try:
        # Related-branch keys are stripped from the form-data dict
        # before form validation (`shelves` is owned by
        # `_apply_related_constraints`, not the parent's form), so
        # `apply_sync` returns normally. The contract this test
        # pins: the constructor's `queryset=` kwarg must
        # carry the `<rel>__in=<intersected>` clause already baked in.
        BranchFilter.apply_sync(
            {"shelves": {"some": {"code": "active"}}},
            library_models.Branch.objects.all(),
            _make_info(),
        )
    finally:
        FilterSet.__init__ = real_init

    # Select the parent (Branch-model) construction; child ShelfFilter
    # constructions from the visibility-scoping pass also land in `calls`.
    parent_querysets = [
        qs for qs in captured["calls"] if qs is not None and qs.model is library_models.Branch
    ]
    assert parent_querysets, "BranchFilter was never constructed with a queryset kwarg"
    parent_queryset = parent_querysets[0]
    # The constrained queryset reached `BranchFilter.__init__` BEFORE the
    # filterset was constructed; the SQL carries the branch's correlated
    # `EXISTS` restriction that `_apply_related_constraints` baked in.
    sql = str(parent_queryset.query).lower()
    assert "library_shelf" in sql
    assert "active" in sql


def test_get_filters_skips_none_target_related_filter() -> None:
    """A ``RelatedFilter(None, ...)`` placeholder expands to nothing.

    ``_expand_related_filter`` returns an empty mapping when the target
    filterset is unresolved (``None``), so no ``<rel>__<lookup>`` keys
    leak into ``get_filters()``.
    """

    class PlaceholderFilter(FilterSet):
        rel = RelatedFilter(None, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    filters = PlaceholderFilter.get_filters()
    assert not any(name.startswith("rel__") for name in filters)


@pytest.mark.parametrize(
    "value",
    [object()],
    ids=["object"],
)
def test_normalize_input_rejects_an_opaque_python_object(value: object) -> None:
    """An opaque Python object has no JSON or input-dataclass mapping protocol."""

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    with pytest.raises(ConfigurationError, match=r"skip every check_\* permission gate"):
        BranchFilter._normalize_input(value)


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        pytest.param("package-scalar", {"fines_0": 1, "fines_1": 5}, id="package-scalar"),
        pytest.param(
            "upstream-scalar",
            {"upstream_fines_min": 1, "upstream_fines_max": 5},
            id="upstream-scalar",
        ),
        pytest.param(
            "operator-bag",
            {"lifetime_fines_cents__range_0": 1, "lifetime_fines_cents__range_1": 5},
            id="operator-bag",
        ),
    ],
)
def test_range_patch_dict_values_still_merge_their_widget_keys(
    shape: str,
    expected: dict[str, int],
) -> None:
    """Each range normalizer merges its patch under the keys its own widget reads.

    The scalar and operator-bag entry paths both keep their range-filter exemption from
    dict-valued scalar rejection, including django-filter's distinct min/max suffixes.
    """

    @dataclasses.dataclass
    class _NameBag:
        range: object = None

    class PatronFilter(FilterSet):
        fines = RangeFilter(field_name="lifetime_fines_cents")
        upstream_fines = django_filters.RangeFilter(field_name="lifetime_fines_cents")
        lifetime_fines_cents__range = RangeFilter(
            field_name="lifetime_fines_cents",
            lookup_expr="range",
        )

        class Meta:
            model = library_models.Patron
            fields = []

    inputs: dict[str, dict[str, object]] = {
        "package-scalar": {"fines": {"start": 1, "end": 5}},
        "upstream-scalar": {"upstream_fines": {"start": 1, "end": 5}},
        "operator-bag": {
            "lifetime_fines_cents_range": _NameBag(range={"start": 1, "end": 5}),
        },
    }
    assert PatronFilter._normalize_input(inputs[shape]) == expected


def test_an_object_sent_to_an_unserved_relation_leaf_is_refused_naming_its_remedies() -> None:
    """An object sent through ``apply_sync`` to a leaf over a relation is refused in its set's words.

    No type serves the set, so nothing typed the leaf at build; the request asks whether one
    value is a ``JSON`` object (``publishes_json_value``), which types the leaf from its
    relation and refuses it with the remedies a ``FilterSet`` has.
    """

    class UnservedShelfFilter(FilterSet):
        holder = CharFilter(field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = []

    with pytest.raises(ConfigurationError) as excinfo:
        _ = UnservedShelfFilter.apply_sync(
            {"holder": {"exact": {"pk": 1}}},
            library_models.Shelf.objects.all(),
            _make_info(),
        )

    assert str(excinfo.value) == (
        "UnservedShelfFilter: CharFilter on 'branch' reads Shelf.branch, a ForeignKey no "
        "SCALAR_MAP entry types, so nothing types its input; filter by the related row's key "
        "through 'branch' in Meta.fields or a ModelChoiceFilter / ModelMultipleChoiceFilter, "
        "name the related column past it (field_name 'branch__id'), or filter the related row's "
        "own fields through a RelatedFilter."
    )


#: The refusal a temporal value the queryset's database cannot bind answers.
_UNBINDABLE = [{"message": "Enter a value the database can represent.", "code": "invalid"}]


def _form_errors(filterset: FilterSet) -> object:
    """The errors the typed path refuses ``filterset``'s input with, or none where it passes."""
    try:
        type(filterset)._validate_form_or_raise(filterset)
    except GraphQLError as error:
        extensions: dict[str, object] = error.extensions or {}
        assert extensions["code"] == "FILTER_INVALID"
        return extensions["errors"]
    return {}


_PLUS_FIVE = datetime.timezone(datetime.timedelta(hours=5))


#: A datetime projecting into year 0, a bindable datetime, and an aware time.
_BEFORE_YEAR_ONE = datetime.datetime(1, 1, 1, tzinfo=_PLUS_FIVE)


_BINDABLE_DATETIME = datetime.datetime(2021, 6, 15, 9, 30, tzinfo=datetime.timezone.utc)


_AWARE_TIME = datetime.time(9, 30, tzinfo=datetime.timezone.utc)


def _temporal_filter_class() -> type[FilterSet]:
    """Only the temporal declarations used by validation-only internal observations.

    Real declared filter families and their backend verdicts live in
    ``test_declared_temporal_bindability_api.py``, ``test_explicit_temporal_arguments_api.py``
    and ``test_scalar_predicate_binding_api.py``.
    """

    class SpecimenFilter(FilterSet):
        taken_before = django_filters.DateTimeFilter(field_name="occurred_at", lookup_expr="lt")
        clock_time = django_filters.TimeFilter(field_name="occurred_at__time")
        mixed_below = django_filters.NumberFilter(field_name="mixed", lookup_expr="lt")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    return SpecimenFilter


def _specimens_with_unresolved_output() -> QuerySet[scalar_models.ScalarSpecimen]:
    """An unresolved decimal/float sum used only by validation-time observations.

    Django cannot execute this expression without an explicit output field.
    """
    return scalar_models.ScalarSpecimen.objects.annotate(
        mixed=models.F("price") + models.F("score"),
    )


@pytest.mark.django_db
def test_an_annotation_without_an_output_field_has_no_bind_target() -> None:
    """An unresolved output expression supplies no column to the validator's bind ask.

    This is validation-only: Django cannot execute the mixed decimal/float expression
    without an explicit output field. Bindable consumer declarations are exercised by
    the native HTTP rows in ``test_declared_temporal_bindability_api.py`` and
    ``test_explicit_temporal_arguments_api.py``.
    """
    specimen_filter = _temporal_filter_class()
    filterset = specimen_filter(
        data={"mixed_below": 5},
        queryset=_specimens_with_unresolved_output(),
    )
    specimen_filter._validate_form_or_raise(filterset)


def _specimens_in_years() -> dict[str, scalar_models.ScalarSpecimen]:
    """Four specimens by label, each dated on its date and datetime column alike.

    ``new-year-2021`` falls on 2021-01-01, a Friday in ISO week 53 of 2020, so its
    ``iso_year`` is 2020 where its ``year`` is 2021.
    """
    days = {
        "mid-2019": datetime.date(2019, 6, 15),
        "mid-2020": datetime.date(2020, 6, 15),
        "new-year-2021": datetime.date(2021, 1, 1),
        "mid-2022": datetime.date(2022, 6, 15),
    }
    return {
        label: scalar_models.ScalarSpecimen.objects.create(
            label=label,
            occurred_on=day,
            occurred_at=datetime.datetime.combine(
                day,
                datetime.time(12),
                tzinfo=datetime.timezone.utc,
            ),
            occurred_time=datetime.time(12),
            external_id=uuid.uuid4(),
        )
        for label, day in days.items()
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "labels"),
    [
        pytest.param({"years_among": [2020, 2022]}, ["mid-2020", "mid-2022"], id="list-in"),
        pytest.param({"days_among": [datetime.date(2021, 1, 1)]}, ["new-year-2021"], id="date-in"),
        pytest.param(
            {"years_span_0": 2019, "years_span_1": 2020},
            ["mid-2019", "mid-2020"],
            id="range",
        ),
    ],
)
def test_declared_filter_through_a_lookup_expr_transform_cleans_values_as_its_output(
    data: dict[str, object],
    labels: list[str],
) -> None:
    """A ``ListFilter`` / ``RangeFilter`` whose ``lookup_expr`` carries a transform cleans its output.

    Each member or bound is a value of the transform's output (``year``'s ``IntegerField``,
    ``date``'s ``DateField``), the type its input is published as, so it is cleaned as one
    and filters by it, never refused by the datetime column's own form field.
    """

    class TransformLookupFilter(FilterSet):
        years_among = ListFilter(field_name="occurred_at", lookup_expr="year__in")
        days_among = ListFilter(field_name="occurred_at", lookup_expr="date__in")
        years_span = RangeFilter(field_name="occurred_at", lookup_expr="year__range")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    _ = _specimens_in_years()
    filterset = TransformLookupFilter(
        data=data,
        queryset=scalar_models.ScalarSpecimen.objects.order_by("occurred_at"),
    )

    TransformLookupFilter._validate_form_or_raise(filterset)
    assert list(filterset.qs.values_list("label", flat=True)) == labels


class _DateTransformFilter(FilterSet):
    """A ``date__in`` list, a ``date__range`` and a bare ``date`` range over a datetime column."""

    days_among = ListFilter(field_name="occurred_at", lookup_expr="date__in")
    days_span = RangeFilter(field_name="occurred_at", lookup_expr="date__range")
    days_to = RangeFilter(field_name="occurred_at", lookup_expr="date")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


#: A datetime stamp, which the ``date`` transform's ``DateField`` cannot clean.
_STAMP = "2020-06-15T11:00:00Z"
_INVALID_DATE = [{"message": "Enter a valid date.", "code": "invalid"}]
_DATE_TRANSFORM_STAMPS = [
    pytest.param(
        "days_among",
        {"days_among": [_STAMP]},
        {"days_among": {"date_in": [_STAMP]}},
        id="date-in",
    ),
    pytest.param(
        "days_span",
        {"days_span_0": _STAMP, "days_span_1": _STAMP},
        {"days_span": {"date_range": {"start": _STAMP, "end": _STAMP}}},
        id="date-range-both",
    ),
    pytest.param(
        "days_to",
        {"days_to_1": _STAMP},
        {"days_to": {"date": {"end": _STAMP}}},
        id="bare-date-lone-end",
    ),
]


@pytest.mark.parametrize(("form_key", "data", "criteria"), _DATE_TRANSFORM_STAMPS)
def test_a_datetime_stamp_through_a_declared_date_transform_is_no_valid_date(
    form_key: str,
    data: dict[str, object],
    criteria: dict[str, object],
) -> None:
    """A stamp sent to a ``date`` transform is refused as a date, never cleaned as the column.

    The live ``Date`` scalar refuses the stamp before any form, so only raw form data and
    ``apply_sync`` reach it: each member or bound is cleaned by the transform's output
    (``DateField``), as ``Enter a valid date.``, where the datetime column's own form field
    would accept it.
    """
    filterset = _DateTransformFilter(
        data=data,
        queryset=scalar_models.ScalarSpecimen.objects.all(),
    )

    assert not filterset.is_valid()
    assert require_instance(filterset.errors, ErrorDict).get_json_data() == {
        form_key: _INVALID_DATE,
    }
    with pytest.raises(GraphQLError) as excinfo:
        _ = _DateTransformFilter.apply_sync(
            criteria,
            scalar_models.ScalarSpecimen.objects.all(),
            _make_info(),
        )
    assert excinfo.value.message == "Invalid filter input"
    assert excinfo.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {form_key: _INVALID_DATE},
    }


#: UTC offsets PostgreSQL refuses: 16:00 or more, and (bound as text, as Django's
#: default psycopg cursor binds) a fraction of a second.
_PLUS_SIXTEEN = datetime.timezone(datetime.timedelta(hours=16))


_HALF_SECOND_OFFSET = datetime.timezone(datetime.timedelta(hours=1, microseconds=500_000))


_AT_PLUS_SIXTEEN = datetime.datetime(2021, 6, 16, 1, 30, tzinfo=_PLUS_SIXTEEN)


class _RefusingOperations(SQLiteOperations):
    """SQLite's operations, whose datetime adapter refuses every value, as a backend's own refusal does."""

    @override
    def adapt_datetimefield_value(self, value: datetime.datetime | None) -> str | None:
        raise ValueError(value)


class _BindingOperations(SQLiteOperations):
    """SQLite's operations, whose datetime adapter binds every value it is handed."""

    @override
    def adapt_datetimefield_value(self, value: datetime.datetime | None) -> str | None:
        return None if value is None else value.isoformat()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("operations", "value", "errors"),
    [
        pytest.param(
            _RefusingOperations,
            _BINDABLE_DATETIME,
            {"taken_before": _UNBINDABLE},
            id="refusing-database",
        ),
        pytest.param(_BindingOperations, _BEFORE_YEAR_ONE, {}, id="binding-database"),
    ],
)
def test_temporal_value_is_held_to_the_database_the_queryset_runs_on(
    operations: type[BaseDatabaseOperations],
    value: datetime.datetime,
    errors: dict[str, object],
) -> None:
    """The rule asks the connection of the queryset's own alias, not ``default``'s.

    On a stand-in alias whose adapter refuses every datetime, one ``default`` binds is
    refused; on one whose adapter binds every datetime, one the SQLite, MySQL and Oracle
    adapters refuse passes.
    """
    alias = "temporal_stand_in"
    wrapper = connections.create_connection(DEFAULT_DB_ALIAS)
    wrapper.ops = operations(wrapper)
    connections[alias] = wrapper
    specimen_filter = _temporal_filter_class()
    try:
        filterset = specimen_filter(
            data={"taken_before": value},
            queryset=_specimens_with_unresolved_output().using(alias),
        )
        answered = _form_errors(filterset)
    finally:
        del connections[alias]
    assert answered == errors


class _RecordingRouter:
    """A database router recording each model it is asked to route a read for."""

    def __init__(self) -> None:
        self.asked: list[type[models.Model]] = []

    def db_for_read(self, model: type[models.Model], **_hints: object) -> None:
        self.asked.append(model)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "asked"),
    [
        pytest.param({"label": "alpha"}, [], id="non-temporal"),
        pytest.param(
            {"occurred_at": _BINDABLE_DATETIME},
            [scalar_models.ScalarSpecimen],
            id="temporal",
        ),
    ],
)
def test_queryset_alias_is_resolved_only_for_a_temporal_leaf(
    data: dict[str, object],
    asked: list[type[models.Model]],
) -> None:
    """The queryset's alias, which asks the router, is read only when a leaf is temporal."""

    class SpecimenFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"label": ["exact"], "occurred_at": ["exact"]}

    router = _RecordingRouter()
    with override_settings(DATABASE_ROUTERS=[router]):
        filterset = SpecimenFilter(data=data, queryset=scalar_models.ScalarSpecimen.objects.all())

        SpecimenFilter._validate_form_or_raise(filterset)
    assert router.asked == asked


def _recording_override(kind: str, applied: list[object]) -> type[django_filters.DateTimeFilter]:
    """A consumer ``DateTimeFilter`` subclass whose class-level ``filter`` records each value.

    ``method`` overrides it with a plain method, ``staticmethod`` with a static method and
    ``type`` with a plain function, the last two in a class built at runtime by ``type()``.
    """

    def record(qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        applied.append(value)
        return qs

    if kind == "staticmethod":
        return type(
            "StaticRecording",
            (django_filters.DateTimeFilter,),
            {"filter": staticmethod(record)},
        )
    if kind == "type":

        def bound_record(_self: object, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            return record(qs, value)

        return type("DynamicRecording", (django_filters.DateTimeFilter,), {"filter": bound_record})

    class MethodRecording(django_filters.DateTimeFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            return record(qs, value)

    return MethodRecording


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["method", "staticmethod", "type"])
def test_a_class_level_filter_override_is_not_invoked_during_form_validation(kind: str) -> None:
    """Validation leaves the exact private invocation list empty before queryset filtering.

    The method, static-method and type-built override declarations retain this timing
    observation: an HTTP response cannot expose the list before queryset filtering.
    Their real payload and single approval-table read are exercised over
    HTTP by ``test_scalar_predicate_binding_api.py``.
    """
    applied: list[object] = []
    recording = _recording_override(kind, applied)

    class RecordingFilter(FilterSet):
        day_of = recording(field_name="occurred_at", lookup_expr="date")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    filterset = RecordingFilter(
        data={"day_of": _BEFORE_YEAR_ONE},
        queryset=scalar_models.ScalarSpecimen.objects.all(),
    )

    RecordingFilter._validate_form_or_raise(filterset)
    assert applied == []


@pytest.mark.django_db
def test_value_is_asked_free_of_the_querysets_slice() -> None:
    """A sliced queryset is asked without its slice, so a bindable value passes.

    Django refuses to filter a sliced queryset (``TypeError``); the ask builds the
    filter's clause on a copy holding no slice, so that refusal never reads as an
    unbindable value.
    """
    specimen_filter = _temporal_filter_class()
    filterset = specimen_filter(
        data={"taken_before": _BINDABLE_DATETIME},
        queryset=_specimens_with_unresolved_output()[:5],
    )

    specimen_filter._validate_form_or_raise(filterset)


class _ChildCustomizingSpecimenFilter(FilterSet):
    """A specimen filterset whose ``__init__`` override projects its filters onto a parent."""

    instant_day_of = django_filters.DateTimeFilter(field_name="occurred_at", lookup_expr="date")
    own_day_of = django_filters.DateTimeFilter(
        field_name="occurred_at",
        lookup_expr="date",
        method="keep_every_row",
    )

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []

    @override
    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[dj_models.Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)

    def keep_every_row(
        self,
        queryset: QuerySet[scalar_models.ScalarSpecimen],
        _name: str,
        _value: object,
    ) -> QuerySet[scalar_models.ScalarSpecimen]:
        return queryset


@pytest.mark.parametrize("form_key", ["partner__instant_day_of", "partner__own_day_of"])
def test_a_child_init_override_constructs_projected_filter_copies(form_key: str) -> None:
    """A child initializer's projected copy has the package's exact internal wrapper class.

    A response cannot expose this class identity. Runtime date and consumer-method
    behavior, including the method's approval-table cost, is exercised over HTTP in
    ``test_scalar_predicate_binding_api.py``.
    """

    class PartnerParent(FilterSet):
        partner = RelatedFilter(_ChildCustomizingSpecimenFilter, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    assert isinstance(PartnerParent.get_filters()[form_key], ProjectedChildFilter)


_TEXT_BINDING_MODES = frozenset(
    mode for mode, (_driver, _cursor, client_side) in BINDING_MODES.items() if client_side
)
# id: (form data, form key, the binding modes refusing it).
_COMPILED_OFFSET_ROWS: dict[str, tuple[dict[str, object], str, frozenset[str]]] = {
    "time-transform-16-00": (
        {"clock_time": datetime.time(12, tzinfo=_PLUS_SIXTEEN)},
        "clock_time",
        frozenset(BINDING_MODES),
    ),
    "time-transform-half-second": (
        {"clock_time": datetime.time(12, tzinfo=_HALF_SECOND_OFFSET)},
        "clock_time",
        _TEXT_BINDING_MODES,
    ),
    "time-transform": ({"clock_time": _AWARE_TIME}, "clock_time", frozenset()),
    "datetime-16-00": ({"taken_before": _AT_PLUS_SIXTEEN}, "taken_before", _TEXT_BINDING_MODES),
}


_COMPILED_OFFSET_ACCEPTED = [
    pytest.param(mode, data, form_key, id=f"{row}-{mode}")
    for row, (data, form_key, refusing) in _COMPILED_OFFSET_ROWS.items()
    for mode in BINDING_MODES
    if mode not in refusing
]
_COMPILED_OFFSET_REFUSED = [
    pytest.param(mode, data, form_key, id=f"{row}-{mode}")
    for row, (data, form_key, refusing) in _COMPILED_OFFSET_ROWS.items()
    for mode in BINDING_MODES
    if mode in refusing
]


@pytest.mark.parametrize(("mode", "data", "form_key"), _COMPILED_OFFSET_ACCEPTED)
def test_compiled_predicate_binds_an_offset_postgresql_accepts(
    mode: str,
    data: dict[str, object],
    form_key: str,
) -> None:
    """A compiled parameter within PostgreSQL's offset rule for its binding mode validates.

    ``test_compiled_predicate_is_held_to_the_utc_offsets_postgresql_refuses`` holds the
    refused rows.
    """
    driver, cursor_factory, _client_side = BINDING_MODES[mode]
    specimen_filter = _temporal_filter_class()
    with postgresql_stand_in(driver, cursor_factory) as alias:
        filterset = specimen_filter(
            data=data,
            queryset=_specimens_with_unresolved_output().using(alias),
        )
        specimen_filter._validate_form_or_raise(filterset)
    assert filterset.form.errors.get_json_data() == {}
    assert form_key in filterset.form.cleaned_data


@pytest.mark.parametrize(("mode", "data", "form_key"), _COMPILED_OFFSET_REFUSED)
def test_compiled_predicate_is_held_to_the_utc_offsets_postgresql_refuses(
    mode: str,
    data: dict[str, object],
    form_key: str,
) -> None:
    """The parameters a filter's compiled predicate binds are held to PostgreSQL's offset rule.

    A stand-in alias carries each binding mode: bound as text a time through a datetime's
    ``time`` transform, or a datetime, is refused for an offset of 16:00 or more or one
    with a fraction of a second; bound on the server only a time's 16:00 is.
    """
    driver, cursor_factory, _client_side = BINDING_MODES[mode]
    specimen_filter = _temporal_filter_class()
    with postgresql_stand_in(driver, cursor_factory) as alias:
        filterset = specimen_filter(
            data=data,
            queryset=_specimens_with_unresolved_output().using(alias),
        )
        with pytest.raises(GraphQLError) as excinfo:
            specimen_filter._validate_form_or_raise(filterset)
    assert excinfo.type is GraphQLError
    assert excinfo.value.message == "Invalid filter input"
    assert excinfo.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {form_key: _UNBINDABLE},
    }


def _stamped_shelf_filter_class(
    array_of: Callable[[django_models.Field[Never, object]], django_models.Field[Never, object]],
) -> tuple[type[django_models.Model], type[FilterSet]]:
    """A model with arrays of datetimes and of times, and a filterset through every shape they bind.

    ``array_of`` builds each array column. The whole-array ``contains`` and ``exact``, the
    first element (index ``0``) and the first two (slice ``0_2``), each element wrapped in an
    ``ARRAY[...]`` of its own parameters on PostgreSQL, and ``gt``, which binds the list as
    one parameter. Query-build only (``managed = False``): the rule compiles the filter's
    predicate and never runs it.
    """

    class StampedShelf(django_models.Model):
        stamps = array_of(django_models.DateTimeField())
        clocks = array_of(django_models.TimeField())
        grid = array_of(array_of(django_models.DateTimeField()))

        class Meta:
            managed = False
            app_label = "test_array_bind_ask"

    class StampedShelfFilter(FilterSet):
        stamps_contain = ArrayFilter(field_name="stamps", lookup_expr="contains")
        stamps_are = ArrayFilter(field_name="stamps", lookup_expr="exact")
        first_stamp = django_filters.DateTimeFilter(field_name="stamps__0")
        first_two_stamps = ArrayFilter(field_name="stamps__0_2", lookup_expr="exact")
        stamps_after = ArrayFilter(field_name="stamps", lookup_expr="gt")
        clocks_contain = ArrayFilter(field_name="clocks", lookup_expr="contains")
        first_clock = django_filters.TimeFilter(field_name="clocks__0")
        clocks_after = ArrayFilter(field_name="clocks", lookup_expr="gt")
        grid_contain = ArrayFilter(field_name="grid", lookup_expr="contains")

        class Meta:
            model = StampedShelf
            fields = []

    return StampedShelf, StampedShelfFilter


@pytest.mark.parametrize("mode", list(BINDING_MODES))
def test_array_leaf_list_parameter_is_held_to_the_text_rule_in_every_binding_mode(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """A temporal array leaf is asked wherever ``django.contrib.postgres`` is unavailable too.

    On the ``ArrayField`` double a ``gt`` binds the list as one parameter, as a real
    ``ArrayField``'s does, whose elements are held to the text rule in every binding mode:
    a datetime at +16:00 is refused.
    """
    patch_array_field(monkeypatch)
    model, shelf_filter = _stamped_shelf_filter_class(FakeArrayField)
    driver, cursor_factory, _ = BINDING_MODES[mode]
    with postgresql_stand_in(driver, cursor_factory) as alias:
        filterset = shelf_filter(
            data={"stamps_after": [_AT_PLUS_SIXTEEN]},
            queryset=model.objects.using(alias),
        )
        with pytest.raises(GraphQLError) as excinfo:
            shelf_filter._validate_form_or_raise(filterset)
    assert excinfo.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {"stamps_after": _UNBINDABLE},
    }


def _specimens_priced() -> QuerySet[scalar_models.ScalarSpecimen]:
    """Every specimen, annotated with its ``price`` as an unbounded ``DecimalField``."""
    return scalar_models.ScalarSpecimen.objects.annotate(
        loose_price=models.ExpressionWrapper(
            models.F("price"),
            output_field=models.DecimalField(max_digits=None, decimal_places=None),
        ),
    )


#: A spelling past PostgreSQL ``numeric``'s format by the integer digits, by the fraction
#: digits, by the fraction digits alone at the format's edge, and by written trailing zeros.
_NEGATIVE_HUGE = "-1e1000000"


_TINY = "1e-1000000"


#: A decimal spelling past PostgreSQL ``numeric``'s fractional-digit limit.
_PAST_FRACTION = "1e-16384"


@pytest.mark.skipif(
    connections["default"].vendor != "sqlite",
    reason="pins how SQLite compares a decimal filter value, as a double",
)
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "labels"),
    [
        pytest.param({"price": _TINY}, ["zero"], id="exact-tiny"),
        pytest.param({"price__in": f"5,{_TINY}"}, ["zero"], id="in-tiny"),
        pytest.param({"price__range": f"{_TINY},0.2"}, ["zero"], id="range-start-tiny"),
        pytest.param({"price__lt": _TINY}, [], id="lt-tiny"),
        pytest.param(
            {"price": "0.30000000000000000000001"},
            ["tenths"],
            id="exact-past-15-digits",
        ),
        pytest.param({"price": "0.30000000000001"}, [], id="exact-within-15-digits"),
        pytest.param({"price__lt": _NEGATIVE_HUGE}, [], id="lt-negative-huge"),
        pytest.param(
            {"price__range": f"{_NEGATIVE_HUGE},0.5"},
            ["tenths", "zero"],
            id="range-start-negative-huge",
        ),
    ],
)
def test_decimal_filter_value_compares_as_a_double_on_sqlite(
    data: dict[str, object],
    labels: list[str],
) -> None:
    """On SQLite a decimal filter value is compared as a double, not refused for its spelling.

    Django binds a ``Decimal`` as its text and the column's ``NUMERIC`` affinity reads it as
    a double, so a non-zero value below the smallest double compares as zero (``exact``,
    ``in`` and a ``range`` start match a stored zero, ``lt`` drops it) and a value differing
    from a stored one only past a double's 15 to 17 significant digits can compare equal to
    it, while a value past the largest double compares as an infinity and answers the rows it
    orders.
    """
    for label, price in (("zero", "0"), ("tenths", "0.3"), ("one", "1")):
        specimen = _make_scalar_specimen(label)
        specimen.price = Decimal(price)
        specimen.save(update_fields=["price"])
    priced_filter = priced_filter_class()
    filterset = priced_filter(data=data, queryset=_specimens_priced())
    priced_filter._validate_form_or_raise(filterset)
    assert sorted(filterset.qs.values_list("label", flat=True)) == labels


class _PreparedCountedArrayField(FakeArrayField):
    """A ``len``-carrying ``ArrayField`` double that prepares each element as a real one does.

    ``ArrayField.get_db_prep_value`` prepares a list element by element through its
    ``base_field``, so an integer element a form cleans to a ``Decimal`` binds as an
    ``int``.
    """

    @override
    def get_db_prep_value(
        self,
        value: object,
        connection: BaseDatabaseWrapper,
        prepared: bool = False,
    ) -> object:
        if is_list_or_tuple(value):
            return [
                self.base_field.get_db_prep_value(element, connection, prepared=False)
                for element in value
            ]
        return value


class _SmallCountedShelf(django_models.Model):
    """A table with an array of small integers, its ``len`` registered as a real one's is.

    Query-build only (``managed = False``): the bind ask compiles, never runs, its clause.
    """

    counts = _PreparedCountedArrayField(django_models.SmallIntegerField())

    class Meta:
        managed = False
        app_label = "test_small_integer_array_double"


@pytest.mark.parametrize(
    ("form_key", "value", "errors"),
    [
        pytest.param(
            "counts_after",
            ["1", str(2**15)],
            {"counts_after": _UNBINDABLE},
            id="gt-member-past-int16",
        ),
        pytest.param("counts_after", ["1", str(2**15 - 1)], {}, id="gt-member-max-int16"),
        pytest.param("counts__len__in", str(2**15), {}, id="len-past-int16"),
    ],
)
def test_integer_array_leaf_is_asked_wherever_django_contrib_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    form_key: str,
    value: object,
    errors: dict[str, object],
) -> None:
    """An integer array leaf is asked on the ``ArrayField`` double too.

    A ``gt`` binds the list as one parameter, each integer of which is held to the
    element's range the connection states (Django's default ranges, PostgreSQL's: 16 bits
    for a ``SmallIntegerField``), while the array's ``len`` is held to its own
    ``IntegerField`` output's.
    """
    patch_array_field(monkeypatch)

    class SmallCountedShelfFilter(FilterSet):
        counts_after = ArrayFilter(field_name="counts", lookup_expr="gt")

        class Meta:
            model = _SmallCountedShelf
            fields = {"counts": ["len__in"]}

    monkeypatch.setattr(
        connection.ops,
        "integer_field_range",
        _default_range_operations(connection).integer_field_range,
    )
    filterset = SmallCountedShelfFilter(
        data={form_key: value},
        queryset=_SmallCountedShelf.objects.all(),
    )
    assert _form_errors(filterset) == errors


class _GriddedShelf(django_models.Model):
    """A table with flat and nested arrays of integers, dates and text.

    Query-build only (``managed = False``): the bind ask compiles, never runs, its clause.
    """

    counts = FakeArrayField(django_models.IntegerField())
    grid = FakeArrayField(FakeArrayField(django_models.IntegerField()))
    calendar = FakeArrayField(FakeArrayField(django_models.DateField()))
    clocks = FakeArrayField(FakeArrayField(django_models.TimeField()))
    stamps = FakeArrayField(FakeArrayField(django_models.DateTimeField()))
    labels = FakeArrayField(FakeArrayField(django_models.TextField()))

    class Meta:
        managed = False
        app_label = "test_nested_array_leaf"


def _gridded_shelf_filter_classes(
    *,
    iso: bool = False,
) -> tuple[type[FilterSet], type[django_filters.FilterSet]]:
    """A package and a plain django-filter filterset reaching ``_GriddedShelf``'s arrays.

    Each declares the whole-array ``exact`` on each column, the first element of ``grid``
    (index ``0``, a flat array of integers) spelled in the ``field_name`` and in the
    ``lookup_expr``, and an ``in`` over ``grid`` and over ``counts``, each member a whole
    array value.
    """
    temporal_filter = django_filters.IsoDateTimeFilter if iso else django_filters.DateTimeFilter

    class GriddedShelfFilter(FilterSet):
        counts_are = ArrayFilter(field_name="counts", lookup_expr="exact")
        grid_are = ArrayFilter(field_name="grid", lookup_expr="exact")
        first_row_is = ArrayFilter(field_name="grid__0", lookup_expr="exact")
        first_row_holds = ArrayFilter(field_name="grid", lookup_expr="0__contains")
        grid_among = ListFilter(field_name="grid", lookup_expr="in")
        counts_among = ListFilter(field_name="counts", lookup_expr="in")
        calendar_are = ArrayFilter(field_name="calendar", lookup_expr="exact")
        calendar_among = ListFilter(field_name="calendar", lookup_expr="in")
        clocks_among = ListFilter(field_name="clocks", lookup_expr="in")
        stamps_among = ListFilter(field_name="stamps", lookup_expr="in")
        labels_among = ListFilter(field_name="labels", lookup_expr="in")
        labels_are = ArrayFilter(field_name="labels", lookup_expr="exact")

        class Meta:
            model = _GriddedShelf
            fields = []
            filter_overrides = {django_models.DateTimeField: {"filter_class": temporal_filter}}

    class PlainGriddedShelfFilter(django_filters.FilterSet):
        counts_are = ArrayFilter(field_name="counts", lookup_expr="exact")
        grid_are = ArrayFilter(field_name="grid", lookup_expr="exact")
        first_row_is = ArrayFilter(field_name="grid__0", lookup_expr="exact")
        first_row_holds = ArrayFilter(field_name="grid", lookup_expr="0__contains")
        grid_among = ListFilter(field_name="grid", lookup_expr="in")
        counts_among = ListFilter(field_name="counts", lookup_expr="in")
        calendar_are = ArrayFilter(field_name="calendar", lookup_expr="exact")
        calendar_among = ListFilter(field_name="calendar", lookup_expr="in")
        clocks_among = ListFilter(field_name="clocks", lookup_expr="in")
        stamps_among = ListFilter(field_name="stamps", lookup_expr="in")
        labels_among = ListFilter(field_name="labels", lookup_expr="in")
        labels_are = ArrayFilter(field_name="labels", lookup_expr="exact")

        class Meta:
            model = _GriddedShelf
            fields = []
            filter_overrides = {django_models.DateTimeField: {"filter_class": temporal_filter}}

    return GriddedShelfFilter, PlainGriddedShelfFilter


def _gridded_shelf_filterset(parent: str, data: QueryDict | dict[str, object]) -> BaseFilterSet:
    """The ``parent`` (``package`` / ``django-filter``) gridded filterset over ``data``."""
    package, plain = _gridded_shelf_filter_classes()
    shelf_filter = package if parent == "package" else plain
    return shelf_filter(data=data, queryset=_GriddedShelf.objects.all())


#: A nested value holding one empty row.
_EMPTY_ROW: list[list[object]] = [[]]


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("form_key", "value", "cleaned"),
    [
        pytest.param("grid_are", [["1", "2"]], [[Decimal(1), Decimal(2)]], id="nested-integers"),
        pytest.param("grid_are", [1, "2"], [Decimal(1), Decimal(2)], id="flat-list-of-leaves"),
        pytest.param("grid_are", [[None, "1"]], [[None, Decimal(1)]], id="none-member"),
        pytest.param("grid_are", (("1",),), [[Decimal(1)]], id="tuples"),
        pytest.param("grid_are", [[["1"]]], [[[Decimal(1)]]], id="deeper-than-the-column"),
        pytest.param("grid_are", [None], [None], id="none-row"),
        pytest.param("grid_are", [], [], id="empty"),
        pytest.param("grid_are", _EMPTY_ROW, _EMPTY_ROW, id="empty-row"),
        pytest.param("grid_are", None, None, id="no-value"),
        pytest.param(
            "grid_among",
            [[["1", "2"]]],
            [[[Decimal(1), Decimal(2)]]],
            id="in-over-nested",
        ),
        pytest.param(
            "calendar_are",
            [["2026-10-01"]],
            [[datetime.date(2026, 10, 1)]],
            id="nested-dates",
        ),
        pytest.param("labels_are", [["  ab  ", None]], [["ab", None]], id="nested-text"),
        pytest.param(
            "counts_among",
            [[1, "2"], [None]],
            [[Decimal(1), Decimal(2)], [None]],
            id="in-over-flat",
        ),
    ],
)
def test_nested_array_leaf_is_cleaned_as_its_innermost_column(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    form_key: str,
    value: object,
    cleaned: object,
) -> None:
    """Every member of a nested ``ArrayField`` value is cleaned as the innermost column.

    Under a whole-array lookup a list or tuple member is descended at any depth, so a flat
    list of leaves and a value nested deeper than the column clean alike; each member of an
    ``in`` is one value of the column, held to its depth
    (``test_a_nested_array_in_member_is_held_to_the_columns_depth``); a ``None`` stays
    ``None`` at any depth, inside an ``in`` member too; under the package ``FilterSet`` and
    a plain django-filter one. The filtered queryset builds over the cleaned value.
    """
    patch_array_field(monkeypatch)
    filterset = _gridded_shelf_filterset(parent, {form_key: value})
    form = filterset.form
    assert form.is_valid(), form.errors
    assert form.cleaned_data[form_key] == cleaned
    assert filterset.qs.model is _GriddedShelf


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("form_key", "value", "message"),
    [
        pytest.param("grid_are", [["abc"]], "Enter a number.", id="nested-text-member"),
        pytest.param("grid_are", [[["abc"]]], "Enter a number.", id="deeper-text-member"),
        pytest.param("grid_among", [[["abc"]]], "Enter a number.", id="in-over-nested"),
        pytest.param("calendar_are", [["notadate"]], "Enter a valid date.", id="nested-date"),
        pytest.param("counts_are", [[1]], "Enter a number.", id="flat-column-list-member"),
        pytest.param("first_row_is", [[1]], "Enter a number.", id="index-reads-a-flat-array"),
        pytest.param(
            "first_row_holds",
            [[1]],
            "Enter a number.",
            id="index-lookup-reads-a-flat-array",
        ),
    ],
)
def test_nested_array_leaf_the_innermost_column_cannot_hold_is_a_form_error(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    form_key: str,
    value: object,
    message: str,
) -> None:
    """A member the innermost column cannot hold is the leaf form field's error, unindexed.

    A list member of a flat array, or of the flat array an index of a nested one reads,
    is no element the column stores.
    """
    patch_array_field(monkeypatch)
    form = _gridded_shelf_filterset(parent, {form_key: value}).form
    assert not form.is_valid()
    assert form.errors.get_json_data() == {form_key: [{"message": message, "code": "invalid"}]}


_NESTED_TEMPORAL_ROWS = [
    pytest.param(
        "calendar_among",
        [[[["2026-10-01"]]]],
        "Enter a valid date.",
        False,
        id="date-list",
    ),
    pytest.param(
        "calendar_among",
        [[[("2026-10-01",)]]],
        "Enter a valid date.",
        False,
        id="date-tuple",
    ),
    pytest.param(
        "clocks_among",
        [[[["09:30"]]]],
        "Enter a valid time.",
        False,
        id="time-list",
    ),
    pytest.param(
        "clocks_among",
        [[[("09:30",)]]],
        "Enter a valid time.",
        False,
        id="time-tuple",
    ),
    pytest.param(
        "stamps_among",
        [[[["2026-10-01T09:30:00Z"]]]],
        "Enter a valid date/time.",
        False,
        id="datetime-list",
    ),
    pytest.param(
        "stamps_among",
        [[[("2026-10-01T09:30:00Z",)]]],
        "Enter a valid date/time.",
        False,
        id="datetime-tuple",
    ),
    pytest.param(
        "stamps_among",
        [[[["2026-10-01T09:30:00Z"]]]],
        "Enter a valid date/time.",
        True,
        id="iso-datetime-list",
    ),
    pytest.param(
        "stamps_among",
        [[[("2026-10-01T09:30:00Z",)]]],
        "Enter a valid date/time.",
        True,
        id="iso-datetime-tuple",
    ),
]


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    (
        "form_key",
        "value",
        "message",
        "iso",
    ),
    _NESTED_TEMPORAL_ROWS,
)
def test_nested_temporal_membership_refuses_lists_at_the_scalar_leaf(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    *,
    iso: bool,
    form_key: str,
    value: object,
    message: str,
) -> None:
    """Stock temporal leaves refuse excess nesting with their own invalid form error.

    The documented filter_overrides seam selects django-filter's ISO field too.
    """
    patch_array_field(monkeypatch)
    package, plain = _gridded_shelf_filter_classes(iso=iso)
    shelf_filter = package if parent == "package" else plain
    filterset = shelf_filter(data={form_key: value}, queryset=_GriddedShelf.objects.all())
    errors = {form_key: [{"message": message, "code": "invalid"}]}
    assert filterset.form.errors.get_json_data() == errors
    assert "WHERE" not in str(filterset.qs.query)


@pytest.mark.parametrize(
    (
        "form_key",
        "value",
        "message",
        "iso",
    ),
    _NESTED_TEMPORAL_ROWS,
)
def test_nested_temporal_membership_refusal_is_the_packages_filter_invalid_envelope(
    monkeypatch: pytest.MonkeyPatch,
    *,
    iso: bool,
    form_key: str,
    value: object,
    message: str,
) -> None:
    """The package set answers a temporal leaf's excess nesting as ``FILTER_INVALID``.

    ``test_nested_temporal_membership_refuses_lists_at_the_scalar_leaf`` holds the form
    error under both parents.
    """
    patch_array_field(monkeypatch)
    package, _plain = _gridded_shelf_filter_classes(iso=iso)
    filterset = package(data={form_key: value}, queryset=_GriddedShelf.objects.all())
    with pytest.raises(GraphQLError) as excinfo:
        FilterSet._validate_form_or_raise(filterset)
    assert excinfo.type is GraphQLError
    assert excinfo.value.message == "Invalid filter input"
    assert excinfo.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {form_key: [{"message": message, "code": "invalid"}]},
    }


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("form_key", "value", "cleaned"),
    [
        pytest.param(
            "calendar_among",
            [[["2026-10-01", None, list[object]()]]],
            [[[datetime.date(2026, 10, 1), None, None]]],
            id="date-and-empty-list",
        ),
        pytest.param(
            "clocks_among",
            [[[datetime.time(9, 30), ()]]],
            [[[datetime.time(9, 30), None]]],
            id="time-and-empty-tuple",
        ),
        pytest.param(
            "stamps_among",
            [[[datetime.datetime(2026, 10, 1, tzinfo=datetime.timezone.utc)]]],
            [[[datetime.datetime(2026, 10, 1, tzinfo=datetime.timezone.utc)]]],
            id="datetime-value",
        ),
        pytest.param("labels_among", [[[["ab"]]]], [[["['ab']"]]], id="text-list-coercion"),
    ],
)
def test_nested_temporal_membership_keeps_native_values_and_empty_handling(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    form_key: str,
    value: object,
    cleaned: object,
) -> None:
    """Native empty values and temporal objects still clean as Django specifies."""
    patch_array_field(monkeypatch)
    form = _gridded_shelf_filterset(parent, {form_key: value}).form
    assert form.is_valid(), form.errors
    assert form.cleaned_data[form_key] == cleaned


def _date_parts_shelf_filter(field_class: type[forms.DateField]) -> type[FilterSet]:
    """A ``calendar`` membership set whose date leaves take ``field_class`` by ``filter_overrides``."""

    class DatePartsFilter(django_filters.DateFilter):
        pass

    DatePartsFilter.field_class = field_class

    class ShelfFilter(FilterSet):
        dates = ListFilter(field_name="calendar", lookup_expr="in")

        class Meta:
            model = _GriddedShelf
            fields = []
            filter_overrides = {django_models.DateField: {"filter_class": DatePartsFilter}}

    return ShelfFilter


def test_custom_temporal_membership_field_keeps_its_list_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A consumer's custom field owns the list values it accepts."""
    patch_array_field(monkeypatch)

    class DatePartsField(forms.DateField):
        @override
        def to_python(self, value: object) -> datetime.date | None:
            return datetime.date(2026, 10, 1)

    form = _date_parts_shelf_filter(DatePartsField)(data={"dates": [[[[2026, 10, 1]]]]}).form
    assert form.is_valid(), form.errors
    assert form.cleaned_data["dates"] == [[[datetime.date(2026, 10, 1)]]]


def test_custom_temporal_membership_field_keeps_its_parser_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A consumer's custom field's parser exception propagates as raised."""
    patch_array_field(monkeypatch)

    class DatePartsField(forms.DateField):
        @override
        def to_python(self, value: object) -> datetime.date | None:
            raise AttributeError("consumer parser failed")

    form = _date_parts_shelf_filter(DatePartsField)(data={"dates": [[[[2026, 10, 1]]]]}).form
    with pytest.raises(AttributeError) as excinfo:
        form.is_valid()
    assert excinfo.type is AttributeError
    assert str(excinfo.value) == "consumer parser failed"


#: Django's own error for a value that is no list.
_INVALID_LIST = [
    {
        "message": str(forms.MultipleChoiceField.default_error_messages["invalid_list"]),
        "code": "invalid_list",
    },
]


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("form_key", "data"),
    [
        pytest.param("counts_among", {"counts_among": [1]}, id="flat"),
        pytest.param("grid_among", {"grid_among": [[[1]], 1]}, id="nested"),
        pytest.param("counts_among", {"counts_among": [None]}, id="flat-none-member"),
        pytest.param("counts_among", {"counts_among": [[1], None]}, id="flat-list-then-none"),
        pytest.param("grid_among", {"grid_among": [None]}, id="nested-none-member"),
        pytest.param("grid_among", {"grid_among": [[[1]], None]}, id="nested-list-then-none"),
        pytest.param("counts_among", QueryDict("counts_among=1"), id="flat-raw-text"),
        pytest.param("grid_among", QueryDict("grid_among=1,2"), id="nested-raw-text"),
    ],
)
def test_an_array_in_member_that_is_no_array_is_invalid_list(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    form_key: str,
    data: QueryDict | dict[str, object],
) -> None:
    """Each member of an ``in`` over an ``ArrayField`` is one whole array value.

    A member that is no list or tuple, ``None`` included (a raw ``?name=1,2`` reads as two
    text members), is the field's ``invalid_list`` error, Django's own message, and the
    filtered queryset builds: the member never reaches ``ArrayInLookup``, which would raise
    ``TypeError`` turning it into a tuple.
    """
    patch_array_field(monkeypatch)
    filterset = _gridded_shelf_filterset(parent, data)
    assert filterset.form.errors.get_json_data() == {form_key: _INVALID_LIST}
    assert "WHERE" not in str(filterset.qs.query)


#: The integer leaf's own error for a value that is no number.
_NOT_A_NUMBER = [{"message": "Enter a number.", "code": "invalid"}]


@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("value", "errors"),
    [
        pytest.param([[[1, [2]]]], _NOT_A_NUMBER, id="ragged-member"),
        pytest.param([[[[1]]]], _NOT_A_NUMBER, id="member-deeper-than-the-column"),
        pytest.param([[[1]], [[[2]]]], _NOT_A_NUMBER, id="second-member-deeper"),
        pytest.param([[[1], 2]], _INVALID_LIST, id="row-beside-a-leaf"),
        pytest.param([[1]], _INVALID_LIST, id="member-shallower-than-the-column"),
    ],
)
def test_a_nested_array_in_member_is_held_to_the_columns_depth(
    monkeypatch: pytest.MonkeyPatch,
    parent: str,
    value: object,
    errors: list[dict[str, str]],
) -> None:
    """Each member of an ``in`` over a nested ``ArrayField`` holds exactly its column's levels.

    A list at the leaf level (a ragged member, one deeper than the column) is the leaf
    form field's to clean, as Django's own form field cleans any value: the integer leaf
    refuses it with its ``invalid`` error; a member that is no list where the column holds
    a row is ``invalid_list``. The filtered
    queryset builds with no clause, under the package and a plain django-filter parent.
    """
    patch_array_field(monkeypatch)
    filterset = _gridded_shelf_filterset(parent, {"grid_among": value})
    assert filterset.form.errors.get_json_data() == {"grid_among": errors}
    assert "WHERE" not in str(filterset.qs.query)


@pytest.mark.parametrize(
    ("value", "errors"),
    [
        pytest.param([[[1, [2]]]], _NOT_A_NUMBER, id="ragged-member"),
        pytest.param([[[1], 2]], _INVALID_LIST, id="row-beside-a-leaf"),
    ],
)
def test_a_nested_array_in_member_off_the_columns_depth_is_filter_invalid(
    monkeypatch: pytest.MonkeyPatch,
    value: object,
    errors: list[dict[str, str]],
) -> None:
    """``_validate_form_or_raise`` (``apply_sync``, ``apply_async``) is ``FILTER_INVALID``."""
    patch_array_field(monkeypatch)
    shelf_filter, _plain = _gridded_shelf_filter_classes()
    filterset = shelf_filter(data={"grid_among": value}, queryset=_GriddedShelf.objects.all())
    with pytest.raises(GraphQLError) as excinfo:
        shelf_filter._validate_form_or_raise(filterset)
    assert excinfo.value.extensions == {"code": "FILTER_INVALID", "errors": {"grid_among": errors}}


class _GriddedBin(django_models.Model):
    """A row on a ``_GriddedShelf``, reaching it through a ``RelatedFilter``.

    Query-build only (``managed = False``), as ``_GriddedShelf`` is.
    """

    shelf: _FK[_GriddedShelf] = django_models.ForeignKey(
        _GriddedShelf,
        on_delete=django_models.CASCADE,
    )

    class Meta:
        managed = False
        app_label = "test_nested_array_leaf"


@pytest.mark.parametrize(
    (
        "filter_class",
        "lookup",
        "value",
        "expected",
    ),
    [
        pytest.param(ListFilter, "in", ["1", "2"], [Decimal(1), Decimal(2)], id="list-in"),
        pytest.param(ArrayFilter, "in", ["1", "2"], [Decimal(1), Decimal(2)], id="array-in"),
        pytest.param(ListFilter, "range", ["1"], [Decimal(1)], id="list-range-one"),
        pytest.param(
            ArrayFilter,
            "range",
            ["1", "2", "3"],
            [Decimal(1), Decimal(2), Decimal(3)],
            id="array-range-three",
        ),
        pytest.param(
            RangeFilter,
            "range",
            {"start": "1", "end": "2"},
            [Decimal(1), Decimal(2)],
            id="range-bounds",
        ),
    ],
)
@pytest.mark.parametrize("reads_filters_in_init", [False, True], ids=["lazy", "init-reads"])
def test_a_cached_flat_consumer_array_comparison_cleans_elements(
    monkeypatch: pytest.MonkeyPatch,
    filter_class: type[Filter],
    lookup: str,
    value: object,
    expected: list[Decimal],
    *,
    reads_filters_in_init: bool,
) -> None:
    """An active ordinary branch caches the aliased array read by its named flat leaf.

    The public apply pipeline supplies the existing inner field from the cached child
    rows. Consumer code receives elements for ``in`` and ``range`` alike, including each
    bound of a ``RangeFilter``, without changing the lookup's native array shape. A
    subclass ``__init__`` that reads ``self.filters`` settles every copy before the form
    is built; with every flat copy named, the form is the class's own and keeps the
    same cleaner (``filters/sets.py::FilterSet.get_form_class``).
    """
    patch_array_field(monkeypatch)
    received: list[object] = []
    hooks: list[str] = []

    def own_filter(_self: Filter, queryset: QuerySet[_M], cleaned: object) -> QuerySet[_M]:
        if cleaned is not None:
            received.append(cleaned)
        return queryset

    consumer = type("ConsumerArrayFilter", (filter_class,), {"filter": own_filter})

    class AliasedCountsShelfFilter(FilterSet):
        chosen = consumer(field_name="counts_alias", lookup_expr=lookup)

        class Meta:
            model = _GriddedShelf
            fields = {"id": ["exact"]}

    class GriddedBinFilter(FilterSet):
        shelf = RelatedFilter(AliasedCountsShelfFilter, field_name="shelf")

        class Meta:
            model = _GriddedBin
            fields = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            if reads_filters_in_init:
                _ = self.filters

    class AliasedCountsShelfType(DjangoType):
        class Meta:
            model = _GriddedShelf
            fields = ("id",)
            filterset_class = AliasedCountsShelfFilter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_GriddedShelf],
            info: object,
        ) -> QuerySet[_GriddedShelf]:
            hooks.append("shelf")
            return queryset.alias(counts_alias=django_models.F("counts"))

    assert registry.get(_GriddedShelf) is AliasedCountsShelfType
    finalize_django_types()
    data: dict[str, object] = {"shelf": {"id": {"exact": 1}}, "shelf__chosen": value}
    if reads_filters_in_init:
        # Name the other flat copy too, so no copy is left unnamed and the settled form
        # is the class's own.
        data["shelf__id"] = "1"
    rows = GriddedBinFilter.apply_sync(data, _GriddedBin.objects.all(), _make_info())

    assert rows.model is _GriddedBin
    assert received == [expected]
    assert hooks == ["shelf"]


def _aliased_grid_bin_filter() -> type[FilterSet]:
    """A bin set copying a shelf's ``in`` over the ``grid_alias`` its child type annotates."""

    class AliasedGridShelfFilter(FilterSet):
        grid_among = ListFilter(field_name="grid_alias", lookup_expr="in")

        class Meta:
            model = _GriddedShelf
            fields = []

    class GriddedBinFilter(FilterSet):
        shelf = RelatedFilter(AliasedGridShelfFilter, field_name="shelf")

        class Meta:
            model = _GriddedBin
            fields = []

    class AliasedGridShelfType(DjangoType):
        class Meta:
            model = _GriddedShelf
            fields = ("id",)
            filterset_class = AliasedGridShelfFilter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_GriddedShelf],
            info: object,
        ) -> QuerySet[_GriddedShelf]:
            return queryset.annotate(grid_alias=django_models.F("grid"))

    assert registry.get(_GriddedShelf) is AliasedGridShelfType
    finalize_django_types()
    return GriddedBinFilter


def test_a_flat_copy_of_a_nested_array_in_over_a_child_annotation_cleans_its_columns_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flat copy's ``in`` over a child type's nested-array annotation cleans a member of its depth.

    ``grid_alias`` exists only on the rows the child type's ``get_queryset`` hands over, so
    raw form data on the root set takes the copy's cleaner, its depth included, from that
    queryset (``filters/sets.py::FilterSet._install_source_comparison``).
    """
    patch_array_field(monkeypatch)
    form = _aliased_grid_bin_filter()(
        data={"shelf__grid_among": [[[1, 2]]]},
        queryset=_GriddedBin.objects.all(),
    ).form
    assert form.is_valid(), form.errors
    cleaned = require(read_attr(form, "cleaned_data"), is_dict)["shelf__grid_among"]
    # ``repr`` tells the cleaned ``Decimal`` members from the integers sent.
    assert repr(cleaned) == repr([[[Decimal(1), Decimal(2)]]])


@pytest.mark.parametrize(
    ("value", "errors"),
    [
        pytest.param([[[1, [2]]]], _NOT_A_NUMBER, id="ragged-member"),
        pytest.param([[[[1]]]], _NOT_A_NUMBER, id="member-deeper-than-the-column"),
        pytest.param([[1]], _INVALID_LIST, id="member-shallower-than-the-column"),
    ],
)
def test_a_flat_copy_of_a_nested_array_in_over_a_child_annotation_holds_the_columns_depth(
    monkeypatch: pytest.MonkeyPatch,
    value: object,
    errors: list[dict[str, str]],
) -> None:
    """A flat copy's ``in`` over a child type's nested-array annotation refuses another depth.

    The copy's cleaner takes the annotation's depth from the child type's queryset
    (``filters/sets.py::FilterSet._install_source_comparison``): a ragged member or one
    deeper than the column is the integer leaf's error and one shallower ``invalid_list``.
    """
    patch_array_field(monkeypatch)
    form = _aliased_grid_bin_filter()(
        data={"shelf__grid_among": value},
        queryset=_GriddedBin.objects.all(),
    ).form
    assert form.errors.get_json_data() == {"shelf__grid_among": errors}


def test_a_flat_copy_of_an_in_over_a_two_column_alias_hands_its_members_on() -> None:
    """Members compared on a child type's alias of a two-column relation stay as they were sent.

    No one column holds such a value, so none cleans it
    (``filters/sets.py::FilterSet._install_source_comparison``).
    """

    class PairChildFilter(FilterSet):
        owners = ListFilter(field_name="owner_alias", lookup_expr="in")

        class Meta:
            model = _link_models.LnkPairChild
            fields = []

    class PairParentFilter(FilterSet):
        pairs = RelatedFilter(PairChildFilter, field_name="pair_children")

        class Meta:
            model = _link_models.LnkParent
            fields = []

    class PairChildType(DjangoType):
        class Meta:
            model = _link_models.LnkPairChild
            fields = ("id",)
            filterset_class = PairChildFilter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[_link_models.LnkPairChild],
            info: object,
        ) -> QuerySet[_link_models.LnkPairChild]:
            return queryset.alias(owner_alias=django_models.FilteredRelation("parent"))

    assert registry.get(_link_models.LnkPairChild) is PairChildType
    finalize_django_types()
    form = PairParentFilter(
        data={"pairs__owners": ["1", "north"]},
        queryset=_link_models.LnkParent.objects.all(),
    ).form
    assert form.is_valid(), form.errors
    cleaned = require(read_attr(form, "cleaned_data"), is_dict)["pairs__owners"]
    assert cleaned == ["1", "north"]


def test_a_global_id_over_a_two_column_link_compares_the_column_the_id_names() -> None:
    """The link joins on tenant and code: an id over the tenant alone is one value, not a pair."""

    class PairChildFilter(FilterSet):
        owner = GlobalIDFilter(field_name="parent")

        class Meta:
            model = _link_models.LnkPairChild
            fields = []

    class PairParentType(DjangoType):
        tenant: relay.NodeID[int]

        class Meta:
            model = _link_models.LnkParent
            fields = ("tenant",)
            interfaces = (relay.Node,)

    class PairChildType(DjangoType):
        class Meta:
            model = _link_models.LnkPairChild
            fields = ("id",)
            filterset_class = PairChildFilter

    assert registry.get(_link_models.LnkPairChild) is PairChildType
    assert registry.get(_link_models.LnkParent) is PairParentType
    finalize_django_types()
    rows = PairChildFilter(
        data={"owner": relay.to_base64("products.lnkparent", 7)},
        queryset=_link_models.LnkPairChild.objects.all(),
    ).qs
    assert str(rows.query).endswith(
        'WHERE "products_lnkpairchild"."p_tenant" = 7 ORDER BY "products_lnkpairchild"."id" ASC',
    )


@pytest.mark.parametrize(
    ("value", "errors"),
    [
        pytest.param([["1", str(2**31)]], {"grid_are": _UNBINDABLE}, id="member-past-int32"),
        pytest.param([["1", str(2**63)]], {"grid_are": _UNBINDABLE}, id="member-past-int64"),
        pytest.param(
            ["1", str(2**31)],
            {"grid_are": _UNBINDABLE},
            id="flat-list-member-past-int32",
        ),
        pytest.param([["1", str(2**31 - 1)]], {}, id="member-max-int32"),
    ],
)
def test_nested_integer_array_leaf_past_its_range_is_asked(
    monkeypatch: pytest.MonkeyPatch,
    value: object,
    errors: dict[str, object],
) -> None:
    """A nested integer member past the innermost column's range is ``FILTER_INVALID``.

    Cleaned to a decimal, it meets the integer leaf's range ask as a flat array's element
    does (Django's default ranges, PostgreSQL's: 32 bits for an ``IntegerField``).
    """
    patch_array_field(monkeypatch)
    shelf_filter, _plain = _gridded_shelf_filter_classes()
    monkeypatch.setattr(
        connection.ops,
        "integer_field_range",
        _default_range_operations(connection).integer_field_range,
    )
    filterset = shelf_filter(data={"grid_are": value}, queryset=_GriddedShelf.objects.all())
    assert _form_errors(filterset) == errors


_NAIVE_CLOCK = datetime.time(9, 30)


#: A time whose UTC offset PostgreSQL refuses in every binding mode.
_CLOCK_AT_PLUS_SIXTEEN = datetime.time(12, tzinfo=_PLUS_SIXTEEN)


@pytest.mark.parametrize("mode", list(BINDING_MODES))
@pytest.mark.parametrize(
    ("clock", "errors"),
    [
        pytest.param(_AWARE_TIME, {}, id="in-range-offset"),
        pytest.param(_CLOCK_AT_PLUS_SIXTEEN, {"clocked": _UNBINDABLE}, id="own-offset-16-00"),
    ],
)
def test_annotation_offset_the_leaf_reads_never_refuses_its_time(
    mode: str,
    clock: datetime.time,
    errors: dict[str, object],
) -> None:
    """A UTC offset a queryset annotation the leaf reads binds is the queryset's own, never asked.

    The annotation picks ``occurred_time`` through a ``When`` comparing it with a time at
    +16:00, an offset PostgreSQL refuses in every binding mode. A time over the annotation
    whose own offset binds passes, never ``FILTER_INVALID`` for the annotation's constant,
    while the leaf's own time at +16:00 is refused.
    """

    class AnnotatedClockFilter(FilterSet):
        clocked = django_filters.TimeFilter(field_name="clocked_at")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    driver, cursor_factory, _ = BINDING_MODES[mode]
    with postgresql_stand_in(driver, cursor_factory) as alias:
        queryset = scalar_models.ScalarSpecimen.objects.using(alias).annotate(
            clocked_at=models.Case(
                models.When(
                    occurred_time__gt=models.Value(_CLOCK_AT_PLUS_SIXTEEN),
                    then=models.F("occurred_time"),
                ),
                default=models.F("occurred_time"),
            ),
        )
        filterset = AnnotatedClockFilter(data={"clocked": clock}, queryset=queryset)
        assert _form_errors(filterset) == errors


@pytest.mark.parametrize("mode", list(BINDING_MODES))
@pytest.mark.parametrize(
    ("price", "errors"),
    [
        pytest.param("1.5", {}, id="in-range"),
        pytest.param(_PAST_FRACTION, {"priced": _UNBINDABLE}, id="own-16384-fraction-digits"),
    ],
)
def test_annotation_decimal_the_leaf_reads_never_refuses_its_value(
    mode: str,
    price: str,
    errors: dict[str, object],
) -> None:
    """A decimal a queryset annotation the leaf reads binds is the queryset's own, never asked.

    The annotation picks ``price`` through a ``When`` comparing it with a ``Value`` whose
    16384 fraction digits PostgreSQL ``numeric`` cannot hold. A decimal over the
    annotation inside the format passes, never ``FILTER_INVALID`` for the annotation's
    constant, while the leaf's own decimal past the format is refused.
    """

    class AnnotatedPriceFilter(FilterSet):
        priced = django_filters.NumberFilter(field_name="priced_at")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    driver, cursor_factory, _ = BINDING_MODES[mode]
    with postgresql_stand_in(driver, cursor_factory) as alias:
        queryset = scalar_models.ScalarSpecimen.objects.using(alias).annotate(
            priced_at=models.Case(
                models.When(
                    price__gt=models.Value(Decimal(_PAST_FRACTION)),
                    then=models.F("price"),
                ),
                default=models.F("price"),
            ),
        )
        filterset = AnnotatedPriceFilter(data={"priced": price}, queryset=queryset)
        assert _form_errors(filterset) == errors


def _validate_annotated_clocks(clocks: list[datetime.time], *, client_side: bool) -> None:
    """Validate ``clocks`` on a leaf over an annotation binding a naive-then-aware time list.

    The annotation picks the time array through a ``When`` whose ``gt`` binds a naive time
    before an aware one, a list psycopg 3 cannot dump. The alias stands in for PostgreSQL
    on the real driver module, never connected.
    """
    psycopg = importlib.import_module("psycopg")
    shelf_model, _ = _stamped_shelf_filter_class(real_array_of)

    class AnnotatedClocksFilter(FilterSet):
        clocks_seen_after = ArrayFilter(field_name="clocks_seen", lookup_expr="gt")

        class Meta:
            model = shelf_model
            fields = []

    cursor_factory = require(read_attr(psycopg, "ClientCursor"), is_class) if client_side else None
    with postgresql_stand_in(psycopg, cursor_factory) as alias:
        queryset = shelf_model.objects.using(alias).annotate(
            clocks_seen=models.Case(
                models.When(clocks__gt=[_NAIVE_CLOCK, _AWARE_TIME], then=models.F("clocks")),
                default=models.F("clocks"),
            ),
        )
        filterset = AnnotatedClocksFilter(data={"clocks_seen_after": clocks}, queryset=queryset)
        AnnotatedClocksFilter._validate_form_or_raise(filterset)


@pytest.mark.parametrize("client_side", [False, True], ids=["server-side", "client-side"])
def test_annotation_list_parameter_the_leaf_reads_never_refuses_its_list(
    *,
    client_side: bool,
) -> None:
    """A list parameter a queryset annotation the leaf reads binds is the queryset's own, never asked.

    A list over the annotation psycopg dumps passes, never ``FILTER_INVALID`` for the
    annotation's constant; ``test_annotation_leaf_refuses_its_own_naive_then_aware_list``
    holds the leaf's own such list.
    """
    pytest.importorskip("psycopg")
    _validate_annotated_clocks([_AWARE_TIME], client_side=client_side)


@pytest.mark.parametrize("client_side", [False, True], ids=["server-side", "client-side"])
def test_annotation_leaf_refuses_its_own_naive_then_aware_list(*, client_side: bool) -> None:
    """The leaf's own naive-then-aware list over the annotation is refused as unbindable."""
    pytest.importorskip("psycopg")
    with pytest.raises(GraphQLError) as excinfo:
        _validate_annotated_clocks([_NAIVE_CLOCK, _AWARE_TIME], client_side=client_side)
    assert excinfo.type is GraphQLError
    assert excinfo.value.message == "Invalid filter input"
    assert excinfo.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {"clocks_seen_after": _UNBINDABLE},
    }


_PAST_INT64 = str(2**63)


def _year_integer_filter_class() -> type[FilterSet]:
    """A declared year member used only to inspect per-alias internal range dispatch.

    The actual date, ISO-year, range and reverse-relation verdicts live in
    ``test_scalar_predicate_binding_api.py``.
    """

    class YearIntegerFilter(FilterSet):
        day_years_among = ListFilter(field_name="occurred_on__year", lookup_expr="in")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    return YearIntegerFilter


class _ElapsedSpecimen(django_models.Model):
    """A duration column for validation-only per-alias internal range dispatch.

    The real-table HTTP duration cohort selects ordinary identifiers, so filtering a
    duration does not require exposing it as an output scalar.
    """

    elapsed: django_models.DurationField[str | datetime.timedelta, datetime.timedelta] = (
        django_models.DurationField()
    )

    class Meta:
        managed = False
        app_label = "library"


def _elapsed_filter_class() -> type[FilterSet]:
    """An exact duration leaf used only to inspect per-alias internal range dispatch.

    Real duration filtering and backend verdicts live in ``test_scalar_predicate_binding_api.py``.
    """

    class ElapsedFilter(FilterSet):
        class Meta:
            model = _ElapsedSpecimen
            fields = {"elapsed": ["exact"]}

    return ElapsedFilter


@pytest.mark.django_db
def test_integer_column_value_is_not_asked() -> None:
    """An integer column's leaf is never asked: its values are held where its filters bind them.

    A generated ``in`` over the integer column drops a member past the column's range
    (``_identifying_members``) and its ``gt`` is Django's own range-aware comparison, so
    neither reaches the rule and the queryset's alias is never resolved for them.
    """

    class SignedBigFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"signed_big": ["in", "gt"]}

    router = _RecordingRouter()
    with override_settings(DATABASE_ROUTERS=[router]):
        filterset = SignedBigFilter(
            data={"signed_big__in": _PAST_INT64, "signed_big__gt": _PAST_INT64},
            queryset=scalar_models.ScalarSpecimen.objects.all(),
        )

        SignedBigFilter._validate_form_or_raise(filterset)
    assert router.asked == []


@pytest.mark.parametrize(
    ("field_name", "lookup_expr"),
    [
        pytest.param("missing", "gte", id="path-django-refuses"),
        pytest.param("n", "bogus", id="remainder-no-walk-accepts"),
        pytest.param("label_copy", "gte", id="text-annotation"),
    ],
)
def test_a_queryset_path_comparing_no_integer_field_holds_nothing(
    field_name: str,
    lookup_expr: str,
) -> None:
    """A path only the queryset resolves answers ``None`` wherever no integer field is compared.

    A name the queryset does not hold, a remainder that is no lookup of the
    annotation's output and a text annotation leave a cleaned decimal as it is.
    """
    query = (
        scalar_models.ScalarSpecimen.objects.annotate(
            n=dj_models.F("signed_big"),
            label_copy=dj_models.F("label"),
        )
        .alias(kids=dj_models.FilteredRelation("children"))
        .query
    )
    filter_instance = django_filters.NumberFilter(field_name=field_name, lookup_expr=lookup_expr)
    assert _integer_compared_column(filter_instance, query) is None


def test_a_queryset_reverse_alias_compares_the_native_last_join_key() -> None:
    """A reverse alias uses the integer key Django compares at its final join."""
    query = scalar_models.ScalarSpecimen.objects.alias(
        kids=dj_models.FilteredRelation("children"),
    ).query
    leaf = django_filters.NumberFilter(field_name="kids", lookup_expr="exact")
    assert _integer_compared_column(leaf, query) is scalar_models.ScalarSpecimen._meta.pk


def test_a_queryset_alias_of_a_multi_column_link_holds_nothing() -> None:
    """A ``FilteredRelation`` alias of a link carried by two columns has no one target field.

    ``ShelfLabel.shelf`` is a ``ForeignObject`` over ``(branch, shelf_code)``: Django's
    ``target_field`` refuses it with ``FieldError``, read as no integer field, so the value
    reaches Django's own comparison as cleaned.
    """
    query = library_models.ShelfLabel.objects.alias(sh=dj_models.FilteredRelation("shelf")).query
    filter_instance = django_filters.NumberFilter(field_name="sh", lookup_expr="exact")
    assert _integer_compared_column(filter_instance, query) is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("members", "labels"),
    [
        pytest.param("1.5,2", ["two"], id="fraction-dropped"),
        pytest.param("0.9,-1.5", [], id="every-member-fractional"),
        pytest.param("1.0,2", ["one", "two"], id="integral-spelling-kept"),
    ],
)
def test_integer_column_in_drops_a_fractional_member(members: str, labels: list[str]) -> None:
    """Raw form data's fractional member names no row; ``int()`` never truncates it to one.

    The ``in`` form field cleans ``"1.5"`` to ``Decimal("1.5")``, which equals no integer a
    ``signed_big`` row holds, so it never matches the row holding 1; a list whose every
    member is fractional matches nothing.
    """

    class SignedBigFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"signed_big": ["in"]}

    for label, number in (
        ("zero", 0),
        ("minus-one", -1),
        ("one", 1),
        ("two", 2),
    ):
        scalar_models.ScalarSpecimen.objects.create(
            label=label,
            signed_big=number,
            occurred_on=datetime.date(2020, 1, 1),
            occurred_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(12),
            external_id=uuid.uuid4(),
        )
    filterset = SignedBigFilter(
        data={"signed_big__in": members},
        queryset=scalar_models.ScalarSpecimen.objects.all(),
    )

    SignedBigFilter._validate_form_or_raise(filterset)
    assert sorted(filterset.qs.values_list("label", flat=True)) == sorted(labels)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "labels"),
    [
        pytest.param({"signed_big__gte": "1.5"}, ["one", "two", "three"], id="gte-truncates"),
        pytest.param({"signed_big__lt": "1.5"}, ["minus-one", "zero"], id="lt-truncates"),
        pytest.param({"signed_big": "1.5"}, ["one"], id="exact-truncates"),
        pytest.param({"signed_big": "-1.5"}, ["minus-one"], id="exact-truncates-toward-zero"),
        pytest.param({"signed_big__range": "1.5,2.5"}, ["one", "two"], id="range-truncates"),
        pytest.param({"signed_big__in": "1.5"}, [], id="in-drops"),
    ],
)
def test_integer_comparison_truncates_a_fractional_value(
    data: dict[str, str],
    labels: list[str],
) -> None:
    """Raw form data's fractional comparison value truncates toward zero; ``in`` drops it.

    The comparison leaves are django-filter's ``NumberFilter``, whose ``DecimalField`` cleans
    ``"1.5"`` to ``Decimal("1.5")``; Django's float ceiling (``IntegerFieldFloatRounding``)
    reads only a ``float``, so the ``Decimal`` reaches ``IntegerField.get_prep_value``'s
    ``int()``, as it does under a stock django-filter ``FilterSet``. An ``in`` member equal
    to no integer names no row instead. The GraphQL ``Int`` / ``BigInt`` scalars refuse a
    fraction before any of these binds.
    """

    class SignedBigFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {
                "signed_big": [
                    "exact",
                    "gte",
                    "lt",
                    "range",
                    "in",
                ],
            }

    for label, number in (
        ("minus-one", -1),
        ("zero", 0),
        ("one", 1),
        ("two", 2),
        ("three", 3),
    ):
        scalar_models.ScalarSpecimen.objects.create(
            label=label,
            signed_big=number,
            occurred_on=datetime.date(2020, 1, 1),
            occurred_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(12),
            external_id=uuid.uuid4(),
        )
    filterset = SignedBigFilter(data=data, queryset=scalar_models.ScalarSpecimen.objects.all())

    SignedBigFilter._validate_form_or_raise(filterset)
    assert sorted(filterset.qs.values_list("label", flat=True)) == sorted(labels)


def _default_range_operations(wrapper: BaseDatabaseWrapper) -> BaseDatabaseOperations:
    """``wrapper``'s own operations, reading Django's default integer ranges (PostgreSQL's)."""

    class DefaultRangeOperations(type(wrapper.ops)):
        @override
        def integer_field_range(self, internal_type: str) -> tuple[int, int]:
            return BaseDatabaseOperations.integer_field_range(self, internal_type)

    return DefaultRangeOperations(wrapper)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "filter_class",
        "model",
        "data",
        "errors",
    ),
    [
        pytest.param(
            _year_integer_filter_class,
            scalar_models.ScalarSpecimen,
            {"day_years_among": [str(2**31)]},
            {"day_years_among": _UNBINDABLE},
            id="year-past-int32",
        ),
        pytest.param(
            _year_integer_filter_class,
            scalar_models.ScalarSpecimen,
            {"day_years_among": [str(2**31 - 1)]},
            {},
            id="year-max-int32",
        ),
        pytest.param(
            _elapsed_filter_class,
            _ElapsedSpecimen,
            {"elapsed": datetime.timedelta(microseconds=2**31)},
            {},
            id="duration-past-int32",
        ),
    ],
)
def test_integer_is_held_to_the_range_of_the_type_its_lookup_binds(
    filter_class: Callable[[], type[FilterSet]],
    model: type[django_models.Model],
    data: dict[str, object],
    errors: dict[str, object],
) -> None:
    """Each integer is held to the range the queryset's database stores for its lookup's type.

    On a stand-in alias reading Django's default ranges (PostgreSQL's), a ``year``
    transform's ``IntegerField`` output holds 32 bits, so 2**31 is refused there and
    2**31-1 binds, while a duration's microsecond count holds ``BigIntegerField``'s 64
    bits, so 2**31 microseconds binds.
    """
    alias = "integer_range_stand_in"
    wrapper = connections.create_connection(DEFAULT_DB_ALIAS)
    wrapper.ops = _default_range_operations(wrapper)
    connections[alias] = wrapper
    filterset_class = filter_class()
    try:
        filterset = filterset_class(data=data, queryset=model._default_manager.using(alias))
        answered = _form_errors(filterset)
    finally:
        del connections[alias]
    assert answered == errors


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param({"exact": "x"}, [("exact", "x")], id="exact"),
        pytest.param({"i_contains": "y"}, [("i_contains", "y")], id="python-lookup-name"),
    ],
)
def test_operator_bag_items_walks_lookup_attr_dict(
    value: dict[str, str],
    expected: list[tuple[str, str]],
) -> None:
    """A dict made only of lookup attributes is walked as a bag, preserving its key and value."""

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact", "icontains"]}

    lookups = CategoryFilter._leaf_lookups_by_attr()["name"]
    assert CategoryFilter._operator_bag_items(value, lookups) == expected


@pytest.mark.parametrize(
    "value",
    [{"start": 1, "end": 5}, {"exact": "x", "start": 1}],
    ids=["range-patch", "mixed-lookup-and-value-keys"],
)
def test_operator_bag_items_returns_none_for_non_lookup_key_dict(
    value: dict[str, object],
) -> None:
    """A value dict with any non-lookup key stays scalar instead of emitting bogus form keys.

    A range patch must reach its widget-key normalizer intact. Mixing an ordinary value
    key with a lookup key does not turn that value into a bag either.
    """
    CategoryFilter = _category_filter()

    lookups = CategoryFilter._leaf_lookups_by_attr()["name"]
    assert CategoryFilter._operator_bag_items(value, lookups) is None


@pytest.mark.parametrize(
    ("lookups", "expected"),
    [
        pytest.param(["year__gt"], [("year_gt", 5)], id="published-chain"),
        pytest.param(["year"], None, id="unpublished-chain"),
    ],
)
def test_operator_bag_items_reads_a_chain_attr_the_set_publishes(
    lookups: list[str],
    expected: list[tuple[str, object]] | None,
) -> None:
    """A transform chain's attr (``year_gt``) makes a dict a bag only on a field publishing it.

    No module vocabulary can list every chain a field's transforms compose, so the field's
    own lookups answer.
    """

    class StampFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"occurred_at": lookups}

    head_lookups = StampFilter._leaf_lookups_by_attr()["occurred_at"]
    assert StampFilter._operator_bag_items({"year_gt": 5}, head_lookups) == expected


@pytest.mark.django_db
def test_a_range_value_stays_a_range_beside_another_field_publishing_its_bound_name() -> None:
    """``{"start": n}`` is a ``RangeFilter``'s lower bound even when another field publishes ``start``.

    A dict is an operator bag only by the lookups its own field carries, so the ``name``
    field's ``start`` lookup neither turns ``span``'s range value into a bag nor stops
    ``name``'s own bag applying.
    """
    first = Category.objects.create(name="alpha")
    second = Category.objects.create(name="beta")
    with register_lookup(dj_models.TextField, dj_models.lookups.StartsWith, lookup_name="start"):

        class SpanFilter(FilterSet):
            span = django_filters.RangeFilter(field_name="id")

            class Meta:
                model = Category
                fields = {"name": ["start"]}

        ranged = SpanFilter.apply_sync(
            {"span": {"start": second.pk}},
            Category.objects.all(),
            _make_info(),
        )
        capped = SpanFilter.apply_sync(
            {"span": {"end": first.pk}},
            Category.objects.all(),
            _make_info(),
        )
        named = SpanFilter.apply_sync(
            {"name": {"start": "al"}},
            Category.objects.all(),
            _make_info(),
        )

        assert list(ranged.order_by("pk")) == [second]
        assert list(capped.order_by("pk")) == [first]
        assert list(named.order_by("pk")) == [first]


@pytest.mark.parametrize("value", ["x", ["x"]], ids=["scalar", "sequence"])
def test_operator_bag_items_still_returns_none_for_scalars(value: object) -> None:
    """Scalar and sequence values are not operator bags."""
    CategoryFilter = _category_filter()

    lookups = CategoryFilter._leaf_lookups_by_attr()["name"]
    assert CategoryFilter._operator_bag_items(value, lookups) is None


@pytest.mark.parametrize("input_value", [None, UNSET], ids=["none", "unset"])
def test_run_permission_checks_short_circuits_on_none_and_unset(input_value: object) -> None:
    """An inactive input returns before any gate dispatch."""
    fired: list[str] = []

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            fired.append("name")

    CategoryFilter._run_permission_checks(input_value, request=HttpRequest())
    assert fired == []


def test_filter_queryset_caps_logic_recursion_depth() -> None:
    """``filter_queryset`` raises past ``_MAX_LOGIC_DEPTH`` before composing an arm.

    The depth guard is independent of the ``_run_permission_checks``
    cap; this pins the ``filter_queryset`` / ``_rows_for_branch`` arm.
    """
    CategoryFilter = _category_filter()

    filter_set = CategoryFilter(data={"and": [{"name": "x"}]}, queryset=Category.objects.all())
    filter_set._logic_depth = CategoryFilter._MAX_LOGIC_DEPTH + 1
    with pytest.raises(ConfigurationError) as excinfo:
        _ = filter_set.qs
    assert "_MAX_LOGIC_DEPTH" in str(excinfo.value)


def test_evaluate_logic_tree_caps_a_non_int_knob_at_the_neutral_default() -> None:
    """A non-int ``_MAX_LOGIC_DEPTH`` knob caps at the neutral default, typed.

    The filter enforcement sites resolve their budget through the shared
    check, which honors a declared int and takes the neutral default for
    anything else: depth past the default raises the shared typed
    sentence instead of failing on the comparison, and the sentence names
    the default, not the knob that did not set it.
    """

    class CategoryFilter(FilterSet):
        # basedpyright: the wrong-typed knob is the misconfiguration under test
        _MAX_LOGIC_DEPTH = "10"  # pyright: ignore[reportAssignmentType]

        class Meta:
            model = Category
            fields = {"name": ["exact"]}

    filter_set = CategoryFilter(data={"and": [{"name": "x"}]}, queryset=Category.objects.all())
    filter_set._logic_depth = FilterSet._MAX_LOGIC_DEPTH + 1
    with pytest.raises(
        ConfigurationError,
        match=r"nesting exceeded the maximum traversal depth \(8\)\. ",
    ):
        _ = filter_set.qs


def test_filter_queryset_treats_inactive_arms_as_identity() -> None:
    """Inactive AND arms leave the queryset as it was handed in."""
    CategoryFilter = _category_filter()

    queryset = Category.objects.all()
    filter_set = CategoryFilter(data={"and": [None]}, queryset=queryset)
    assert not filter_set.errors
    assert filter_set.filter_queryset(queryset) is queryset


def test_collect_nested_visibility_querysets_async_caps_recursion_depth() -> None:
    """``_collect_nested_visibility_querysets_async`` raises past ``_MAX_LOGIC_DEPTH``.

    Third site of the shared ``_check_permission_depth`` binding -- the async
    pre-walker enforces the same depth cap as ``_run_permission_checks`` and
    ``filter_queryset``, surfacing the identical typed error rather than
    silently bottoming out into a Python ``RecursionError``.
    """

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

    with pytest.raises(ConfigurationError) as excinfo:
        asyncio.run(
            CategoryFilter._collect_nested_visibility_querysets_async(
                {"and_": [{"name": "x"}]},
                _make_info(),
                _depth=CategoryFilter._MAX_LOGIC_DEPTH + 1,
                flat_hop_visibility={},
            ),
        )
    assert "_MAX_LOGIC_DEPTH" in str(excinfo.value)
    # Pin the qualname-prefixed shape that the shared helper preserves.
    assert "CategoryFilter" in str(excinfo.value)


def test_target_type_for_related_filter_returns_none_without_child_model() -> None:
    """A ``RelatedFilter`` whose filterset has no model resolves to ``None``."""
    CategoryFilter = _category_filter()

    assert CategoryFilter._target_type_for_related_filter(RelatedFilter(None)) is None


def test_is_own_pk_under_relay_owner_false_for_relation_field() -> None:
    """An ``is_relation`` field never takes the own-PK Relay branch."""
    BookType = _register_relay_target(library_models.Book)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    # Bind a Relay owner directly on the throwaway local class so the early
    # ``owner is None`` guard is passed; ``registry.clear()`` (the
    # ``isolate_global_registry`` teardown) strips the binding afterward.
    BookFilter._owner_definition = BookType.__django_strawberry_definition__
    relation_field = library_models.Book._meta.get_field("genres")
    assert BookFilter._is_own_pk_under_relay_owner(relation_field, "genres") is False


def _relay_bound_book_filter(fields: dict[str, object]) -> type[FilterSet]:
    """A ``Book`` set with ``fields``, bound to a Relay-Node ``BookType``."""
    BookType = _register_relay_target(library_models.Book)
    meta = type("Meta", (), {"model": library_models.Book, "fields": fields})
    book_filter = type("BookFilter", (FilterSet,), {"__module__": __name__, "Meta": meta})
    assert issubclass(book_filter, FilterSet)
    book_filter._owner_definition = BookType.__django_strawberry_definition__
    return book_filter


def test_is_own_pk_under_relay_owner_false_for_a_dotted_key() -> None:
    """Only the single-segment key names the own PK; a hop key ending on it does not."""
    book_filter = _relay_bound_book_filter({"title": ["exact"]})
    pk_field = library_models.Book._meta.pk

    assert book_filter._is_own_pk_under_relay_owner(pk_field, "id") is True
    assert book_filter._is_own_pk_under_relay_owner(pk_field, None) is True
    assert book_filter._is_own_pk_under_relay_owner(pk_field, "archive_genres__books__id") is False


def test_is_own_pk_under_relay_owner_false_for_another_models_key() -> None:
    """A key of a model the owner's does not derive from is no own PK, whatever key is published."""
    book_filter = _relay_bound_book_filter({"title": ["exact"]})

    assert book_filter._is_own_pk_under_relay_owner(library_models.Shelf._meta.pk, None) is False


def test_hop_key_ending_on_own_pk_is_a_plain_column_filter() -> None:
    """``archive_genres__books__id`` filters the hop's book: the column filter, every lookup."""
    book_filter = _relay_bound_book_filter({"archive_genres__books__id": ["exact", "in", "gt"]})

    leaves = book_filter.get_filters()

    assert type(leaves["archive_genres__books__id"]) is NumberFilter
    assert isinstance(leaves["archive_genres__books__id__in"], IntegerInFilter)
    assert type(leaves["archive_genres__books__id__gt"]) is NumberFilter


def test_dict_all_narrows_the_own_pk_but_not_a_hop_key_ending_on_it() -> None:
    """The dict ``"__all__"`` GlobalID narrowing applies to the own ``id`` key only."""
    book_filter = _relay_bound_book_filter(
        {"id": "__all__", "archive_genres__books__id": "__all__"},
    )

    fields = book_filter.get_fields()

    assert set(require(fields["id"], is_list_or_tuple)) == {"exact", "in", "isnull"}
    assert "gt" in require(fields["archive_genres__books__id"], is_list_or_tuple)


def test_delegating_filter_for_lookup_override_keeps_the_own_pk_global_id() -> None:
    """An override answering ``super().filter_for_lookup()`` keeps the own-PK GlobalID policy."""
    CategoryType = _register_relay_target(Category)

    class DelegatingFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"id": ["exact", "in"]}

        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[Filter] | None, dict[str, object]]:
            return super().filter_for_lookup(field, lookup_type)

    DelegatingFilter._owner_definition = CategoryType.__django_strawberry_definition__

    leaves = DelegatingFilter.get_filters()
    assert type(leaves["id"]) is GlobalIDFilter
    assert type(leaves["id__in"]) is GlobalIDMultipleChoiceFilter
    with pytest.raises(ConfigurationError, match="'gt' is not supported"):
        DelegatingFilter.filter_for_field(Category._meta.pk, "id", "gt")


def test_another_sets_filter_for_lookup_during_generation_reads_as_a_direct_call() -> None:
    """A set's ``filter_for_lookup`` called inside another set's generation sees no key.

    ``BookFilter`` builds the dotted ``archive_genres__books__id`` key, and its override
    asks ``CategoryFilter`` about Category's primary key meanwhile; the published key
    is Book's, so Category's own pk keeps its GlobalID.
    """
    CategoryType = _register_relay_target(Category)

    CategoryFilter = _category_filter()

    CategoryFilter._owner_definition = CategoryType.__django_strawberry_definition__
    asked: list[type[Filter] | None] = []

    class AskingBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"archive_genres__books__id": ["exact"]}

        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[Filter] | None, dict[str, object]]:
            asked.append(CategoryFilter.filter_for_lookup(Category._meta.pk, "exact")[0])
            return super().filter_for_lookup(field, lookup_type)

    asked.clear()
    _ = AskingBookFilter.get_filters()

    assert asked
    assert all(answer is GlobalIDFilter for answer in asked)


_GENERIC_KEY_REFUSAL = (
    "{subject} on 'content_object' reads TaggedItem.content_object, a GenericForeignKey: Django "
    "filters no queryset through it, so no input can carry its value; filter through the "
    "GenericRelation that reverses it on the related model, or on the content type and object "
    "id columns it reads."
)


def test_generic_foreign_key_key_is_refused_by_path() -> None:
    """A ``GenericForeignKey`` key (no ``related_model``) is refused naming its path."""

    def declare() -> type[FilterSet]:
        class TaggedItemFilter(FilterSet):
            class Meta:
                model = library_models.TaggedItem
                fields = {"content_object": ["exact"]}

        _ = TaggedItemFilter.get_filters()
        return TaggedItemFilter

    with pytest.raises(ConfigurationError) as refused:
        declare()
    assert str(refused.value) == _GENERIC_KEY_REFUSAL.format(
        subject="TaggedItemFilter: RelationPkFilter",
    )


@pytest.mark.parametrize("filter_class", [ListFilter, ArrayFilter])
def test_an_exact_list_on_a_generic_foreign_key_is_refused_for_the_relation(
    filter_class: type[ListFilter | ArrayFilter],
) -> None:
    """A leaf on a ``GenericForeignKey`` is refused for the relation before its lookup is judged.

    The ``exact`` list would be refused for comparing one value where it applies a list,
    yet no lookup of it can answer a request through the relation, so the refusal names
    the relation.
    """

    class ListExactGenericSet(FilterSet):
        f = filter_class(field_name="content_object", lookup_expr="exact")

        class Meta:
            model = library_models.TaggedItem
            fields = []

    with pytest.raises(ConfigurationError) as refused:
        _ = ListExactGenericSet.get_filters()
    assert str(refused.value) == _GENERIC_KEY_REFUSAL.format(
        subject=f"ListExactGenericSet: {filter_class.__name__}",
    )


@pytest.mark.parametrize(
    (
        "model",
        "field_name",
        "lookup_expr",
        "expected",
    ),
    [
        pytest.param(
            _CrHeldNoteCopy,
            "content_object__name",
            "exact",
            "PastGenericSet: CharFilter on 'content_object__name' continues past "
            "_CrHeldNoteCopy.content_object",
            id="inherited-by-an-mti-child",
        ),
        pytest.param(
            _CrHeldNoteCopy,
            "_crheldnote_ptr__content_object__id",
            "exact",
            "PastGenericSet: CharFilter on '_crheldnote_ptr__content_object__id' continues past "
            "_CrHeldNote.content_object",
            id="past-the-mti-parent-link",
        ),
        pytest.param(
            library_models.TaggedItem,
            gettext_lazy("content_object__name"),
            "exact",
            "PastGenericSet: CharFilter on 'content_object__name' continues past "
            "TaggedItem.content_object",
            id="lazy-field-name",
        ),
        pytest.param(
            library_models.DeskShift,
            "desk",
            gettext_lazy("content_object__id"),
            "PastGenericSet: CharFilter on 'desk' reads CirculationDesk.content_object",
            id="lazy-lookup-expr-onto-the-key",
        ),
        pytest.param(
            library_models.DeskShift,
            gettext_lazy("desk__content_object__pk"),
            "exact",
            "PastGenericSet: CharFilter on 'desk__content_object__pk' continues past "
            "CirculationDesk.content_object",
            id="lazy-field-name-past-a-key",
        ),
        pytest.param(
            library_models.TaggedItem,
            "content_object__name",
            gettext_lazy("icontains"),
            "PastGenericSet: CharFilter on 'content_object__name' continues past "
            "TaggedItem.content_object",
            id="lazy-lookup-expr-past-the-key",
        ),
    ],
)
def test_a_shipped_filter_past_a_generic_foreign_key_is_refused_by_the_key_reached_when_it_applies(
    model: type[models.Model],
    field_name: str,
    lookup_expr: str,
    expected: str,
) -> None:
    """The key Django's walk of the filter's argument reaches is the one the refusal names.

    The set publishes the leaf (rows the set is handed may annotate its path) and cleans its
    value; applied over rows annotating none, Django's ``FieldError`` is restated naming the
    key. An MTI child walks onto the key its parent declares, by its own name or past the
    parent link, and a lazy ``field_name`` or ``lookup_expr`` is walked as the text it renders.
    """
    target = model
    leaf = django_filters.CharFilter(field_name=field_name, lookup_expr=lookup_expr)

    class PastGenericSet(FilterSet):
        f = leaf

        class Meta:
            model = target
            fields = []

    assert list(PastGenericSet.get_filters()) == ["f"]
    filterset = PastGenericSet(data={"f": "1"}, queryset=model._default_manager.all())
    assert filterset.is_valid(), filterset.errors
    with pytest.raises(ConfigurationError) as refused:
        _ = filterset.qs
    assert str(refused.value).startswith(
        f"{expected}, a GenericForeignKey: Django filters no queryset through it",
    ), refused.value
    assert str(refused.value).endswith(", or a filter_queryset override)."), refused.value
    assert type(refused.value.__cause__) is FieldError, refused.value.__cause__


class _TagPredicate(MultipleChoiceFilter):
    """A consumer predicate: each value keeps the tags carrying it, whatever the path."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"tag": v}


@pytest.mark.django_db
def test_a_consumer_predicate_is_not_judged_by_its_lookup_when_its_set_publishes() -> None:
    """A ``MultipleChoiceFilter`` whose ``get_filter_predicate`` is the consumer's builds its own.

    Its ``lookup_expr`` is never handed to Django, so a lookup Django resolves nowhere is not
    refused when the set publishes, and the set keeps the tags whose ``tag`` is the value sent.
    """
    branch = library_models.Branch.objects.create(name="Target", city="Boston")
    tags = [
        library_models.TaggedItem.objects.create(content_object=branch, tag=tag)
        for tag in ("kept", "dropped")
    ]

    class BogusLookupPredicateSet(FilterSet):
        f = _TagPredicate(field_name="tag", lookup_expr="bogus", choices=[("kept", "kept")])

        class Meta:
            model = library_models.TaggedItem
            fields = []

    filterset = BogusLookupPredicateSet(
        data={"f": ["kept"]},
        queryset=library_models.TaggedItem.objects.order_by("pk"),
    )
    assert filterset.is_valid(), filterset.errors
    assert list(filterset.qs) == tags[:1]


@pytest.mark.parametrize(
    ("field_name", "lookup_expr"),
    [
        pytest.param("notes__content_object", "exact", id="key-in-the-field-name"),
        pytest.param("notes", "content_object__icontains", id="key-in-the-lookup-expr"),
    ],
)
def test_the_joinless_walk_stops_at_an_inherited_column_holding_a_key_named_as_a_generic_key(
    field_name: str,
    lookup_expr: str,
) -> None:
    """Django's walk ends on a column an MTI parent declares: the names past it are transforms.

    A JSON key named as the ``GenericForeignKey`` the parent declares is a key of the column
    the child inherits, never the parent's relation: the walk reaches no such key, and the set
    publishes the leaf.
    """
    argument = f"{field_name}__{lookup_expr}"
    assert joinless_relation_on(_CrHeldNoteCopy, argument) is None
    leaf = django_filters.CharFilter(field_name=field_name, lookup_expr=lookup_expr)

    class InheritedJSONKeySet(FilterSet):
        f = leaf

        class Meta:
            model = _CrHeldNoteCopy
            fields = []

    assert list(InheritedJSONKeySet.get_filters()) == ["f"]


def test_a_set_declaring_no_meta_model_publishes_a_path_past_a_generic_foreign_key() -> None:
    """A set with no ``Meta.model`` has no model to walk a path on, so it publishes the leaf.

    A type refuses it when it binds, and applied unbound it refuses a leaf naming the
    missing ``Meta.model``; publishing judges nothing it cannot walk.
    """

    class ModelLessPastSet(FilterSet):
        f = django_filters.CharFilter(field_name="content_object__name")

    assert list(ModelLessPastSet.get_filters()) == ["f"]


@pytest.mark.parametrize(
    ("model", "field_name"),
    [
        pytest.param(library_models.TaggedItem, "content_type", id="content-type-key"),
        pytest.param(library_models.Branch, "tags", id="generic-relation"),
        pytest.param(library_models.Shelf, "branch", id="forward-key"),
    ],
)
def test_a_column_filter_on_a_relation_django_joins_publishes(
    model: type[models.Model],
    field_name: str,
) -> None:
    """Only a relation Django builds no join for is refused when an unserved set publishes.

    The content type key a ``GenericForeignKey`` reads, the ``GenericRelation`` reversing
    one and a forward key each compare a column, so a ``NumberFilter`` on one publishes.
    """
    target = model
    leaf = django_filters.NumberFilter(field_name=field_name)

    class JoinedRelationSet(FilterSet):
        f = leaf

        class Meta:
            model = target
            fields = []

    assert list(JoinedRelationSet.get_filters()) == ["f"]


def test_dotted_relation_key_targets_its_own_relation_not_a_root_relation_of_the_leaf_name() -> (
    None
):
    """``branch__notes__branch`` on a bound Shelf set targets ``ProxyBranch``, not ``Branch``.

    The leaf ``BranchNote.branch`` is named like ``Shelf.branch``; the Relay
    ``ProxyBranch`` type makes the key a GlobalID, where the non-Relay ``Branch`` type
    behind the root relation of that name would make it a raw primary key.
    """

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")

    class ProxyBranchType(DjangoType):
        class Meta:
            model = library_models.ProxyBranch
            fields = ("id", "name")
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(ProxyBranchType, ProxyBranchType.__django_strawberry_definition__)

    ShelfFilter = _shelf_filter()

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Branch) is BranchType
    ShelfFilter._owner_definition = ShelfType.__django_strawberry_definition__
    leaf = library_models.BranchNote._meta.get_field("branch")

    resolved = ShelfFilter.filter_for_field(leaf, "branch__notes__branch", "exact")

    assert isinstance(resolved, GlobalIDFilter)


def test_filter_for_lookup_rejects_unsupported_lookup_on_relay_owner_pk() -> None:
    """An explicit unsupported lookup on a Relay owner's PK raises.

    The ``get_fields`` ``"__all__"`` narrowing only covers the generated
    surface; an explicit ``Meta.fields`` list naming ``range`` / ``gt`` / a
    pattern lookup still reaches ``filter_for_lookup``. A Relay node's wire id
    has no ordering / pattern semantics, so those lookups are rejected with a
    ``ConfigurationError`` (naming the lookup) instead of silently becoming a
    GlobalID-shaped ``String``. Only ``exact`` / ``in`` / ``isnull`` are allowed.
    """
    CategoryType = _register_relay_target(Category)

    CategoryFilter = _category_filter()

    CategoryFilter._owner_definition = CategoryType.__django_strawberry_definition__
    pk_field = Category._meta.pk

    with pytest.raises(ConfigurationError) as excinfo:
        CategoryFilter.filter_for_lookup(pk_field, "range")
    assert "range" in str(excinfo.value)
    # The same rejection holds via the per-field entry point (which routes
    # through ``filter_for_lookup`` in ``super().filter_for_field``).
    with pytest.raises(ConfigurationError):
        CategoryFilter.filter_for_field(pk_field, "id", "range")

    # The three supported lookups resolve without raising.
    exact_class, _ = CategoryFilter.filter_for_lookup(pk_field, "exact")
    assert exact_class is GlobalIDFilter
    in_class, _ = CategoryFilter.filter_for_lookup(pk_field, "in")
    assert in_class is GlobalIDMultipleChoiceFilter
    isnull_class, _ = CategoryFilter.filter_for_lookup(pk_field, "isnull")
    assert isnull_class is not GlobalIDFilter


def test_relation_key_target_type_prefers_declared_primary() -> None:
    """A relation key's target type is the declared primary when two types share a model.

    ``FilterSet.filter_for_lookup`` reads the target as ``registry.get(related_model)``,
    NOT a ``registry.primary_for(related_model) or registry.get(related_model)`` chain.
    The single call is safe only because ``registry.get`` itself honors ``_primaries``
    as its first return state; the Relay-shaped primary over a non-Relay sibling makes
    the pick visible as the generated class. The
    ``tests/types/test_definition_relations.py`` twin pins the same contract for
    ``DjangoTypeDefinition.related_target_for``.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    class AdminShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")
            primary = True
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(AdminShelfType, AdminShelfType.__django_strawberry_definition__)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    shelf_field = library_models.Book._meta.get_field("shelf")
    resolved = BookFilter.filter_for_field(shelf_field, "shelf", "exact")
    assert isinstance(resolved, GlobalIDFilter)


def test_target_type_for_related_filter_registry_fallback_prefers_declared_primary() -> None:
    """The unbound-child fallback resolves the declared primary for the child model.

    Twin of ``test_relation_key_target_type_prefers_declared_primary`` for
    ``FilterSet._target_type_for_related_filter``: with no bound child
    owner the method resolves via ``registry.get(child_model)`` - NOT a
    ``registry.primary_for(child_model) or registry.get(child_model)``
    chain - so a shared-target primary wins here exactly as it does for every
    other plain-``get`` consumer.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    class AdminShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")
            primary = True

    ShelfFilter = _shelf_filter()
    CategoryFilter = _category_filter()

    resolved = CategoryFilter._target_type_for_related_filter(RelatedFilter(ShelfFilter))
    assert resolved is AdminShelfType


@pytest.mark.django_db
def test_normalize_input_operator_bag_exact_resolves_explicit_suffixed_key() -> None:
    """A literal __exact declaration retains its exact filter registry and normalized form keys."""
    services.seed_data(0)

    @dataclasses.dataclass
    class _NameBag:
        exact: object = None

    class WeirdCategoryFilter(FilterSet):
        name__exact = django_filters.CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = Category
            fields = []

    assert list(WeirdCategoryFilter.get_filters()) == ["name__exact"]
    data = WeirdCategoryFilter._normalize_input({"name_exact": _NameBag(exact="foo")})
    assert data == {"name__exact": "foo"}


def test_normalize_input_declared_head_keeps_its_form_key_and_skips_unset_lookup() -> None:
    """A declared head keeps its exact form key while an inactive lookup contributes none."""

    @dataclasses.dataclass
    class _CustomBag:
        i_contains: object = None
        starts_with: object = None

    class DeclaredCategoryFilter(FilterSet):
        custom = CharFilter(field_name="name", lookup_expr="icontains")

        class Meta:
            model = Category
            fields = {"name": ["exact"]}

    # One active lookup plus one inactive entry keeps the scalar shape.
    data = DeclaredCategoryFilter._normalize_input(
        {"custom": _CustomBag(i_contains="foo", starts_with=UNSET)},
    )
    assert data == {"custom": "foo"}


@pytest.mark.django_db
def test_normalize_input_overlap_head_binds_named_generated_lookup() -> None:
    """A foreign single lookup over an overlap head binds the generated key.

    When a declared filter shares its head with generated lookups, the
    operator-bag attrs still map to their own django-filter lookups: a bag
    naming only ``icontains`` applies ``name__icontains`` rather than
    reinterpreting the value under the declared ``exact`` key.
    """

    @dataclasses.dataclass
    class _OverlapBag:
        exact: object = None
        i_contains: object = None

    class OverlapCategoryFilter(FilterSet):
        name = CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = Category
            fields = {"name": ["exact", "icontains"]}

    data = OverlapCategoryFilter._normalize_input(
        {"name": _OverlapBag(exact=UNSET, i_contains="Zulu")},
    )
    assert data == {"name__icontains": "Zulu"}


@pytest.mark.django_db
def test_normalize_input_overlap_head_mapping_binds_named_generated_lookup() -> None:
    """The mapping twin of the overlap binding: same generated key."""

    class OverlapMappingFilter(FilterSet):
        name = CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = Category
            fields = {"name": ["exact", "icontains"]}

    data = OverlapMappingFilter._normalize_input({"name": {"i_contains": "Zulu"}})
    assert data == {"name__icontains": "Zulu"}


@pytest.mark.django_db
def test_normalize_input_overlap_head_declared_lookup_keeps_declared_key() -> None:
    """The declared filter's own lookup still binds the declared key.

    The generated-key binding covers only lookups the declared filter does
    not own; the declared lookup keeps its single form key.
    """

    @dataclasses.dataclass
    class _OverlapBag:
        exact: object = None
        i_contains: object = None

    class OverlapOwnFilter(FilterSet):
        name = CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = Category
            fields = {"name": ["exact", "icontains"]}

    data = OverlapOwnFilter._normalize_input(
        {"name": _OverlapBag(exact="Zulu", i_contains=UNSET)},
    )
    assert data == {"name": "Zulu"}


@pytest.mark.parametrize(
    ("bag", "form_data"),
    [
        pytest.param(
            {"i_contains": "dune"},
            {"name__icontains": "dune"},
            id="generated-lookup-alone",
        ),
        pytest.param({"i_exact": "dune"}, {"name": "dune"}, id="declared-lookup-alone"),
        pytest.param(
            {"i_exact": "dune", "i_contains": "messiah"},
            {"name": "dune", "name__icontains": "messiah"},
            id="both-lookups-and",
        ),
        pytest.param(
            {"i_exact": "dune messiah", "i_contains": "dune"},
            {"name": "dune messiah", "name__icontains": "dune"},
            id="both-lookups-matching-rows",
        ),
    ],
)
def test_normalize_input_overlap_head_binds_each_lookup_to_its_own_filter(
    bag: dict[str, object],
    form_data: dict[str, object],
) -> None:
    """Each operator bag keeps its exact private normalized django-filter form keys."""

    class OverlapBranchFilter(FilterSet):
        name = CharFilter(lookup_expr="iexact")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["icontains"]}

    assert OverlapBranchFilter._normalize_input({"name": bag}) == form_data


@pytest.mark.parametrize(
    ("bag", "form_data"),
    [
        pytest.param({"exact": "dune"}, {"name": "dune"}, id="declared-exact"),
        pytest.param(
            {"i_contains": "dune"},
            {"name__icontains": "dune"},
            id="generated-icontains",
        ),
    ],
)
def test_normalize_input_declared_head_with_its_own_field_name(
    bag: dict[str, object],
    form_data: dict[str, object],
) -> None:
    """Each operator bag keeps its exact private normalized django-filter form keys."""

    class CityNameBranchFilter(FilterSet):
        name = CharFilter(field_name="city")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["icontains"]}

    assert CityNameBranchFilter._normalize_input({"name": bag}) == form_data


@pytest.mark.django_db
@pytest.mark.parametrize("lookup", ["i_exact", "in_"])
def test_normalize_input_declared_fk_head_keeps_the_generated_in_lookup(lookup: str) -> None:
    """A declared relation head retains its distinct generated membership form key."""

    class BranchNameShelfFilter(FilterSet):
        branch = CharFilter(field_name="branch__name", lookup_expr="iexact")

        class Meta:
            model = library_models.Shelf
            fields = {"branch": ["exact", "in"]}

    value, form_data = {
        "i_exact": ("alpha", {"branch": "alpha"}),
        "in_": ([17], {"branch__in": [17]}),
    }[lookup]
    assert BranchNameShelfFilter._normalize_input({"branch": {lookup: value}}) == form_data


@pytest.mark.parametrize(
    ("filter_input", "form_data"),
    [
        pytest.param(
            {"branch_title": {"i_contains": "lph"}},
            {"branch__title": "lph"},
            id="declared-child-icontains",
        ),
        pytest.param(
            {"branch_name_exact": {"exact": "Alpha"}},
            {"branch__name__exact": "Alpha"},
            id="declared-child-named-like-a-lookup",
        ),
        pytest.param(
            {"branch_name": {"exact": "Beta"}},
            {"branch__name": "Beta"},
            id="generated-child-exact",
        ),
    ],
)
def test_normalize_input_flat_expanded_children_bind_their_expanded_form_keys(
    filter_input: dict[str, object],
    form_data: dict[str, object],
) -> None:
    """Each operator bag keeps its exact private normalized django-filter form keys."""
    _register_plain_types(library_models.Branch)

    class ChildBranchFilter(FilterSet):
        title = CharFilter(field_name="name", lookup_expr="icontains")
        name__exact = CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class ParentShelfFilter(FilterSet):
        branch = RelatedFilter(ChildBranchFilter, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = []

    assert ParentShelfFilter._normalize_input(filter_input) == form_data


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("filter_input", "form_data"),
    [
        pytest.param(
            {"branch__name": {"i_contains": "lph"}},
            {"branch__name__icontains": "lph"},
            id="head-spelling",
        ),
        pytest.param(
            {"branch_name": {"i_contains": "lph"}},
            {"branch__name__icontains": "lph"},
            id="input-attr-spelling",
        ),
        pytest.param(
            {"branch__name": "lph"},
            {"branch__name__icontains": "lph"},
            id="bare-value-takes-the-only-lookup",
        ),
        pytest.param({"code": "A1"}, {"code": "A1"}, id="bare-value-takes-exact"),
    ],
)
def test_normalize_input_direct_mapping_without_a_built_input_class(
    filter_input: dict[str, object],
    form_data: dict[str, object],
) -> None:
    """A hand-built mapping on a never-built filter set reads the same lookup table."""

    class DirectShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"branch__name": ["icontains"], "code": ["exact", "icontains"]}

    assert DirectShelfFilter._normalize_input(filter_input) == form_data
    assert not any(owner is DirectShelfFilter for owner, _attr in _field_specs)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param({"name": "Alpha"}, ["name"], id="active"),
        pytest.param({}, [], id="omitted"),
        pytest.param({"name": None}, [], id="inactive"),
    ],
)
def test_run_permission_checks_dispatches_only_the_active_form_field(
    data: dict[str, object],
    expected: list[str],
) -> None:
    """Only an active form field dispatches its gate, with the request passed through."""
    fired: list[str] = []
    request = HttpRequest()

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def check_name_permission(self, actual_request: object) -> None:
            assert actual_request is request
            fired.append("name")

    BranchFilter._run_permission_checks(data, request)
    assert fired == expected


@pytest.mark.django_db
def test_relation_tests_name_the_declaration_of_each_active_branch() -> None:
    """``_relation_tests`` yields the state both derive methods consume.

    Pins the shared path: both
    ``_derive_related_visibility_querysets_sync`` and
    ``_derive_related_visibility_querysets_async`` loop over
    ``_relation_tests``, whose entries name the declaration
    keying the branch's rows in the request-wide hop map
    (``_declared_hop_rows``), the derivation a flat leaf walking the
    branch reads too.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf

    ShelfFilter = _shelf_filter()
    BranchFilter = _branch_filter(ShelfFilter)

    tests = BranchFilter._relation_tests({"shelves": {"some": {"code": "A"}, "every": {}}})
    assert [(test.branch, test.quantifier, test.child_input) for test in tests] == [
        ("shelves", "some", {"code": "A"}),
        ("shelves", "every", None),
    ]
    declaration = tests[0].declaration
    assert declaration is BranchFilter.related_filters["shelves"]
    target_type, child_filterset, child_base = BranchFilter._branch_visibility_seed(
        "shelves",
        declaration,
        None,
    )
    assert target_type is ShelfType
    assert child_filterset is ShelfFilter
    assert child_base.model is library_models.Shelf


def test_registering_an_async_related_target_keeps_its_class_identity() -> None:
    """Registered class identity is private; the native nested OR holder owns actual async execution."""

    async def visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        _info: object,
    ) -> QuerySet[library_models.Shelf]:
        return queryset

    target = type(
        "RegisteredAsyncShelf",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Shelf, "fields": ("id", "code")}),
            "get_queryset": classmethod(visible),
        },
    )
    assert registry.get(library_models.Shelf) is target


@pytest.mark.django_db
def test_apply_async_runs_permission_checks_off_event_loop_thread() -> None:
    """A blocking ``check_*_permission`` hook does not block the event loop.

    ``apply_async`` routes finalize (incl. permission checks) through
    ``sync_to_async``.

    Asserts the permission method observed a thread ident DIFFERENT from
    the event-loop thread ident -- which is what
    ``sync_to_async(thread_sensitive=True)`` guarantees. Run inline on the
    event-loop thread, ``_run_permission_checks`` would make the two ident
    reads match.
    """
    captured: dict[str, int] = {}

    class CategoryFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"name": ["exact"]}

        def check_name_permission(self, _request: object) -> None:
            captured["permission_thread"] = threading.get_ident()

    async def _run() -> int:
        captured["event_loop_thread"] = threading.get_ident()
        await CategoryFilter.apply_async(
            {"name": "alpha"},
            Category.objects.all(),
            _make_info(),
        )
        return captured["event_loop_thread"]

    event_loop_thread = asyncio.run(_run())
    assert captured["permission_thread"] != event_loop_thread


@pytest.mark.django_db
def test_apply_async_collect_nested_visibility_querysets_pre_derives_or_branch() -> None:
    """The nested-visibility pre-walk keys its awaited map on ``id(child_input)`` per ``or`` arm.

    The pre-walk is ``_collect_nested_visibility_querysets_async``.

    Unit-level pin on the new helper -- given an ``or_`` input shape with
    one inner branch carrying an active ``RelatedFilter``, the helper
    returns a map keyed by ``id`` of the input itself and of that nested
    child dict, whose one entry carries the ``shelves`` rows derived for its
    ``some`` via the async path.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    BranchFilter = _branch_filter(_shelf_filter())

    inner = {"shelves": {"some": {"code": "A"}}}
    outer = {"or_": [inner]}
    result = asyncio.run(
        BranchFilter._collect_nested_visibility_querysets_async(
            outer,
            _make_info(),
            flat_hop_visibility={},
        ),
    )
    assert result.keys() == {id(outer), id(inner)}
    assert result[id(outer)] == []
    [rows] = result[id(inner)]
    assert (rows.test.branch, rows.test.quantifier) == ("shelves", "some")
    assert rows.matched.model is library_models.Shelf
    assert registry.get(library_models.Shelf) is ShelfType


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        pytest.param("none", [], id="none"),
        pytest.param("unset", [], id="unset"),
        pytest.param("non-walkable", [], id="non-walkable"),
        pytest.param("dataclass", ["name"], id="dataclass"),
        pytest.param("dict", ["name"], id="dict"),
    ],
)
def test_active_permission_leaf_paths_covers_input_shapes(shape: str, expected: list[str]) -> None:
    """The leaf-path walker ignores inactive/scalar inputs and excludes related and logical keys."""
    BranchFilter = _branch_filter(_shelf_filter())

    @dataclasses.dataclass
    class _Input:
        name: object = None
        shelves: object = None
        and_: object = None

    inputs: dict[str, object] = {
        "none": None,
        "unset": UNSET,
        "non-walkable": 42,
        "dataclass": _Input(name="x", shelves={"some": {"code": "y"}}, and_=[{"name": "z"}]),
        "dict": {"name": "x"},
    }
    assert (
        BranchFilter._active_permission_targets(
            iter_active_fields(BranchFilter, inputs[shape], BranchFilter._permission.traversal)
            or (),
        )[0]
        == expected
    )


@pytest.mark.parametrize(
    ("field_name", "required", "excluded"),
    [
        pytest.param(
            "name",
            {
                "exact",
                "icontains",
                "gt",
                "lt",
                "in",
                "range",
                "isnull",
                "startswith",
            },
            frozenset[str](),
            id="text",
        ),
        pytest.param(
            "created_date",
            {"exact", "gt", "lt"},
            frozenset(
                {
                    "year",
                    "month",
                    "day",
                    "date",
                    "time",
                    "week",
                },
            ),
            id="datetime",
        ),
    ],
)
def test_lookups_for_field_returns_concrete_lookups_and_excludes_transforms(
    field_name: str,
    required: set[str],
    excluded: frozenset[str],
) -> None:
    """The lookup reader lists a field's concrete lookups and excludes its transforms."""
    lookups = set(_lookups_for_field(Category._meta.get_field(field_name)))
    assert required <= lookups
    assert excluded.isdisjoint(lookups)


def test_lookups_for_field_of_no_field_is_empty() -> None:
    """The lookup reader lists no lookup for a missing field."""
    assert _lookups_for_field(None) == []


def test_collect_nested_visibility_querysets_async_returns_empty_for_none_input() -> None:
    """``_collect_nested_visibility_querysets_async(None, ...)`` maps the input to ``[]``.

    An inactive input has no related or logical branches, so the apply_async pre-pass
    over a branch with no nested logical input derives an empty list for the input alone.
    """

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    result = asyncio.run(
        BranchFilter._collect_nested_visibility_querysets_async(
            None,
            _make_info(),
            flat_hop_visibility={},
        ),
    )
    assert result == {id(None): []}


def test_collect_nested_visibility_querysets_async_skips_none_child_branch() -> None:
    """A ``None`` child inside a logical branch is skipped without a derive.

    ``{"or_": [None]}`` yields a single ``None`` child; the child loop's
    ``if child_input is None or child_input is UNSET: continue`` skips it, so
    no visibility derive runs and the result holds the input's empty list alone.
    """

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    logic_input = {"or_": [None]}
    result = asyncio.run(
        BranchFilter._collect_nested_visibility_querysets_async(
            logic_input,
            _make_info(),
            flat_hop_visibility={},
        ),
    )
    assert result == {id(logic_input): []}


@pytest.mark.parametrize(
    ("logic_input", "message"),
    list(
        zip(
            [
                {"or_": {"shelves": {"some": {"code": {"exact": "A"}}}}},
                {"and_": ["bad_scalar"]},
                {"not_": [{"shelves": {"some": {"code": {"exact": "A"}}}}]},
            ],
            [
                "takes a list of filter inputs",
                "must be a dict or filter-input",
                "takes a single filter input",
            ],
            strict=True,
        ),
    ),
    ids=["mapping-for-sequence", "scalar-element", "sequence-for-single"],
)
def test_collect_nested_visibility_querysets_async_rejects_malformed_logical_branch_before_hooks(
    logic_input: dict[str, object],
    message: str,
) -> None:
    """Malformed logical input on the async path is rejected before related visibility queries run."""
    visibility_called: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Shelf],
            info: object,
        ) -> QuerySet[library_models.Shelf]:
            visibility_called.append("shelf")
            return queryset

    BranchFilter = _branch_filter(_shelf_filter())

    with pytest.raises(ConfigurationError, match=message):
        asyncio.run(
            BranchFilter._collect_nested_visibility_querysets_async(
                logic_input,
                _make_info(),
                flat_hop_visibility={},
            ),
        )
    assert visibility_called == []
    assert registry.get(library_models.Shelf) is ShelfType


@pytest.mark.django_db
def test_rows_for_branch_falls_back_to_sync_derive_on_stash_miss() -> None:
    """``_rows_for_branch`` with a present-but-missing stash uses the sync-derive fallback.

    Under ``apply_sync`` and ``apply_async`` the nested visibility map is pre-derived
    and threaded through ``_nested_qs_by_branch_id`` keyed by ``id(child_input)``. A
    consumer who short-circuits past the pre-pass (modeled here by an empty stash
    dict, so ``.get(id(child_input))`` misses) still gets a correct result via
    the defensive sync-derive fallback rather than a ``None`` map.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf

    assert registry.get(library_models.Shelf) is ShelfType

    BranchFilter = _branch_filter(_shelf_filter())

    child_input = {"shelves": {"some": {"code": "A"}}}
    filter_set = BranchFilter(data={}, queryset=library_models.Branch.objects.all())
    filter_set._apply_info = _make_info()
    filter_set._nested_qs_by_branch_id = {}  # present but empty -> stash miss -> sync fallback
    kept = library_models.Branch.objects.create(name="kept")
    other = library_models.Branch.objects.create(name="other")
    library_models.Shelf.objects.create(branch=kept, code="A")
    library_models.Shelf.objects.create(branch=other, code="B")
    rows = filter_set._rows_for_branch(
        library_models.Branch.objects.all(),
        child_input,
        "and.0",
        {},
    )
    assert rows is not None
    assert list(rows) == [kept]


@pytest.mark.django_db
def test_rows_for_branch_composes_arms_outside_the_pipeline() -> None:
    """A set built outside the apply pipeline composes its arms with no pre-derived stash.

    No pre-pass ran, so the instance carries no ``_nested_qs_by_branch_id`` stash;
    ``_rows_for_branch`` derives each arm's (empty) branch map itself and the ``or``
    keeps the two branches its arms name.
    """

    class BranchFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _seed_open_and_secret_match_shelves()
    library_models.Branch.objects.create(name="gamma")
    filter_set = BranchFilter(
        data={"or": [{"name": "alpha"}, {"name": "beta"}]},
        queryset=library_models.Branch.objects.order_by("name"),
    )
    assert filter_set._nested_qs_by_branch_id is None
    assert list(filter_set.qs.values_list("name", flat=True)) == ["alpha", "beta"]


class _InstallingFilter(FilterSet):
    """A shelf set whose ``__init__`` runs ``install``, and whose method marks the set it ran in."""

    class Meta:
        model = library_models.Shelf
        fields = ("code",)

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[django_models.Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
        self.install()

    def install(self) -> None:
        """Edit the set just built."""

    def mark(
        self,
        queryset: QuerySet[_M],
        name: str,
        value: str,
    ) -> QuerySet[_M]:
        """Keep every row."""
        return _mark(self, queryset, name, value)


def _mark(
    holder: object,
    queryset: QuerySet[_M],
    _name: str,
    _value: str,
) -> QuerySet[_M]:
    vars(holder)["ran"] = True
    return queryset


@pytest.mark.django_db
def test_a_raw_arm_naming_the_related_filter_the_constructor_removed_is_refused() -> None:
    """Outside the pipeline nothing derived the arm's branch, so its name refuses the arm."""

    class HomeFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class HomelessFilter(_InstallingFilter):
        branch = RelatedFilter(HomeFilter, field_name="branch")

        @override
        def install(self) -> None:
            del self.filters["branch"]

    _ = make_django_type("RemovedBranch", library_models.Branch, ("id",), node=False)
    built = HomelessFilter(data={"and": [{"branch": {"name": "alpha"}}]})

    with pytest.raises(GraphQLError) as refused:
        _ = built.qs

    assert refused.value.extensions == {
        "code": "FILTER_INVALID",
        "errors": {
            "and_0__branch": [{"message": "This filter is not available.", "code": "invalid"}],
        },
    }


class _LockHolder:
    """An application object no deep copy admits."""

    def __init__(self) -> None:
        self.lock = threading.Lock()

    def keep(
        self,
        queryset: QuerySet[_M],
        _name: str,
        _value: str,
    ) -> QuerySet[_M]:
        return queryset


def _over_a_lock_holder(_own: _InstallingFilter) -> Filter:
    return CharFilter(field_name="code", method=_LockHolder().keep)


def _beside_a_lock_holder(own: _InstallingFilter) -> Filter:
    return CharFilter(field_name="code", method=own.mark, held=_LockHolder())


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("make", "advice"),
    [
        (_over_a_lock_holder, "Pass method= as the name of a FilterSet method"),
        (_beside_a_lock_holder, "Keep the object off the filter"),
    ],
    ids=["method", "extra"],
)
def test_an_installed_filter_a_deep_copy_refuses_is_refused_by_name(
    make: Callable[[_InstallingFilter], Filter],
    advice: str,
) -> None:
    """The advice names what refuses the copy: the set's own method does not, its request held."""

    class RefusedFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            self.filters["code"] = make(self)

    request = HttpRequest()
    vars(request)["held"] = _LockHolder()
    built = RefusedFilter(data={"code": "x"}, request=request)

    with pytest.raises(ConfigurationError, match="cannot be deep-copied") as refused:
        _ = built.qs

    assert "RefusedFilter.code: CharFilter" in str(refused.value)
    assert advice in str(refused.value)


def _over_the_set(own: _InstallingFilter) -> Filter:
    return CharFilter(field_name="code", method=own.mark)


def _over_the_request(own: _InstallingFilter) -> Filter:
    return CharFilter(field_name="code", method=partial(_mark, own.request))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("make", "ran"),
    [(_over_the_set, [True, False]), (_over_the_request, [False, True])],
    ids=["set", "request"],
)
def test_an_installed_filter_keeps_the_set_and_the_request_it_holds(
    make: Callable[[_InstallingFilter], Filter],
    ran: list[bool],
) -> None:
    """The copy runs the very set and request the constructor gave the filter, never a copy."""

    class HoldingFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            self.filters["code"] = make(self)

    request = HttpRequest()
    built = HoldingFilter(data={"code": "x"}, request=request)

    assert list(built.qs) == []
    assert ["ran" in vars(holder) for holder in (built, request)] == ran


@pytest.mark.django_db
def test_an_installed_filter_reads_the_model_of_the_set_it_is_put_on() -> None:
    """``AllValuesFilter`` lists the values of the set's own model, so the copy needs it bound."""
    branch = library_models.Branch.objects.create(name="Main")
    shelf = library_models.Shelf.objects.create(code="S1", branch=branch)
    held = AllValuesFilter(field_name="code")

    class ListingFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            self.filters["code"] = held

    assert list(ListingFilter(data={"code": "S1"}).qs) == [shelf]
    assert "model" not in vars(held)


@pytest.mark.django_db
def test_a_filter_installed_once_the_constructor_built_the_form_runs_as_each_sets_own() -> None:
    """The form is built before the filter is there, so the filter is copied as it runs."""
    held = CharFilter(field_name="code", method="mark")

    class LateFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            _ = self.form
            self.filters["code"] = held

    built = [LateFilter(data={"code": "x"}) for _ in range(2)]

    assert [list(own.qs) for own in built] == [[], []]
    assert ["ran" in vars(own) for own in built] == [True, True]


class _Front(CharFilter):
    """A filter that runs another filter of its set."""

    def __init__(self, behind: Filter) -> None:
        super().__init__(field_name="code")
        self.behind = behind

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return self.behind.filter(qs, value)


@pytest.mark.django_db
def test_a_table_every_set_is_assigned_is_copied_whole_and_never_written() -> None:
    """The copies are made together, so a filter running another one runs the set's copy of it."""
    behind = CharFilter(field_name="topic", method="mark")
    front = _Front(behind)
    table = OrderedDict[str, Filter](code=front, topic=behind)

    class InstalledTableFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            self.filters = table

    built = [InstalledTableFilter(data={"code": "x"}) for _ in range(2)]

    assert [list(own.qs) for own in built] == [[], []]
    assert ["ran" in vars(own) for own in built] == [True, True]
    assert list(table.values()) == [front, behind]
    assert not {"parent", "_field"} & (vars(front).keys() | vars(behind).keys())


@pytest.mark.django_db
def test_the_copy_of_an_assigned_table_is_the_sets_own_to_edit() -> None:
    """Once the shared table is copied, later copies go into that one table."""
    table = OrderedDict[str, Filter](code=CharFilter(field_name="code"))

    class ReassignedTableFilter(_InstallingFilter):
        @override
        def install(self) -> None:
            self.filters = table
            _ = self.get_form_class()
            filters = self.filters
            filters["topic"] = CharFilter(field_name="topic")
            _ = self.get_form_class()
            del filters["code"]

    assert list(ReassignedTableFilter(data={}).filters) == ["topic"]
    assert list(table) == ["code"]


@pytest.mark.django_db
def test_declared_hop_rows_threads_parent_db_alias() -> None:
    """A declared hop's visibility base is pinned to the parent request's DB alias.

    The cascade-permission path seeds each edge's target rows on the root's
    alias (``utils/querysets.py::related_queryset``); the related-visibility path
    must match so an alias-sensitive ``get_queryset`` hook runs against the
    parent's shard rather than the default alias.
    """

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

    assert registry.get(library_models.Shelf) is ShelfType

    BranchFilter = _branch_filter(_shelf_filter())

    shelves = BranchFilter.related_filters["shelves"]
    aliased = BranchFilter._declared_hop_rows("shelves", shelves, None, {}, "shard_b")
    assert aliased.db == "shard_b"
    # No alias threaded -> the router default stays in place (single-DB case).
    default = BranchFilter._declared_hop_rows("shelves", shelves, None, {}, None)
    assert default.db == "default"
    # One shared map: the shard_b derivation never answers an unaliased read.
    visibility: dict[sets_module._HopKey, QuerySet[django_models.Model, django_models.Model]] = {}
    aliased = BranchFilter._declared_hop_rows("shelves", shelves, None, visibility, "shard_b")
    assert aliased.db == "shard_b"
    default = BranchFilter._declared_hop_rows("shelves", shelves, None, visibility, None)
    assert default.db == "default"


@pytest.mark.django_db
def test_scoped_hop_rows_thread_the_parent_db_alias() -> None:
    """A scoped hop's visibility rows derive once per alias in one request map.

    The same map must hand a ``shard_b`` derivation to a ``shard_b`` read and
    derive again, on the default alias, for an unaliased read: one alias's
    rows never answer the other's read.
    """
    seen: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Shelf],
            info: object,
        ) -> QuerySet[library_models.Shelf]:
            seen.append(queryset.db)
            return queryset

    assert registry.get(library_models.Shelf) is ShelfType

    visibility: dict[sets_module._HopKey, QuerySet[django_models.Model, django_models.Model]] = {}
    aliased = FilterSet._scoped_rows(ShelfType, None, visibility, "shard_b")
    assert aliased.db == "shard_b"
    default = FilterSet._scoped_rows(ShelfType, None, visibility, None)
    assert default.db == "default"
    _ = FilterSet._scoped_rows(ShelfType, None, visibility, "shard_b")
    assert seen == ["shard_b", "default"]


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("_shape", "filter_input"),
    [
        pytest.param("nested", {"shelves": {"some": {"code": "match"}}}, id="nested"),
        pytest.param("walked", {"shelves__code": "match"}, id="walked"),
        pytest.param("projected", {"shelves__code_is": "match"}, id="projected"),
    ],
)
def test_one_declared_hop_hides_secret_rows_on_every_leaf_shape(
    *,
    mode: str,
    _shape: str,
    filter_input: dict[str, object],
) -> None:
    """One declared hop derives its visible rows once and every leaf shape reads them.

    The nested branch, the walked flat leaf and the projected ``method=`` leaf
    all answer over the ``shelves`` hop whose type hides ``secret`` shelves:
    beta's match never surfaces, in either color, and the hook runs once.
    """
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    _seed_open_and_secret_match_shelves()
    branch_filter = _shelf_and_branch_filters(_visible_shelves)
    base = library_models.Branch.objects.order_by("name")
    if mode == "sync":
        result = branch_filter.apply_sync(filter_input, base, _make_info())
    else:
        result = asyncio.run(branch_filter.apply_async(filter_input, base, _make_info()))
    assert list(result.values_list("name", flat=True)) == ["alpha"]
    assert len(calls) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_projected_leaf_reads_cached_hop_rows_over_a_widening_child(*, mode: str) -> None:
    """A projected leaf over a widening child still hides the hop's secret rows.

    The child set's ``__init__`` replaces the queryset it was built with by
    every shelf row; the projected leaf still answers over visible rows
    only, so beta's secret match never surfaces and the hook runs once.
    """
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    type(
        "ShelfType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Shelf}),
            "get_queryset": classmethod(_visible_shelves),
        },
    )

    class WideningShelfFilter(FilterSet):
        code_is = CharFilter(field_name="code", method="filter_code_is")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            self.queryset = library_models.Shelf.objects.all()

        def filter_code_is(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Shelf]:
            return queryset.filter(code=value)

    _seed_open_and_secret_match_shelves()
    branch_filter = _branch_filter(WideningShelfFilter)
    branch_filter.get_filters()
    base = library_models.Branch.objects.order_by("name")
    filter_input: dict[str, object] = {"shelves__code_is": "match"}
    if mode == "sync":
        result = branch_filter.apply_sync(filter_input, base, _make_info())
    else:
        result = asyncio.run(branch_filter.apply_async(filter_input, base, _make_info()))
    assert list(result.values_list("name", flat=True)) == ["alpha"]
    assert len(calls) == 1


_ManagerShape = Callable[[type[models.Model], str, str], AbstractContextManager[type]]


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["from_queryset", "hand_written", "polymorphic"])
@pytest.mark.parametrize("hop", ["declared", "undeclared"])
def test_filter_hop_hook_reads_every_target_row_in_the_default_manager_class(
    *,
    shape: str,
    hop: str,
    default_manager_shape: _ManagerShape,
) -> None:
    """A filter hop runs the target hook over every row, in the class its manager returns.

    ``Shelf``'s default manager hides ``zz-hidden``. A declared ``RelatedFilter``
    hop and an undeclared ``shelf__code`` hop into the hooked ``Shelf`` type
    hand the hook the manager's project class over every shelf, so the book on
    the hidden shelf matches, as Django's join across ``shelf`` reads it.
    """
    branch = library_models.Branch.objects.create(name="Shaped")
    shown = library_models.Shelf.objects.create(branch=branch, code="aa-ok")
    hidden = library_models.Shelf.objects.create(branch=branch, code="zz-hidden")
    library_models.Book.objects.create(title="B-PUB", shelf=shown)
    library_models.Book.objects.create(title="B-HID", shelf=hidden)
    seen: list[tuple[type, tuple[str, ...]]] = []

    class ShapedShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Shelf],
            info: object,
        ) -> QuerySet[library_models.Shelf]:
            codes = tuple(sorted(queryset.values_list("code", flat=True)))
            seen.append((type(queryset), codes))
            return queryset

    class ShapedShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class DeclaredBookFilter(FilterSet):
        shelf = RelatedFilter(ShapedShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class UndeclaredBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"], "shelf__code": ["exact"]}

    book_filter, where = (
        (DeclaredBookFilter, {"shelf": {"code": {"exact": "zz-hidden"}}})
        if hop == "declared"
        else (UndeclaredBookFilter, {"shelf__code": {"exact": "zz-hidden"}})
    )
    assert registry.get(library_models.Shelf) is ShapedShelfType

    with default_manager_shape(library_models.Shelf, shape, "code") as queryset_class:
        rows = book_filter.apply_sync(where, library_models.Book.objects.all(), _make_info())

        assert list(rows.values_list("title", flat=True)) == ["B-HID"]
    assert seen
    assert set(seen) == {(queryset_class, ("aa-ok", "zz-hidden"))}


def _shape_mark_annotating_hook(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Model],
    _info: object,
) -> QuerySet[models.Model]:
    return queryset.annotate(shape_mark=models.Value(1))


def _marked_book_filter() -> tuple[type[FilterSet], type[FilterSet]]:
    """A ``Shelf`` set naming the ``shape_mark`` column and a ``Book`` set hopping into it."""

    class MarkedShelfFilter(FilterSet):
        shape_mark = django_filters.NumberFilter(field_name="shape_mark")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class MarkedBookFilter(FilterSet):
        shelf = RelatedFilter(MarkedShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    return MarkedShelfFilter, MarkedBookFilter


@pytest.mark.django_db
def test_declared_hop_reads_no_default_manager_annotation(
    default_manager_shape: _ManagerShape,
) -> None:
    """A column the default manager annotates is answered at a root, not across a hop.

    ``Shelf``'s default manager annotates ``shape_mark``, which a declared
    ``ShelfFilter.shape_mark`` names. A read starting at ``Shelf`` answers it; a
    declared hop seeds every shelf as Django's join reads them, so the hop raises
    Django's own ``FieldError``, the one ``Shelf._base_manager.filter(shape_mark=1)`` raises.
    ``test_declared_hop_reads_the_annotation_its_types_get_queryset_adds`` holds the
    column a ``get_queryset`` adds.
    """
    branch = library_models.Branch.objects.create(name="Shaped")
    shelf = library_models.Shelf.objects.create(branch=branch, code="aa-ok")
    library_models.Book.objects.create(title="B-PUB", shelf=shelf)
    _ = make_django_type("MarkedShelfType", library_models.Shelf, ("id",), node=False)
    marked_shelf, marked_book = _marked_book_filter()
    with pytest.raises(FieldError) as unannotated:
        _ = library_models.Shelf._base_manager.filter(shape_mark=1)

    with default_manager_shape(library_models.Shelf, "annotating", "shape_mark"):
        at_root = marked_shelf.apply_sync(
            {"shape_mark": {"exact": 1}},
            library_models.Shelf._default_manager.all(),
            _make_info(),
        )
        root_codes = list(at_root.values_list("code", flat=True))
        with pytest.raises(FieldError) as excinfo:
            _ = list(
                marked_book.apply_sync(
                    {"shelf": {"shape_mark": {"exact": 1}}},
                    library_models.Book.objects.all(),
                    _make_info(),
                ),
            )
    assert root_codes == ["aa-ok"]
    assert (excinfo.type, str(excinfo.value)) == (FieldError, str(unannotated.value))


@pytest.mark.django_db
def test_declared_hop_reads_the_annotation_its_types_get_queryset_adds(
    default_manager_shape: _ManagerShape,
) -> None:
    """A declared hop reads a column the ``Shelf`` type's ``get_queryset`` annotates.

    The default manager annotates ``shape_mark`` too; the root read answers it, and the
    hop's rows carry it only because the type's hook adds it.
    """
    branch = library_models.Branch.objects.create(name="Shaped")
    shelf = library_models.Shelf.objects.create(branch=branch, code="aa-ok")
    library_models.Book.objects.create(title="B-PUB", shelf=shelf)
    _ = make_django_type(
        "MarkedShelfType",
        library_models.Shelf,
        ("id",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_shape_mark_annotating_hook)},
    )
    marked_shelf, marked_book = _marked_book_filter()

    with default_manager_shape(library_models.Shelf, "annotating", "shape_mark"):
        at_root = marked_shelf.apply_sync(
            {"shape_mark": {"exact": 1}},
            library_models.Shelf._default_manager.all(),
            _make_info(),
        )
        root_codes = list(at_root.values_list("code", flat=True))
        rows = marked_book.apply_sync(
            {"shelf": {"shape_mark": {"exact": 1}}},
            library_models.Book.objects.all(),
            _make_info(),
        )
        titles = list(rows.values_list("title", flat=True))
    assert root_codes == ["aa-ok"]
    assert titles == ["B-PUB"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mark", "lookup", "value"),
    [
        (
            models.Value(
                Decimal("1.5"),
                output_field=models.DecimalField(max_digits=3, decimal_places=1),
            ),
            "exact",
            Decimal("1e30"),
        ),
        (models.Value(datetime.date(2020, 1, 1), output_field=models.DateField()), "year", 2**70),
        (
            models.Value(
                datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
                output_field=models.DateTimeField(),
            ),
            "year",
            2**70,
        ),
        (
            models.Value(
                datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
                output_field=models.DateTimeField(),
            ),
            "date__year",
            2**70,
        ),
    ],
    ids=[
        "decimal",
        "date",
        "datetime",
        "datetime-date",
    ],
)
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_flat_hop_value_check_reads_no_default_manager_annotation(
    *,
    mode: str,
    mark: models.Value,
    lookup: str,
    value: object,
) -> None:
    """A column only the default manager annotates is unknown to a flat leaf's hop checks.

    ``Shelf``'s default manager annotates ``mark`` (a decimal, a date, a datetime), which
    a flat ``Book`` leaf walking the declared ``shelf`` hop names with an out-of-range
    value (a decimal past the column's digits, a year past the integer range, directly or
    through a datetime's ``date``). The value checks run over every shelf as Django's
    join reads them, where ``mark`` does not exist, so the request answers Django's own
    ``FieldError`` at application on both executors, never a value refusal read from the
    manager's annotation.
    """
    branch = library_models.Branch.objects.create(name="Shaped")
    shelf = library_models.Shelf.objects.create(branch=branch, code="aa-ok")
    library_models.Book.objects.create(title="B-PUB", shelf=shelf)
    _ = make_django_type("MarkShelfType", library_models.Shelf, ("id",), node=False)

    class MarkShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class MarkBookFilter(FilterSet):
        shelf = RelatedFilter(MarkShelfFilter, field_name="shelf")
        shelf_mark = django_filters.NumberFilter(field_name="shelf__mark", lookup_expr=lookup)

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    def annotated_rows(self: models.Manager[models.Model]) -> models.QuerySet[models.Model]:
        return models.QuerySet[models.Model](self.model, using=self._db).annotate(mark=mark)

    def apply() -> QuerySet[library_models.Book]:
        if mode == "sync":
            return MarkBookFilter.apply_sync(
                {"shelf_mark": value},
                library_models.Book.objects.all(),
                _make_info(),
            )
        return asyncio.run(
            MarkBookFilter.apply_async(
                {"shelf_mark": value},
                library_models.Book.objects.all(),
                _make_info(),
            ),
        )

    manager = type("MarkAnnotating", (models.Manager,), {"get_queryset": annotated_rows})()
    options = library_models.Shelf._meta
    saved = options.default_manager_name
    library_models.Shelf.add_to_class("shape_rows", manager)
    options.default_manager_name = "shape_rows"
    _expire_shelf_managers()
    try:
        with pytest.raises(FieldError, match="Cannot resolve keyword 'mark' into field"):
            _ = list(apply())
    finally:
        options.default_manager_name = saved
        options.local_managers.remove(manager)
        delattr(library_models.Shelf, "shape_rows")
        _expire_shelf_managers()


def _expire_shelf_managers() -> None:
    """Drop the manager reads ``Shelf._meta`` caches, as ``Options._expire_cache`` does."""
    cache = vars(library_models.Shelf._meta)
    for name in (
        "managers",
        "managers_map",
        "base_manager",
        "default_manager",
    ):
        if name in cache:
            del cache[name]


def _passthrough_hook(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Model],
    _info: object,
) -> QuerySet[models.Model]:
    return queryset


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "walk",
        "model",
        "path",
        "value",
        "label",
        "expected",
    ),
    [
        (
            "forward",
            library_models.Book,
            "shelf__branch__name",
            "Shaped",
            "title",
            ["B-HID", "B-PUB"],
        ),
        (
            "reverse",
            library_models.Branch,
            "shelves__books__title",
            "B-HID",
            "name",
            ["Shaped"],
        ),
        (
            "unwalked",
            library_models.Book,
            "shelf__branch__name",
            "Shaped",
            "title",
            ["B-HID", "B-PUB"],
        ),
    ],
    ids=["forward", "reverse", "unwalked"],
)
def test_unscoped_intermediate_hop_reads_no_filtering_base_manager(
    *,
    walk: str,
    model: type[models.Model],
    path: str,
    value: str,
    label: str,
    expected: list[str],
    default_manager_shape: _ManagerShape,
) -> None:
    """An unscoped hop reads every row of its model, whatever ``Meta.base_manager_name`` names.

    Each path crosses ``Shelf``, which no type scopes, and ``Shelf``'s base
    manager hides ``zz-hidden`` (a base manager must not filter). With the far
    model's type hooked the leaf is walked (forward to ``Branch``, reverse to
    ``Book``) and the ``Shelf`` hop reads the rows Django's join reads, as the
    unwalked raw relation (no hooked type) does: the hidden shelf's rows match.
    """
    branch = library_models.Branch.objects.create(name="Shaped")
    shown = library_models.Shelf.objects.create(branch=branch, code="aa-ok")
    hidden = library_models.Shelf.objects.create(branch=branch, code="zz-hidden")
    library_models.Book.objects.create(title="B-PUB", shelf=shown)
    library_models.Book.objects.create(title="B-HID", shelf=hidden)
    if walk != "unwalked":
        far = library_models.Branch if walk == "forward" else library_models.Book
        _ = make_django_type(
            "HookedFarType",
            far,
            ("id",),
            node=False,
            namespace_extra={"get_queryset": classmethod(_passthrough_hook)},
        )
    chain_filter = type(
        "ChainFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": model, "fields": {path: ["exact"]}})},
    )
    assert issubclass(chain_filter, FilterSet)

    with default_manager_shape(library_models.Shelf, "base", "code"):
        rows = chain_filter.apply_sync(
            {path: {"exact": value}},
            model._default_manager.order_by(label),
            _make_info(),
        )

        assert list(rows.values_list(label, flat=True)) == expected
        assert list(library_models.Shelf._base_manager.values_list("code", flat=True)) == ["aa-ok"]


@pytest.mark.django_db
def test_related_visibility_hook_receives_parent_db_alias() -> None:
    """The child ``get_queryset`` visibility hook runs against the parent's alias."""
    seen: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Shelf],
            info: object,
        ) -> QuerySet[library_models.Shelf]:
            seen.append(queryset.db)
            return queryset

    assert registry.get(library_models.Shelf) is ShelfType

    BranchFilter = _branch_filter(_shelf_filter())

    BranchFilter._derive_related_visibility_querysets_sync(
        {"shelves": {"some": {"code": {"exact": "AAA"}}}},
        _make_info(),
        hop_visibility={},
        parent_db="shard_b",
    )
    assert seen == ["shard_b"]


def test_apply_sync_caps_related_recursion_depth() -> None:
    """A private continuation counter isolates the sync entry point's depth guard.

    A request cannot supply ``_depth``. Real input-driven related and logical recursion
    lives in the raw-argument HTTP tests; this direct call reaches the later guard
    without being refused by an earlier traversal of the same request input.
    """
    CategoryFilter = _category_filter()

    with pytest.raises(ConfigurationError) as excinfo:
        CategoryFilter.apply_sync(
            {"name": "x"},
            Category.objects.all(),
            _make_info(),
            _depth=CategoryFilter._MAX_LOGIC_DEPTH + 1,
        )
    assert "_MAX_LOGIC_DEPTH" in str(excinfo.value)


def test_apply_async_caps_related_recursion_depth() -> None:
    """Async sibling of ``test_apply_sync_caps_related_recursion_depth``."""
    CategoryFilter = _category_filter()

    with pytest.raises(ConfigurationError) as excinfo:
        asyncio.run(
            CategoryFilter.apply_async(
                {"name": "x"},
                Category.objects.all(),
                _make_info(),
                _depth=CategoryFilter._MAX_LOGIC_DEPTH + 1,
            ),
        )
    assert "_MAX_LOGIC_DEPTH" in str(excinfo.value)


@pytest.mark.parametrize(
    ("operator", "value"),
    [
        pytest.param("or", [None, {"name": {"exact": "x"}}], id="or-leading-inactive"),
        pytest.param("and", [{"name": {"exact": "x"}}, None], id="and-trailing-inactive"),
    ],
)
def test_validate_logic_branch_shape_accepts_inactive_list_element(
    operator: str,
    value: list[object],
) -> None:
    """A None list arm is inactive in either multi-branch operator and at either list position."""
    CategoryFilter = _category_filter()

    CategoryFilter._validate_logic_branch_shape(operator, value)


@pytest.mark.parametrize(
    ("input_value", "expected"),
    [
        pytest.param(None, [], id="none"),
        pytest.param(UNSET, [], id="unset"),
        pytest.param(
            {
                "and": [{"name": {"exact": "a"}}, None],
                "or": [None],
                "not": {"name": {"exact": "b"}},
            },
            [("and", [{"name": {"exact": "a"}}]), ("not", [{"name": {"exact": "b"}}])],
            id="wire-keys-and-inactive-arms",
        ),
        pytest.param(
            {"and_": [{"name": {"exact": "a"}}], "or_": None, "not_": None},
            [("and", [{"name": {"exact": "a"}}])],
            id="python-keys-and-inactive-operators",
        ),
    ],
)
def test_iter_logic_branches_walks_active_branches_and_filters_inactive(
    input_value: object,
    expected: list[tuple[str, list[dict[str, object]]]],
) -> None:
    """The private walker preserves operator order and skips inactive arms."""
    CategoryFilter = _category_filter()

    branches = [
        (operator.wire_name, children)
        for operator, children in CategoryFilter._iter_logic_branches(input_value)
    ]
    assert branches == expected


def test_iter_logic_branches_refuses_a_mapping_for_a_list_operator() -> None:
    """The private walker refuses an ``or`` holding one filter input where a list is required."""
    CategoryFilter = _category_filter()

    with pytest.raises(ConfigurationError) as excinfo:
        list(CategoryFilter._iter_logic_branches({"or": {"name": {"exact": "x"}}}))
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "FilterSet _category_filter.<locals>.CategoryFilter: logical branch 'or' takes a list "
        "of filter inputs, got a dict. Wrap the clauses as 'or: [{...}]'."
    )


def test_generation_provenance_framework_default_for_generated_leaf() -> None:
    """A plainly generated CharFilter leaf is ``framework_default``, no distinct."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["icontains"]}

    leaf = BookFilter.get_filters()["title__icontains"]
    record = filter_generation_provenance(leaf)
    assert record == "framework_default"
    assert leaf.distinct is False
    assert _expansion_record(leaf) is None


def test_generation_provenance_package_replacement_for_own_pk_global_id() -> None:
    """The own-PK GlobalID branch stamps ``package_replacement`` on the returned instance."""
    CategoryType = _register_relay_target(Category)

    CategoryFilter = _category_filter()

    CategoryFilter._owner_definition = CategoryType.__django_strawberry_definition__
    pk_field = Category._meta.pk

    resolved = CategoryFilter.filter_for_field(pk_field, "id", "exact")
    assert isinstance(resolved, GlobalIDFilter)
    record = filter_generation_provenance(resolved)
    assert record == "package_replacement"
    assert resolved.distinct is False


def test_generation_provenance_package_replacement_for_relay_relation() -> None:
    """The Relay-relation branch stamps ``package_replacement`` on the returned instance."""
    _register_relay_target(library_models.Genre)

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Book._meta.get_field("genres")
    resolved = BookFilter.filter_for_field(field, "genres")
    assert isinstance(resolved, GlobalIDMultipleChoiceFilter)
    record = filter_generation_provenance(resolved)
    assert record == "package_replacement"
    # ``genres`` is an M2M (a many-side hop), so the framework adds distinct.
    assert resolved.distinct is True


def test_generation_provenance_declared_for_consumer_declared_filter() -> None:
    """A consumer-declared filter attribute is ``declared``."""

    class BookFilter(FilterSet):
        title_search = django_filters.CharFilter(field_name="title")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    leaf = BookFilter.get_filters()["title_search"]
    record = filter_generation_provenance(leaf)
    assert record == "declared"


def test_generation_provenance_stamps_each_literal_origin() -> None:
    """Each generation path stamps the literal origin its leaf was generated under."""

    class DeclaredFilter(FilterSet):
        title_search = django_filters.CharFilter(field_name="title")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class GeneratedFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["icontains"]}

    def _override_extra(_f: object) -> dict[str, object]:
        return {"required": True}

    class OverriddenFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}
            filter_overrides = {
                models.TextField: {
                    "filter_class": django_filters.CharFilter,
                    "extra": _override_extra,
                },
            }

    CategoryType = _register_relay_target(Category)
    CategoryFilter = _category_filter()
    CategoryFilter._owner_definition = CategoryType.__django_strawberry_definition__
    resolved = CategoryFilter.filter_for_field(Category._meta.pk, "id", "exact")

    assert filter_generation_provenance(DeclaredFilter.get_filters()["title_search"]) == (
        "declared"
    )
    assert filter_generation_provenance(GeneratedFilter.get_filters()["title__icontains"]) == (
        "framework_default"
    )
    assert filter_generation_provenance(OverriddenFilter.get_filters()["title"]) == (
        "override_generated"
    )
    assert filter_generation_provenance(resolved) == "package_replacement"


def test_generation_provenance_override_generated_for_meta_filter_overrides() -> None:
    """A leaf produced through ``Meta.filter_overrides`` is ``override_generated``.

    The override must GENUINELY diverge from the package policy: ownership is a
    normalized VALUE comparison, so a ``filter_overrides`` entry
    byte-equal to the package default (same ``filter_class``, no ``extra``) is
    framework-equivalent -- the generated filter would be identical to the package's own.
    A consumer ``extra`` provider (here ``required=True``) makes the normalized entry
    diverge, which is the real consumer-owned case.
    """

    def _override_extra(_f: object) -> dict[str, object]:
        return {"required": True}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}
            # ``Book.title`` is a ``TextField``; key the override on its class so
            # ``try_dbfield`` matches it (the framework mirrors django-filter's
            # own MRO-walked override selection). The consumer ``extra`` provider
            # diverges the normalized entry from the package default.
            filter_overrides = {
                models.TextField: {
                    "filter_class": django_filters.CharFilter,
                    "extra": _override_extra,
                },
            }

    leaf = BookFilter.get_filters()["title"]
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"


def test_generation_provenance_framework_default_distinct_for_to_many_path() -> None:
    """A generated to-many path leaf is ``framework_default`` and ``distinct``."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

    leaf = BookFilter.get_filters()["genres__name__icontains"]
    record = filter_generation_provenance(leaf)
    assert record == "framework_default"
    assert leaf.distinct is True


def test_generation_provenance_framework_default_not_distinct_for_to_one_path() -> None:
    """A generated to-one path leaf is ``framework_default`` and not ``distinct``."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf__code": ["icontains"]}

    leaf = BookFilter.get_filters()["shelf__code__icontains"]
    record = filter_generation_provenance(leaf)
    assert record == "framework_default"
    assert leaf.distinct is False


def test_generation_provenance_expanded_leaf_inherits_generated_child_origin() -> None:
    """An expanded leaf inherits the child leaf's origin and records the child filter it copies."""

    class GenreFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["icontains"]}

    class BookFilter(FilterSet):
        genres = RelatedFilter(GenreFilter, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    leaf = BookFilter.get_filters()["genres__name__icontains"]
    record = filter_generation_provenance(leaf)
    assert record == "framework_default"
    assert _expansion_record(leaf) == ChildProjection(GenreFilter, "name__icontains", "genres")


def test_generation_provenance_expanded_leaf_of_declared_child_stays_declared() -> None:
    """Appearing in expansion output does not make a DECLARED child expanded-generated."""

    class GenreFilter(FilterSet):
        label = django_filters.CharFilter(field_name="name")

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    class BookFilter(FilterSet):
        genres = RelatedFilter(GenreFilter, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    leaf = BookFilter.get_filters()["genres__label"]
    record = filter_generation_provenance(leaf)
    assert record == "declared"
    assert _expansion_record(leaf) == ChildProjection(GenreFilter, "label", "genres")


def test_generation_provenance_expanded_leaf_of_unstamped_child_stays_none() -> None:
    """An expanded copy of an UNSTAMPED child leaf inherits no record (fail closed)."""

    class GenreFilter(FilterSet):
        @classmethod
        @override
        def filter_for_field(
            cls,
            field: ModelField,
            field_name: str,
            lookup_expr: str | None = None,
        ) -> CharFilter:
            # Returns its OWN object, so the child leaf carries no framework record.
            return django_filters.CharFilter(field_name=field_name)

        class Meta:
            model = library_models.Genre
            fields = {"name": ["icontains"]}

    class BookFilter(FilterSet):
        genres = RelatedFilter(GenreFilter, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    leaf = BookFilter.get_filters()["genres__name__icontains"]
    assert filter_generation_provenance(leaf) is None


def test_generation_provenance_none_for_consumer_overridden_filter_for_field() -> None:
    """A consumer ``filter_for_field`` returning its OWN object yields no record."""

    class OverridingFilter(FilterSet):
        @classmethod
        @override
        def filter_for_field(
            cls,
            field: ModelField,
            field_name: str,
            lookup_expr: str | None = None,
        ) -> CharFilter:
            return django_filters.CharFilter(field_name=field_name)

        class Meta:
            model = library_models.Book
            fields = {"title": ["icontains"]}

    leaf = OverridingFilter.get_filters()["title__icontains"]
    assert filter_generation_provenance(leaf) is None


def test_generation_provenance_survives_deepcopy_and_per_request_instance() -> None:
    """The record survives ``copy.deepcopy`` and the per-request instance filters."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"], "title": ["exact"]}

    base_leaf = BookFilter.get_filters()["genres__name__icontains"]
    clone = copy.deepcopy(base_leaf)
    clone_record = filter_generation_provenance(clone)
    assert clone_record == filter_generation_provenance(base_leaf)
    assert clone_record is not None
    assert clone.distinct is True

    instance = BookFilter(
        data={},
        queryset=library_models.Book.objects.all(),
        request=None,
    )
    instance_record = filter_generation_provenance(instance.filters["genres__name__icontains"])
    assert instance_record == "framework_default"
    assert instance.filters["genres__name__icontains"].distinct is True


def test_generation_provenance_declared_never_restamped_by_later_machinery() -> None:
    """A declared filter's ``declared`` origin survives later machinery."""

    class BookFilter(FilterSet):
        custom = django_filters.CharFilter(field_name="title")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    declared = BookFilter.declared_filters["custom"]
    first = filter_generation_provenance(declared)
    assert first == "declared"

    # Repeated expansion passes keep the origin.
    BookFilter.get_filters()
    BookFilter.get_filters()
    assert filter_generation_provenance(declared) == "declared"


def test_a_borrowed_generated_leaf_gets_its_own_declared_provenance_and_no_eligibility() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    class SourceBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    assert SourceBookFilter._is_generation_capable() is True
    SourceBookFilter.get_filters()
    source_leaf = SourceBookFilter.base_filters["loans__note__icontains"]
    assert filter_generation_provenance(source_leaf) == "framework_default"
    borrowed = copy.deepcopy(source_leaf)
    assert _provenance(borrowed) == "framework_default"

    class DeclaredReuse(FilterSet):
        loans__note__icontains = borrowed

        class Meta:
            model = library_models.Book
            fields = {"title": ["icontains"]}

    own_decl = DeclaredReuse.declared_filters["loans__note__icontains"]
    assert own_decl is not borrowed
    assert _provenance(borrowed) == "framework_default"
    assert filter_generation_provenance(source_leaf) == "framework_default"
    assert _provenance(own_decl) == "declared"
    DeclaredReuse.get_filters()
    snapshot = DeclaredReuse._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(DeclaredReuse, "loans__note__icontains") is None


def test_inherited_declared_filter_keeps_its_declared_origin() -> None:
    """Positive control: an INHERITED declared filter keeps its ``declared`` origin.

    A subclass that does not re-declare the filter must not restamp or mangle the
    inherited declaration: it is the SAME instance, and its ``declared`` origin (stamped
    by the base class's metaclass run) is retained.
    """

    class BaseDeclaredFilter(FilterSet):
        title_search = django_filters.CharFilter(field_name="title")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    base_decl = BaseDeclaredFilter.declared_filters["title_search"]
    assert filter_generation_provenance(base_decl) == "declared"

    class SubDeclaredFilter(BaseDeclaredFilter):
        pass

    inherited = SubDeclaredFilter.declared_filters["title_search"]
    # Same instance, still ``declared`` after the subclass run.
    assert inherited is base_decl
    assert filter_generation_provenance(inherited) == "declared"


def test_inherited_declaration_without_record_is_backfilled() -> None:
    """The ``if provenance is None`` fallback backfills a record-less inheritance.

    The fallback is kept for an inherited declaration that somehow reaches
    the subclass metaclass run without a provenance stamp: it is stamped
    ``declared`` (never left record-less), while an inherited declaration that DOES
    carry a record is untouched (covered by the positive control above).
    """

    class BaseDeclaredFilter(FilterSet):
        title_search = django_filters.CharFilter(field_name="title")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    base_decl = BaseDeclaredFilter.declared_filters["title_search"]
    # Strip the record stamped at base creation to simulate an inherited
    # declaration that reaches the subclass metaclass run without one.
    base_decl.__dict__.pop(_GENERATION_PROVENANCE_ATTR, None)
    assert filter_generation_provenance(base_decl) is None

    class SubDeclaredFilter(BaseDeclaredFilter):
        pass

    inherited = SubDeclaredFilter.declared_filters["title_search"]
    assert inherited is base_decl
    assert filter_generation_provenance(inherited) == "declared"


def test_leaf_eligibility_covers_direct_leaves_only() -> None:
    """A direct to-many leaf is eligible, a direct to-one leaf is not, an expansion answers ``None``."""

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["icontains"]}

    class BookFilter(FilterSet):
        shelf = RelatedFilter(ShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["icontains"], "genres__name": ["icontains"]}

    BookFilter.get_filters()
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None

    assert _eligibility(BookFilter, "genres__name__icontains") is True
    # Classified against the ROOT model (Book), on the model-field path.
    assert classify_path(library_models.Book, "genres__name").first_many_index is not None
    to_many = filter_generation_provenance(snapshot.filters["genres__name__icontains"])
    assert to_many == "framework_default"

    assert _eligibility(BookFilter, "title__icontains") is False
    assert classify_path(library_models.Book, "title").first_many_index is None
    to_one = filter_generation_provenance(snapshot.filters["title__icontains"])
    assert to_one == "framework_default"
    assert _expansion_record(snapshot.filters["title__icontains"]) is None

    # The expansion is a framework-generated leaf of the child set, and its eligibility is still ``None``.
    expanded = snapshot.filters["shelf__code__icontains"]
    expanded_record = filter_generation_provenance(expanded)
    assert expanded_record == "framework_default"
    assert _expansion_record(expanded) == ChildProjection(ShelfFilter, "code__icontains", "shelf")
    assert _eligibility(BookFilter, "shelf__code__icontains") is None


def test_leaf_eligibility_is_none_for_declared_and_method_filters() -> None:
    """Declared filters (incl. method filters) are ``declared`` origin -> eligibility ``None``."""

    class BookFilter(FilterSet):
        title_search = django_filters.CharFilter(field_name="title")
        note_method = django_filters.CharFilter(
            field_name="title",
            method="filter_note",
        )

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        def filter_note(
            self,
            queryset: QuerySet[library_models.Book],
            _name: str,
            _value: object,
        ) -> QuerySet[library_models.Book]:
            return queryset

    BookFilter.get_filters()
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    # A framework-generated leaf DOES get an eligibility answer ...
    assert _eligibility(BookFilter, "title") is not None
    # ... but declared / method-carrying declared leaves do NOT (fail closed).
    assert _eligibility(BookFilter, "title_search") is None
    assert _eligibility(BookFilter, "note_method") is None


def test_leaf_eligibility_is_none_for_override_generated_leaf() -> None:
    """A ``Meta.filter_overrides`` product is ``override_generated`` -> eligibility ``None``.

    The override must GENUINELY diverge from the package policy (a consumer ``extra``
    provider here): a byte-equal override is framework-equivalent under the normalized
    value comparison and would keep its row.
    """

    def _override_extra(_f: object) -> dict[str, object]:
        return {"required": True}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}
            filter_overrides = {
                django_models.TextField: {
                    "filter_class": django_filters.CharFilter,
                    "extra": _override_extra,
                },
            }

    BookFilter.get_filters()
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "title") is None


def test_leaf_eligibility_answers_a_package_replacement_global_id_leaf() -> None:
    """An own-PK GlobalID ``package_replacement`` leaf gets an answer (ineligible per path)."""
    GenreType = _register_relay_target(library_models.Genre)

    class GenreFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"id": ["exact"], "name": ["icontains"]}

    GenreFilter._owner_definition = GenreType.__django_strawberry_definition__

    GenreFilter.get_filters()
    snapshot = GenreFilter._expansion_snapshot()
    assert snapshot is not None
    id_provenance = filter_generation_provenance(snapshot.filters["id"])
    assert id_provenance == "package_replacement"
    # The own PK is a local column (no many-side hop), so it is ineligible.
    assert _eligibility(GenreFilter, "id") is False
    assert classify_path(library_models.Genre, "id").first_many_index is None


def test_leaf_eligibility_raises_on_unclassifiable_framework_leaf() -> None:
    """A framework-generated leaf with an unresolvable path is a defect -> RAISES.

    Unreachable through the public pipeline (``get_model_field`` guards
    generation), so the internal build helper is exercised directly with a
    synthetic provenance-stamped filter whose ``field_name`` is garbage.
    """
    leaf = django_filters.CharFilter(field_name="not_a_real_field")
    setattr(leaf, _GENERATION_PROVENANCE_ATTR, "framework_default")
    with pytest.raises(PathResolutionError):
        _leaf_eligibility(library_models.Book, leaf)


def test_leaf_eligibility_never_classifies_declared_leaf() -> None:
    """A declared leaf with a garbage path returns ``None`` and is NEVER classified."""
    leaf = django_filters.CharFilter(field_name="not_a_real_field")
    setattr(leaf, _GENERATION_PROVENANCE_ATTR, "declared")
    # No raise despite the unresolvable path -- declared leaves fail closed.
    assert _leaf_eligibility(library_models.Book, leaf) is None


def test_leaf_eligibility_returns_none_for_unstamped_leaf() -> None:
    """An unstamped (consumer-returned) leaf has no record -> eligibility ``None``, fail closed."""
    leaf = django_filters.CharFilter(field_name="genres__name")
    assert _leaf_eligibility(library_models.Book, leaf) is None


def test_expansion_snapshot_build_failure_publishes_nothing_then_retry_recovers() -> None:
    """A mid-build classification failure publishes NOTHING; a retry republishes both."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"], "genres__name": ["icontains"]}

    real_classify = classify_path
    calls = {"n": 0}

    def flaky_classify(model: type[django_models.Model], field_path: str) -> ClassifiedPath:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise PathResolutionError(model, field_path, field_path)
        return real_classify(model, field_path)

    unpublished = BookFilter.base_filters
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(sets_module, "classify_path", flaky_classify)
    try:
        with pytest.raises(PathResolutionError):
            BookFilter.get_filters()
        # A failed publication published neither the table nor the snapshot.
        assert "_expanded_snapshot" not in BookFilter.__dict__
        assert BookFilter.base_filters is unpublished
        assert BookFilter._expansion_snapshot() is None
    finally:
        monkeypatch.undo()

    # After un-patching, the next build succeeds and republishes both together.
    filters = BookFilter.get_filters()
    assert "genres__name__icontains" in filters
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookFilter, "genres__name__icontains") is not None


def test_expansion_snapshot_is_isolated_per_subclass() -> None:
    """A subclass builds its OWN snapshot and never observes its parent's."""

    class BaseBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

    class SubBookFilter(BaseBookFilter):
        pass

    BaseBookFilter.get_filters()
    parent_snapshot = BaseBookFilter._expansion_snapshot()
    assert parent_snapshot is not None

    SubBookFilter.get_filters()
    sub_snapshot = SubBookFilter._expansion_snapshot()
    assert sub_snapshot is not None
    # Distinct objects; the subclass never inherits the parent's classification.
    assert sub_snapshot is not parent_snapshot
    # The parent's snapshot is unchanged by the subclass build.
    assert BaseBookFilter._expansion_snapshot() is parent_snapshot


def test_expansion_snapshot_absent_for_unresolved_lazy_target() -> None:
    """A ``RelatedFilter`` naming a not-registered target caches no snapshot; each call rebuilds."""

    class BranchFilter(FilterSet):
        # A reference to a non-existent class - expansion raises and nothing
        # (neither the filter cache nor the snapshot) is published, mirroring
        # ``test_filterset_get_filters_does_not_cache_when_string_filterset_remains``.
        bogus = RelatedFilter("DefinitelyDoesNotExistFilter", field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    with pytest.raises(ImportError):
        BranchFilter.get_filters()
    assert BranchFilter._expansion_snapshot() is None
    assert "_expanded_snapshot" not in BranchFilter.__dict__
    # Each call re-attempts the build (no half-built snapshot is ever cached).
    with pytest.raises(ImportError):
        BranchFilter.get_filters()
    assert BranchFilter._expansion_snapshot() is None


def test_expansion_snapshot_none_before_first_use_and_published_by_first_construction() -> None:
    """The accessor is ``None`` until a set's first use; its first construction publishes it.

    Before any use no snapshot exists, so the adapter treats every flat name as a
    non-candidate. Constructing the set is its first use: it publishes the set and its
    ``RelatedFilter`` target, and the instance copies the flat copy the expansion adds.
    """
    ShelfFilter = _shelf_filter()
    BranchFilter = _branch_filter(ShelfFilter)

    assert ShelfFilter._expansion_snapshot() is None
    assert BranchFilter._expansion_snapshot() is None
    assert "shelves__code" not in BranchFilter.base_filters
    instance = BranchFilter(
        data={},
        queryset=library_models.Branch.objects.all(),
        request=None,
    )
    snapshot = BranchFilter._expansion_snapshot()
    assert snapshot is not None
    assert ShelfFilter._expansion_snapshot() is not None
    assert list(instance.filters) == list(snapshot.filters)
    assert "shelves__code" in instance.filters


def test_expansion_snapshot_reset_by_registry_clear_and_rebuilt_fresh() -> None:
    """``registry.clear()`` resets filters + metadata together; the next build republishes."""

    class GenreFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["icontains"]}

    class BookFilter(FilterSet):
        genres = RelatedFilter(GenreFilter, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    BookFilter.get_filters()
    snapshot = BookFilter._expansion_snapshot()
    assert snapshot is not None
    assert "genres__name__icontains" in snapshot.filters
    assert _eligibility(BookFilter, "title") is not None

    registry.clear()

    # The snapshot slot is gone from the class dict together with the filter
    # cache -- no stale metadata observable between the clear and the rebuild.
    assert "_expanded_snapshot" not in BookFilter.__dict__
    assert "_expanded_filters" not in BookFilter.__dict__
    assert BookFilter._expansion_snapshot() is None

    BookFilter.get_filters()
    rebuilt = BookFilter._expansion_snapshot()
    assert rebuilt is not None
    assert rebuilt is not snapshot
    assert "genres__name__icontains" in rebuilt.filters
    assert _eligibility(BookFilter, "title") is not None


def _routed_exists(queryset: QuerySet[django_models.Model]) -> list[Exists]:
    """Return the outer-rooted ``EXISTS`` terms routed flat leaves filtered ``queryset`` by."""
    return [
        term
        for node in queryset.query.where.children
        if isinstance(term := read_attr(node, "lhs", None), Exists)
        and term.query.model is queryset.model
    ]


def test_a_no_op_constructor_keeps_the_frozen_candidate_unroutable() -> None:
    """Generation capability, candidate bits and the Python selected class are private metadata.

    Native outer JOIN semantics, exact occurrences and query counts are owned by
    ``examples/fakeshop/test_query/test_filter_querysets_api.py::test_parent_generation_seams_keep_their_outer_join_and_authored_occurrences``.
    """

    class InitOverrideFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    assert InitOverrideFilter._is_generation_capable() is False
    InitOverrideFilter.get_filters()
    assert _eligibility(InitOverrideFilter, "loans__note__icontains") is True
    assert "loans__note__icontains" not in _snapshot(InitOverrideFilter).routed


def test_a_mutating_generation_hook_keeps_its_frozen_candidate_unroutable() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    class MutatingFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

        @classmethod
        @override
        def filter_for_field(
            cls,
            field: ModelField,
            field_name: str,
            lookup_expr: str | None = None,
        ) -> Filter:
            leaf = super().filter_for_field(field, field_name, lookup_expr)
            assert leaf is not None
            leaf.exclude = True  # consumer mutation of the framework-stamped leaf
            return leaf

    assert MutatingFilter._is_generation_capable() is False
    MutatingFilter.get_filters()
    assert _eligibility(MutatingFilter, "loans__note__icontains") is True
    assert "loans__note__icontains" not in _snapshot(MutatingFilter).routed


def test_filter_override_distinct_is_preserved_on_to_many_path() -> None:
    """A consumer ``distinct=True`` override reaches the leaf without a framework stamp.

    The override owns the selection, so the to-many path grants no framework
    ``distinct``: the ``True`` on the leaf can only have come from the consumer's
    ``extra`` provider, and the provenance stamp is ``override_generated``.
    """

    def _override_extra(_field: object) -> dict[str, object]:
        return {"distinct": True}

    class OverrideFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}
            filter_overrides = {
                django_models.TextField: {"filter_class": CharFilter, "extra": _override_extra},
            }

    leaf = OverrideFilter.get_filters()["loans__note__icontains"]
    assert leaf.distinct is True
    provenance = filter_generation_provenance(leaf)
    assert provenance == "override_generated"


def test_filter_for_lookup_override_own_relay_pk_is_preserved() -> None:
    """A consumer ``filter_for_lookup`` override is not replaced with GlobalID."""
    CategoryType = _register_relay_target(Category)

    class OverrideFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"id": ["exact"]}

        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[CharFilter], dict[str, object]]:
            return CharFilter, {}

    OverrideFilter._owner_definition = CategoryType.__django_strawberry_definition__
    leaf = OverrideFilter.get_filters()["id"]
    assert isinstance(leaf, CharFilter)
    assert not isinstance(leaf, GlobalIDFilter)
    provenance = filter_generation_provenance(leaf)
    assert provenance == "override_generated"


def test_filter_override_extra_only_does_not_add_distinct_on_to_many_path() -> None:
    """An extra-only consumer override keeps the default distinct value."""

    def _override_extra(_field: object) -> dict[str, object]:
        return {}

    class OverrideFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}
            filter_overrides = {
                django_models.TextField: {"filter_class": CharFilter, "extra": _override_extra},
            }

    leaf = OverrideFilter.get_filters()["loans__note__icontains"]
    assert leaf.distinct is False
    provenance = filter_generation_provenance(leaf)
    assert provenance == "override_generated"
    snapshot = OverrideFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(OverrideFilter, "loans__note__icontains") is None


def test_filter_override_own_relay_pk_is_preserved() -> None:
    """A consumer own-PK override is not replaced with a GlobalID filter."""
    CategoryType = _register_relay_target(Category)

    def _override_extra(_field: object) -> dict[str, object]:
        return {}

    class OverrideFilter(FilterSet):
        class Meta:
            model = Category
            fields = {"id": ["exact"]}
            filter_overrides = {
                django_models.BigAutoField: {"filter_class": CharFilter, "extra": _override_extra},
            }

    OverrideFilter._owner_definition = CategoryType.__django_strawberry_definition__
    leaf = OverrideFilter.get_filters()["id"]
    assert isinstance(leaf, CharFilter)
    assert not isinstance(leaf, GlobalIDFilter)
    provenance = filter_generation_provenance(leaf)
    assert provenance == "override_generated"


def test_a_parent_lookup_override_keeps_its_custom_class_and_unroutable_candidate() -> None:
    """Generation capability, candidate bits and the Python selected class are private metadata.

    Native outer JOIN semantics, exact occurrences and query counts are owned by
    ``examples/fakeshop/test_query/test_filter_querysets_api.py::test_parent_generation_seams_keep_their_outer_join_and_authored_occurrences``.
    """

    class CustomGenerated(django_filters.CharFilter):
        """A consumer-owned generated filter class returned from filter_for_lookup."""

    class LookupOverrideFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[Filter] | None, dict[str, object]]:
            _default_class, params = super().filter_for_lookup(field, lookup_type)
            return CustomGenerated, params

    assert LookupOverrideFilter._is_generation_capable() is False
    LookupOverrideFilter.get_filters()
    leaf = LookupOverrideFilter.get_filters()["loans__note__icontains"]
    assert isinstance(leaf, CustomGenerated)
    assert "loans__note__icontains" not in _snapshot(LookupOverrideFilter).routed


def test_a_copied_defaults_table_keeps_the_frozen_candidate_unroutable() -> None:
    """Generation capability, candidate bits and the Python selected class are private metadata.

    Native outer JOIN semantics, exact occurrences and query counts are owned by
    ``examples/fakeshop/test_query/test_filter_querysets_api.py::test_parent_generation_seams_keep_their_outer_join_and_authored_occurrences``.
    """

    class DefaultsOverrideFilter(FilterSet):
        # A shadowing COPY is a NEW dict object, so it breaks the identity check against
        # django-filter's ``BaseFilterSet.FILTER_DEFAULTS`` and the class is not
        # generation-capable.
        FILTER_DEFAULTS = dict(FilterSet.FILTER_DEFAULTS)

        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    assert DefaultsOverrideFilter._is_generation_capable() is False
    DefaultsOverrideFilter.get_filters()
    assert "loans__note__icontains" not in _snapshot(DefaultsOverrideFilter).routed


def test_an_instance_replacement_constructor_keeps_its_frozen_candidate_unroutable() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    class ReplacingFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres__name": ["icontains"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            # Replace the deepcopied live filter with an unstamped title filter.
            self.filters["genres__name__icontains"] = CharFilter(
                field_name="title",
                lookup_expr="icontains",
            )

    assert ReplacingFilter._is_generation_capable() is False
    ReplacingFilter.get_filters()
    assert _eligibility(ReplacingFilter, "genres__name__icontains") is True
    assert "genres__name__icontains" not in _snapshot(ReplacingFilter).routed


def test_an_unmodified_generated_candidate_is_frozen_as_eligible_and_routable() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    class BookLoanFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    assert BookLoanFilter._is_generation_capable() is True
    BookLoanFilter.get_filters()
    assert _eligibility(BookLoanFilter, "loans__note__icontains") is True
    assert "loans__note__icontains" in _snapshot(BookLoanFilter).routed


def test_is_generation_capable_true_for_unmodified_subclass() -> None:
    """A plain package ``FilterSet`` subclass with no seam override IS capable."""

    class PlainFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    assert PlainFilter._is_generation_capable() is True
    assert PlainFilter.FILTER_DEFAULTS is FilterSet.FILTER_DEFAULTS


@pytest.mark.parametrize("seam", ["filter_for_field", "filter_for_lookup"])
def test_is_generation_capable_true_for_a_classmethod_rewrap_of_the_package_seam(
    seam: str,
) -> None:
    """A subclass re-wrapping the package's own seam function in a ``classmethod`` overrides nothing."""
    stored = class_namespace(FilterSet)[seam]
    package_function = read_attr(stored, "__func__", stored)
    assert callable(package_function)

    class RewrappedFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    setattr(RewrappedFilter, seam, classmethod(package_function))

    assert class_namespace(RewrappedFilter)[seam] is not class_namespace(FilterSet)[seam]
    assert RewrappedFilter._is_generation_capable() is True


def test_is_generation_capable_false_for_plain_function_seam_override() -> None:
    """A ``filter_for_field`` shadowed by a plain function is an override -> False.

    ``introspection.overrides`` compares the function each class stores for the seam: a
    plain function is its own stored function, which is not the one ``FilterSet``'s
    ``classmethod`` holds, so ``_is_generation_capable`` reports the seam
    overridden without binding or calling it. Empty ``fields`` keeps class
    creation from invoking the shadowed seam during ``get_filters``.
    """

    def _plain_seam(
        _field: ModelField,
        _field_name: str,
        _lookup_expr: str | None = None,
    ) -> NoReturn:
        raise AssertionError("never invoked")

    class PlainSeamFilter(FilterSet):
        # basedpyright: the seam is shadowed by a plain function on purpose; the test proves
        # ``_is_generation_capable`` reads it as an override without calling it
        filter_for_field = _plain_seam  # pyright: ignore[reportAssignmentType]

        class Meta:
            model = library_models.Book
            fields = []

    # A plain function, not a ``classmethod`` or bound method: it has no ``__func__``.
    assert not hasattr(PlainSeamFilter.filter_for_field, "__func__")
    assert PlainSeamFilter._is_generation_capable() is False


def test_a_custom_generated_child_keeps_its_class_provenance_and_no_eligibility() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    _register_plain_types(library_models.Loan)

    class CustomChildGenerated(django_filters.CharFilter):
        """A consumer-owned generated filter class returned from the CHILD's seam."""

    class ChildLoanFilter(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"note": ["icontains"]}

        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[Filter] | None, dict[str, object]]:
            _default_class, params = super().filter_for_lookup(field, lookup_type)
            return CustomChildGenerated, params

    class ParentBookFilter(FilterSet):
        loans = RelatedFilter(ChildLoanFilter, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    assert ParentBookFilter._is_generation_capable() is True
    assert ChildLoanFilter._is_generation_capable() is False
    leaf = ParentBookFilter.get_filters()["loans__note__icontains"]
    assert isinstance(leaf, CustomChildGenerated)
    assert _provenance(leaf) == "framework_default"
    assert not _is_audited_family(leaf)  # unaudited subclass -> no family
    assert _eligibility(ParentBookFilter, "loans__note__icontains") is None


def test_a_stock_generated_child_copy_is_owned_by_the_declared_branch() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_raw_filter_forms_api.py``.
    """
    _register_plain_types(library_models.Loan)

    class ChildLoanFilter(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"note": ["icontains"]}

    class ParentBookFilter(FilterSet):
        loans = RelatedFilter(ChildLoanFilter, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    assert ParentBookFilter._is_generation_capable() is True
    assert ChildLoanFilter._is_generation_capable() is True
    leaf = ParentBookFilter.get_filters()["loans__note__icontains"]
    assert _is_audited_family(leaf)
    assert _eligibility(ParentBookFilter, "loans__note__icontains") is None


def test_origin_isnull_boolean_override_on_many_side_is_override_generated() -> None:
    """A BooleanField override selected by ``isnull`` -> override_generated.

    ``Loan.note`` is a ``TextField``; the ``isnull`` lookup resolves the SELECTION
    field to ``BooleanField``, which the consumer override governs. The generated
    ``loans__note__isnull`` leaf (a many-side path) must therefore be
    ``override_generated`` and INELIGIBLE (eligibility ``None``), even though the
    unresolved model field is a TextField.
    """

    class CustomBoolean(django_filters.BooleanFilter):
        """Consumer override BooleanField product."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["isnull"]}
            filter_overrides = {
                models.BooleanField: {"filter_class": CustomBoolean},
            }

    leaf = BookFilter.get_filters()["loans__note__isnull"]
    # django-filter actually selected the override product ...
    assert isinstance(leaf, CustomBoolean)
    # ... and the origin oracle agrees via the RESOLVED (BooleanField) selection.
    assert _provenance(leaf) == "override_generated"
    # An override product has eligibility ``None`` -> never routed.
    assert _eligibility(BookFilter, "loans__note__isnull") is None


def test_origin_transform_output_field_selects_override_is_override_generated() -> None:
    """A transform whose OUTPUT field selects an override -> override_generated.

    ``ScalarSpecimen.occurred_on`` is a ``DateField``; the ``year`` transform
    resolves the output field to ``IntegerField``, which the consumer override
    governs. The generated ``occurred_on__year`` leaf must be classified from
    that resolved output field, not the unresolved ``DateField``.
    """

    class CustomNumber(django_filters.NumberFilter):
        """Consumer override IntegerField product."""

    class SpecimenFilter(FilterSet):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"occurred_on": ["year"]}
            filter_overrides = {
                models.IntegerField: {"filter_class": CustomNumber},
            }

    leaf = SpecimenFilter.get_filters()["occurred_on__year"]
    assert isinstance(leaf, CustomNumber)
    assert _provenance(leaf) == "override_generated"


def test_origin_precision_plain_many_side_leaf_stays_framework_default_and_eligible() -> None:
    """An unmatched leaf on an override-bearing class stays framework_default.

    On the SAME class that carries a ``BooleanField`` override, the plain
    ``loans__note__icontains`` leaf resolves to a ``TextField`` selection the
    override does NOT govern, so it stays ``framework_default``, eligible AND
    routable. This proves per-leaf precision -- a
    ``filter_overrides`` entry does NOT blanket-demote every leaf on the class.
    """

    class CustomBoolean(django_filters.BooleanFilter):
        """Consumer override that governs only the isnull-resolved BooleanField."""

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains", "isnull"]}
            filter_overrides = {
                models.BooleanField: {"filter_class": CustomBoolean},
            }

    BookFilter.get_filters()
    # isnull leaf is the override product -> no eligibility answer.
    assert _eligibility(BookFilter, "loans__note__isnull") is None
    # icontains leaf is untouched by the BooleanField override.
    icontains = BookFilter.get_filters()["loans__note__icontains"]
    assert _provenance(icontains) == "framework_default"
    assert _eligibility(BookFilter, "loans__note__icontains") is True
    assert "loans__note__icontains" in _snapshot(BookFilter).routed


def test_generation_origin_oracle_fails_closed_on_unresolvable_lookup() -> None:
    """``_generation_origin_for_field`` returns override_generated when resolve_field raises.

    A lookup that cannot be resolved raises ``FieldLookupError`` upstream before
    any filter is generated (so such a leaf can never become an eligible
    candidate); the oracle fails closed to ``override_generated`` -- the
    ineligible origin -- so an unresolvable lookup is never treated as an
    eligible framework leaf. Exercised directly because the public generation
    path raises before reaching here.
    """

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    field = library_models.Genre._meta.get_field("name")
    assert (
        BookFilter._generation_origin_for_field(field, "not_a_real_lookup") == "override_generated"
    )


def test_method_owned_leaf_is_ineligible_on_framework_many_side_path() -> None:
    """A framework-origin many-side leaf carrying a consumer ``method`` is INELIGIBLE.

    ``_leaf_eligibility`` requires ``method is None`` -- a set method
    routes through a consumer ``FilterMethod`` whose semantics the correlated adapter
    must never smuggle into a subquery. A synthetic
    framework-stamped leaf with a genuine to-many ``field_name`` but a set method gets
    an eligibility answer that is ``False`` SOLELY because of the method (mirrors the
    unknown-family eligibility probe).
    """

    def _passthrough_method(qs: object, _name: str, _value: object) -> object:
        return qs

    leaf = CharFilter(field_name="genres", method=_passthrough_method)
    setattr(leaf, _GENERATION_PROVENANCE_ATTR, "framework_default")
    assert _is_audited_family(leaf)  # CharFilter IS a registered family
    assert classify_path(library_models.Book, "genres").first_many_index is not None
    assert getattr(leaf, "method", None) is not None  # method IS set
    # ...ineligible SOLELY because a method is set
    assert _leaf_eligibility(library_models.Book, leaf) is False


def _extra_only_shadow_filter(
    model: type[django_models.Model],
    field_cls: type[ModelField],
    extra_fn: Callable[[ModelField], dict[str, object]],
    meta_fields: object,
    name: str = "BookFilter",
) -> type[FilterSet]:
    """Build a FilterSet whose ``FILTER_DEFAULTS`` shadows ONE field class.

    The shared shape of these tests: an ordinary
    ``{**FilterSet.FILTER_DEFAULTS, field_cls: {...}}`` shallow copy that keeps the
    SAME upstream ``filter_class`` but supplies a consumer ``extra`` provider. The
    copy is taken from ``FilterSet.FILTER_DEFAULTS`` (django-filter's
    ``BaseFilterSet.FILTER_DEFAULTS``, inherited), so every untouched nested entry is
    carried by reference as the SAME (filter_class, provider) pair the ownership oracle
    NORMALIZES and compares by value against upstream's table (those classes stay
    ``framework_default``) while the one shadowed class supplies a NEW consumer ``extra``
    provider, so its normalized value diverges (it is
    ``override_generated``). Built via ``type(...)`` so the metaclass runs exactly as
    for a ``class`` statement.
    """
    # The display re-keys the table as django-filter fills it (reverse relations too).
    table: dict[type[ModelField], dict[str, object]] = {**FilterSet.FILTER_DEFAULTS}
    base_entry = table[field_cls]
    filter_defaults = {
        **FilterSet.FILTER_DEFAULTS,
        field_cls: {"filter_class": base_entry["filter_class"], "extra": extra_fn},
    }
    meta = type("Meta", (), {"model": model, "fields": meta_fields})
    return type(name, (FilterSet,), {"FILTER_DEFAULTS": filter_defaults, "Meta": meta})


def test_m2m_extra_only_shadow_is_consumer_owned() -> None:
    """Same base M2M class + a consumer ``extra`` (restricted queryset) is honored."""
    _register_relay_target(library_models.Genre)
    BookFilter = _extra_only_shadow_filter(
        library_models.Book,
        dj_models.ManyToManyField,
        lambda _f: {"queryset": library_models.Genre.objects.none()},
        {"genres": ["exact"]},
    )

    leaf = BookFilter.get_filters()["genres"]
    # The consumer's class survives -- NOT discarded for a package GlobalID.
    assert isinstance(leaf, django_filters.ModelMultipleChoiceFilter)
    assert not isinstance(leaf, GlobalIDMultipleChoiceFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    assert _eligibility(BookFilter, "genres") is None
    # OBSERVABLE: the consumer's restricted queryset survived generation (a GlobalID
    # replacement would have stripped it as a model-choice-only extra).
    assert _is_model_multiple_choice_field(leaf.field)
    assert leaf.field.queryset is not None
    assert leaf.field.queryset.query.is_empty()


def test_fk_extra_only_shadow_is_consumer_owned() -> None:
    """Same base FK class + a consumer ``extra`` (non-default to_field_name) is kept."""
    _register_relay_target(library_models.Shelf)
    BookFilter = _extra_only_shadow_filter(
        library_models.Book,
        dj_models.ForeignKey,
        lambda _f: {"queryset": library_models.Shelf.objects.all(), "to_field_name": "code"},
        {"shelf": ["exact"]},
    )

    leaf = BookFilter.get_filters()["shelf"]
    assert isinstance(leaf, django_filters.ModelChoiceFilter)
    assert not isinstance(leaf, GlobalIDFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    assert _eligibility(BookFilter, "shelf") is None
    # OBSERVABLE: the consumer's non-default to_field target survived.
    assert _is_model_choice_field(leaf.field)
    assert leaf.field.to_field_name == "code"


def test_extra_only_shadow_survives_related_filter_expansion() -> None:
    """An ``extra``-only shadow on a child survives ``RelatedFilter`` expansion."""
    _register_relay_target(library_models.Genre)
    ChildBookFilter = _extra_only_shadow_filter(
        library_models.Book,
        dj_models.ManyToManyField,
        lambda _f: {"queryset": library_models.Genre.objects.none()},
        {"genres": ["exact"]},
        name="ChildBookFilter",
    )

    class LoanParentFilter(FilterSet):
        book = RelatedFilter(ChildBookFilter, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    leaf = LoanParentFilter.get_filters()["book__genres"]
    assert isinstance(leaf, django_filters.ModelMultipleChoiceFilter)
    assert not isinstance(leaf, GlobalIDMultipleChoiceFilter)
    record = filter_generation_provenance(leaf)
    assert record == "override_generated"
    assert _eligibility(LoanParentFilter, "book__genres") is None
    assert _is_model_multiple_choice_field(leaf.field)
    assert leaf.field.queryset is not None
    assert leaf.field.queryset.query.is_empty()


def test_an_extra_only_relation_override_has_no_frozen_framework_candidate() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    _register_relay_target(library_models.Genre)
    BookFilter = _extra_only_shadow_filter(
        library_models.Book,
        dj_models.ManyToManyField,
        lambda _f: {"queryset": library_models.Genre._default_manager.all()},
        {"genres": ["exact"]},
    )
    BookFilter.get_filters()
    assert _eligibility(BookFilter, "genres") is None


def test_shallow_copy_untouched_entry_stays_framework_default() -> None:
    """Positive control: an untouched entry in a shallow-copied defaults map stays framework-owned.

    It is NOT falsely treated as consumer-owned. A ``{**base, M2M: {...}}`` shadow that changes
    ONLY the M2M entry reuses the SAME nested object for the untouched forward-FK
    entry, so the FK relation stays ``framework_default`` and is still converted to
    the package GlobalID primitive, while the changed M2M entry is
    ``override_generated`` and keeps the consumer class.
    """
    _register_relay_target(library_models.Genre)
    _register_relay_target(library_models.Shelf)
    BookFilter = _extra_only_shadow_filter(
        library_models.Book,
        dj_models.ManyToManyField,
        lambda _f: {"queryset": library_models.Genre.objects.none()},
        {"genres": ["exact"], "shelf": ["exact"]},
    )

    filters = BookFilter.get_filters()
    genres_field = library_models.Book._meta.get_field("genres")
    shelf_field = library_models.Book._meta.get_field("shelf")
    # The CHANGED M2M entry -> consumer-owned; class preserved.
    assert BookFilter._generation_origin_for_field(genres_field, "exact") == "override_generated"
    assert not isinstance(filters["genres"], GlobalIDMultipleChoiceFilter)
    # The UNTOUCHED FK entry (same object in the shallow copy) -> framework default;
    # still converted to the package GlobalID primitive.
    assert BookFilter._generation_origin_for_field(shelf_field, "exact") == "framework_default"
    assert isinstance(filters["shelf"], GlobalIDFilter)


def test_public_filter_defaults_is_deepcopyable() -> None:
    """``copy.deepcopy(FilterSet.FILTER_DEFAULTS)`` works and the copy is independent.

    The inherited table is a plain ``dict`` of plain ``dict`` entries (the ``extra``
    providers are functions, which ``deepcopy`` treats as atomic), so
    ``copy.deepcopy`` succeeds -- keeping django-filter's inherited customization seam,
    which a nested ``MappingProxyType`` would break on both the Python 3.10 floor and
    current Python. This is a pure ``deepcopy`` of plain dicts, so it is
    version-independent (passes identically on the 3.10 floor). A nested entry replaced
    in the copy does NOT mutate the inherited table, and another ``FilterSet`` on the same
    model is unaffected.
    """
    clone = copy.deepcopy(FilterSet.FILTER_DEFAULTS)
    assert isinstance(clone, dict)
    table: dict[type[ModelField], dict[str, object]] = {**FilterSet.FILTER_DEFAULTS}
    before = table[dj_models.CharField]["filter_class"]
    # Replace one nested entry in the COPY only.
    clone[dj_models.CharField] = {"filter_class": object}
    assert FilterSet.FILTER_DEFAULTS[dj_models.CharField]["filter_class"] is before

    # A separate FilterSet still generates the framework default for the same field.
    class PlainFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    assert PlainFilter.FILTER_DEFAULTS is UPSTREAM
    assert isinstance(PlainFilter.get_filters()["title"], CharFilter)


def test_a_consumer_ordering_override_keeps_override_provenance_and_no_eligibility() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    class ConsumerOrderingCharFilter(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            return qs.order_by("-title")

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}
            filter_overrides = {
                dj_models.TextField: {"filter_class": ConsumerOrderingCharFilter},
            }

    note_field = library_models.Loan._meta.get_field("note")
    assert BookFilter._generation_origin_for_field(note_field, "icontains") == "override_generated"
    BookFilter.get_filters()
    assert _eligibility(BookFilter, "loans__note__icontains") is None


def test_exclude_extra_override_refused_and_pristine_never_excludes() -> None:
    """An ``exclude=True`` ``extra`` provider is refused; pristine candidates never exclude.

    An ``extra`` provider that yields ``{"exclude": True}`` installed via
    ``Meta.filter_overrides`` diverges the normalized entry, so the leaf is
    ``override_generated`` and has eligibility ``None`` (the gate refuses it) even though
    the generated instance itself carries ``exclude=True``. On the PRISTINE framework
    path every generated candidate leaf carries ``exclude=False`` -- the standing
    invariant that generated candidates never carry ``exclude=True``.
    """

    def _override_extra(_f: object) -> dict[str, object]:
        return {"exclude": True}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}
            filter_overrides = {
                dj_models.TextField: {"filter_class": CharFilter, "extra": _override_extra},
            }

    note_field = library_models.Loan._meta.get_field("note")
    assert BookFilter._generation_origin_for_field(note_field, "icontains") != "framework_default"
    filters = BookFilter.get_filters()
    assert _eligibility(BookFilter, "loans__note__icontains") is None
    # The consumer asked for exclude; the instance carries it, but it is NOT a candidate.
    assert filters["loans__note__icontains"].exclude is True

    class PristineFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    pristine_filters = PristineFilter.get_filters()
    framework = {
        name for name in pristine_filters if _eligibility(PristineFilter, name) is not None
    }
    # No pristine framework leaf carries the consumer's ``exclude`` -- read off the
    # generated instances themselves, which is what django-filter executes.
    assert framework == {"loans__note__icontains"}
    assert pristine_filters["loans__note__icontains"].exclude is False


def test_pristine_defaults_produce_routable_candidate() -> None:
    """Positive control: a pristine framework to-many leaf is still ROUTABLE.

    Proves pristine package defaults still generate routable candidates, so the
    ownership fix is not merely closing routing everywhere.
    """

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["icontains"]}

    BookFilter.get_filters()
    assert _eligibility(BookFilter, "loans__note__icontains") is True
    assert "loans__note__icontains" in _snapshot(BookFilter).routed
    assert BookFilter.base_filters["loans__note__icontains"].exclude is False


@pytest.mark.django_db
def test_reverse_o2o_relation_generation_uses_upstream_reverse_o2o_provider() -> None:
    """Generating a reverse-O2O filter runs the table's ``OneToOneRel`` ``extra`` provider.

    ``Patron.card`` is the reverse of ``MembershipCard.patron`` (a ``OneToOneRel``), so
    django-filter selects its table's ``OneToOneRel`` entry and calls its ``extra``
    provider to build the choice queryset from the reverse relation (the rarest relation
    kind).
    The generated leaf is then the raw-pk ``RelationPkFilter`` (no ``DjangoType`` exposes
    ``MembershipCard`` here), which drops the model-choice ``queryset`` kwarg.
    """

    class PatronFilter(FilterSet):
        class Meta:
            model = library_models.Patron
            fields = {"card": ["exact"]}

    field = library_models.Patron._meta.get_field("card")
    lookup = object_result(BaseFilterSet.filter_for_lookup.__func__, PatronFilter, field, "exact")
    assert is_exact_pair(lookup)
    _, params = lookup
    assert is_object_dict(params)
    queryset = params["queryset"]
    assert isinstance(queryset, QuerySet)
    assert queryset.model is library_models.MembershipCard
    leaf = PatronFilter.get_filters()["card"]
    assert isinstance(leaf, RelationPkFilter)
    assert "queryset" not in leaf.extra


def test_replacement_shadow_does_not_contaminate_other_filtersets() -> None:
    """Cross-filterset isolation: A's replaced M2M entry cannot alter unmodified B.

    Filterset A legitimately REPLACES the M2M entry (a new dict with a restricted
    queryset) in a shadow copied from ``FilterSet.FILTER_DEFAULTS``; filterset B is an
    unmodified ``FilterSet`` on the SAME model. A keeps its own
    ``ModelMultipleChoiceFilter`` while B still generates the framework GlobalID for the
    relation, and the shared table's entry is unchanged -- proving the
    customization is confined to A. A ``{**FilterSet.FILTER_DEFAULTS, M2M: {...}}``
    shadow puts a NEW object at the M2M key and carries every other entry by reference,
    so A never mutates the shared table; ownership is decided by normalizing A's
    replaced entry and comparing it by value against upstream's.
    """
    _register_relay_target(library_models.Genre)

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Genre.objects.none()}

    class FiltersetA(FilterSet):
        FILTER_DEFAULTS = {
            **FilterSet.FILTER_DEFAULTS,
            dj_models.ManyToManyField: {
                "filter_class": django_filters.ModelMultipleChoiceFilter,
                "extra": _override_extra,
            },
        }

        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}

    class FiltersetB(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}

    a_leaf = FiltersetA.get_filters()["genres"]
    b_leaf = FiltersetB.get_filters()["genres"]
    # A keeps its own filter; B is untouched and still framework-converted.
    assert isinstance(a_leaf, django_filters.ModelMultipleChoiceFilter)
    assert not isinstance(a_leaf, GlobalIDMultipleChoiceFilter)
    assert isinstance(b_leaf, GlobalIDMultipleChoiceFilter)
    # The shared table's entry is unchanged -- no cross-filterset contamination.
    assert (
        UPSTREAM[dj_models.ManyToManyField]["filter_class"]
        is django_filters.ModelMultipleChoiceFilter
    )


def test_replacement_preserves_its_empty_queryset_and_required_form_metadata() -> None:
    """The replacement retains its exact class, unevaluated empty queryset and required form flag.

    Seeded allowed/refused choices are owned by
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """
    _register_relay_target(library_models.Genre)

    def _override_extra(_f: object) -> dict[str, object]:
        return {"queryset": library_models.Genre.objects.none(), "required": True}

    class BookFilter(FilterSet):
        FILTER_DEFAULTS = {
            **FilterSet.FILTER_DEFAULTS,
            dj_models.ManyToManyField: {
                "filter_class": django_filters.ModelMultipleChoiceFilter,
                "extra": _override_extra,
            },
        }

        class Meta:
            model = library_models.Book
            fields = {"genres": ["exact"]}

    genres_field = library_models.Book._meta.get_field("genres")
    assert BookFilter._generation_origin_for_field(genres_field, "exact") == "override_generated"
    leaf = BookFilter.get_filters()["genres"]
    assert isinstance(leaf, django_filters.ModelMultipleChoiceFilter)
    assert not isinstance(leaf, GlobalIDMultipleChoiceFilter)
    # The restricted queryset survived generation (a GlobalID replacement would have
    # stripped it as a model-choice-only extra), and the wire-shape ``required`` too.
    assert _is_model_multiple_choice_field(leaf.field)
    assert leaf.field.queryset is not None
    assert leaf.field.queryset.query.is_empty()
    assert leaf.field.required is True


class _ConsumerBooleanFilter(BooleanFilter):
    """A consumer's ``BooleanField`` override class."""


_CONSUMER_NULL_TEST_LABEL = "consumer null test"


def _consumer_null_test_extra(field: object) -> dict[str, object]:
    """A consumer ``BooleanField`` entry's ``extra`` provider: a label for every null test."""
    del field
    return {"label": _CONSUMER_NULL_TEST_LABEL}


@pytest.mark.parametrize(
    ("model", "field_name"),
    [
        (_link_models.LnkColumnChild, "parent"),
        (_link_models.LnkSlugObjectChild, "parent"),
        (_link_models.LnkOptionalPairChild, "parent"),
        (_link_models.LnkParent, "column_children"),
        (library_models.Shelf, "shelf_labels"),
        (library_models.Branch, "tags"),
    ],
    ids=[
        "one_column_fo_pk_target",
        "one_column_fo_non_pk_target",
        "nullable_two_column_fo",
        "reverse_one_column_fo",
        "reverse_two_column_fo",
        "generic_relation",
    ],
)
def test_relation_key_with_no_filter_defaults_entry_builds_the_boolean_null_test(
    model: type[django_models.Model],
    field_name: str,
) -> None:
    """A relation class the table does not name gets a ``ForeignKey``'s ``isnull`` leaf.

    django-filter returns ``(None, {})`` for a ``ForeignObject``, its reverse and a
    ``GenericRelation`` before its ``isnull`` branch, which failed the class with
    "unrecognized field type". The key's ``isnull`` is the framework ``BooleanFilter``
    beside the identity ``exact`` leaf.
    """
    probe = type(
        "NullTestProbe",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": model, "fields": {field_name: ["exact", "isnull"]}})},
    )

    leaf = probe.get_filters()[f"{field_name}__isnull"]

    assert type(leaf) is BooleanFilter
    record = filter_generation_provenance(leaf)
    assert record == "framework_default"
    assert isinstance(
        probe.get_filters()[field_name],
        (RelationPkFilter, RelationPkMultipleFilter),
    )


@pytest.mark.parametrize(
    ("model", "field_name"),
    [
        (library_models.Book, "shelf"),
        (library_models.ShelfLabel, "shelf"),
        (library_models.Shelf, "shelf_labels"),
        (library_models.Branch, "tags"),
    ],
    ids=[
        "foreign_key",
        "forward_foreign_object",
        "reverse_foreign_object",
        "generic_relation",
    ],
)
@pytest.mark.parametrize(
    (
        "overrides",
        "isnull_class",
        "isnull_origin",
        "isnull_label",
    ),
    [
        (
            {
                dj_models.BooleanField: {
                    "filter_class": _ConsumerBooleanFilter,
                    "extra": _consumer_null_test_extra,
                },
            },
            _ConsumerBooleanFilter,
            "override_generated",
            _CONSUMER_NULL_TEST_LABEL,
        ),
        (
            {dj_models.ForeignObject: {"filter_class": ModelChoiceFilter}},
            BooleanFilter,
            "framework_default",
            None,
        ),
    ],
    ids=["boolean_field_override", "foreign_object_override"],
)
def test_relation_key_isnull_follows_the_boolean_field_selection_like_a_foreign_key(
    *,
    model: type[django_models.Model],
    field_name: str,
    overrides: dict[type[object], dict[str, object]],
    isnull_class: type[Filter],
    isnull_origin: str,
    isnull_label: str | None,
) -> None:
    """Every relation key's ``isnull`` is owned as a ``ForeignKey``'s is.

    Upstream selects a relation null test off the ``BooleanField`` entry, so a
    consumer ``BooleanField`` override owns it on a ``ForeignObject``, its reverse
    and a ``GenericRelation`` exactly as on the ``ForeignKey`` control, its
    ``extra`` provider's parameters included, while an override of the relation
    class owns only ``exact`` and leaves ``isnull`` the framework ``BooleanFilter``.
    """
    probe = type(
        "OwnershipProbe",
        (FilterSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": model,
                    "fields": {field_name: ["isnull"]},
                    "filter_overrides": overrides,
                },
            ),
        },
    )

    leaf = probe.get_filters()[f"{field_name}__isnull"]

    assert type(leaf) is isnull_class
    assert (leaf.label == _CONSUMER_NULL_TEST_LABEL) is (isnull_label is not None), leaf.label
    record = filter_generation_provenance(leaf)
    assert record == isnull_origin


#: The inherited table without its ``BooleanField`` entry, the class a null test is selected off.
_FILTER_DEFAULTS_WITHOUT_BOOLEAN = {
    field_class: entry
    for field_class, entry in FilterSet.FILTER_DEFAULTS.items()
    if field_class is not dj_models.BooleanField
}


@pytest.mark.parametrize(
    ("model", "field_name"),
    [(library_models.ShelfLabel, "shelf"), (library_models.Branch, "tags")],
    ids=["forward_foreign_object", "generic_relation"],
)
def test_relation_key_isnull_without_a_boolean_field_entry_raises_as_unrecognized(
    model: type[django_models.Model],
    field_name: str,
) -> None:
    """A table with no ``BooleanField`` entry leaves the key unrecognized under ``RAISE``.

    The null test has no class to be selected off, so the key keeps upstream's
    unrecognized-field contract: the class statement fails with django-filter's
    assertion naming the relation class.
    """
    with pytest.raises(AssertionError, match=rf"resolved field '{field_name}'.*unrecognized"):
        type(
            "NoBooleanProbe",
            (FilterSet,),
            {
                "FILTER_DEFAULTS": _FILTER_DEFAULTS_WITHOUT_BOOLEAN,
                "Meta": type("Meta", (), {"model": model, "fields": {field_name: ["isnull"]}}),
            },
        )


@pytest.mark.parametrize(
    ("model", "field_name"),
    [(library_models.ShelfLabel, "shelf"), (library_models.Branch, "tags")],
    ids=["forward_foreign_object", "generic_relation"],
)
def test_relation_key_isnull_without_a_boolean_field_entry_is_dropped_under_ignore(
    model: type[django_models.Model],
    field_name: str,
) -> None:
    """Under ``IGNORE`` the same key is dropped and the rest of the set still builds."""
    probe = type(
        "NoBooleanIgnoreProbe",
        (FilterSet,),
        {
            "FILTER_DEFAULTS": _FILTER_DEFAULTS_WITHOUT_BOOLEAN,
            "Meta": type(
                "Meta",
                (),
                {
                    "model": model,
                    "fields": {"id": ["exact"], field_name: ["isnull"]},
                    "unknown_field_behavior": UnknownFieldBehavior.IGNORE,
                },
            ),
        },
    )

    assert set(probe.get_filters()) == {"id"}


def _attachment_isnull_meta(behavior: UnknownFieldBehavior) -> type:
    """``Meta`` declaring ``isnull`` on ``Item.attachment``, a ``FileField`` the table omits."""
    return type(
        "Meta",
        (),
        {
            "model": Item,
            "fields": {"name": ["exact"], "attachment": ["isnull"]},
            "unknown_field_behavior": behavior,
        },
    )


def test_unrecognized_non_relation_column_isnull_still_raises_under_raise() -> None:
    """Only a relation key gains a null test: a ``FileField``'s ``isnull`` stays unrecognized.

    ``Item.attachment`` has no ``FILTER_DEFAULTS`` entry, so django-filter returns
    ``(None, {})`` for every lookup on it, ``isnull`` included, and the class
    statement fails with its assertion.
    """
    meta = _attachment_isnull_meta(UnknownFieldBehavior.RAISE)

    with pytest.raises(AssertionError, match=r"'attachment'.*unrecognized field type FileField"):
        type("AttachmentNullProbe", (FilterSet,), {"Meta": meta})


def test_unrecognized_non_relation_column_isnull_is_still_dropped_under_ignore() -> None:
    """Under ``IGNORE`` the ``FileField`` ``isnull`` leaf is dropped, as upstream drops it."""
    probe = type(
        "AttachmentNullProbe",
        (FilterSet,),
        {"Meta": _attachment_isnull_meta(UnknownFieldBehavior.IGNORE)},
    )

    assert set(probe.get_filters()) == {"name"}


def test_override_shadowed_by_more_derived_default_stays_framework() -> None:
    """A ``filter_overrides`` entry shadowed by a more-derived default does NOT govern.

    ``MembershipCard.patron`` is a ``OneToOneField``; base ``FILTER_DEFAULTS`` has a
    ``OneToOneField`` entry nearer on the MRO than the ``ForeignKey`` override, so
    upstream selects the base default and the leaf is framework-generated (converted to
    the Relay GlobalID). Walking ``filter_overrides`` ALONE mis-classified this
    ``override_generated`` -- declining the conversion (a silent GlobalID -> ModelChoice
    wire-shape regression).
    """
    _register_relay_target(library_models.Patron)

    def _override_extra(_f: object) -> dict[str, object]:
        return {}

    class MembershipCardFilter(FilterSet):
        class Meta:
            model = library_models.MembershipCard
            fields = {"patron": ["exact"]}
            filter_overrides = {
                dj_models.ForeignKey: {"filter_class": CharFilter, "extra": _override_extra},
            }

    field = library_models.MembershipCard._meta.get_field("patron")
    assert MembershipCardFilter._generation_origin_for_field(field, "exact") == "framework_default"
    assert isinstance(MembershipCardFilter.get_filters()["patron"], GlobalIDFilter)


def test_override_that_actually_governs_is_consumer_owned() -> None:
    """Positive control: an override that WINS the merged walk stays consumer-owned.

    A ``filter_overrides`` entry keyed on the EXACT field class (``OneToOneField``)
    overwrites the base default in the merged map, so upstream selects it. The oracle
    agrees (``override_generated``) and the consumer's class is NOT converted.
    """
    _register_relay_target(library_models.Patron)

    def _override_extra(_f: object) -> dict[str, object]:
        return {}

    class MembershipCardFilter(FilterSet):
        class Meta:
            model = library_models.MembershipCard
            fields = {"patron": ["exact"]}
            filter_overrides = {
                dj_models.OneToOneField: {"filter_class": CharFilter, "extra": _override_extra},
            }

    field = library_models.MembershipCard._meta.get_field("patron")
    assert (
        MembershipCardFilter._generation_origin_for_field(field, "exact") == "override_generated"
    )
    leaf = MembershipCardFilter.get_filters()["patron"]
    assert isinstance(leaf, CharFilter)
    assert not isinstance(leaf, GlobalIDFilter)


def test_benign_base_override_does_not_block_to_many_routing() -> None:
    """A shadowed override must NOT drop a genuine framework to-many leaf from routing.

    ``Loan.note`` is a ``TextField`` with its own base ``FILTER_DEFAULTS`` entry; a
    ``filter_overrides`` keyed on the less-derived ``models.Field`` is shadowed by it,
    so upstream selects the framework default across the reverse ``loans`` (to-many)
    path. Walking ``filter_overrides`` ALONE mis-stamped the leaf ``override_generated``
    -- so it never became a candidate and never routed through the ``EXISTS`` adapter
    (a false-closed routing loss).
    """

    def _override_extra(_f: object) -> dict[str, object]:
        return {}

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"loans__note": ["exact"]}
            filter_overrides = {
                dj_models.Field: {"filter_class": CharFilter, "extra": _override_extra},
            }

    BookFilter.get_filters()
    assert _eligibility(BookFilter, "loans__note") is True


class _UnknownFamilyFilter(Filter):
    """A direct ``Filter`` subclass in NO registered family fails closed.

    Stands in for a novel filter class a future unbounded ``django-filter`` (or any
    path that places an unaudited class behind a framework origin) could introduce.
    Its ``.filter`` records that the OUTER invocation ran and returns the queryset
    unchanged, so a defence-in-depth test can prove the applicator took the fallback
    path rather than the correlated ``EXISTS`` adapter.
    """

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        self._outer_called = True
        return qs


def _genuine_dynamic_csv_class(lookup: str) -> type[Filter]:
    """Return a genuine django-filter dynamic ``in`` / ``range`` CSV class (a real product).

    ``FilterSet.filter_for_lookup`` on a plain scalar field returns django-filter's
    ``class ConcreteRangeFilter(BaseRangeFilter, <scalar>): pass`` and, for ``in``, an
    empty-body ``(MembershipInFilter, <django-filter's ConcreteInFilter>)`` wrapper, so
    this exercises the structural validator on a REAL product rather than a hand-built
    stand-in. A
    ``CharField`` (``in``) / ``FloatField`` (``range``) is used because those fields carry
    NO static package CSV class, so ``filter_for_lookup`` builds a dynamic one -- an
    ``IntegerField`` would instead return the STATIC package ``IntegerInFilter`` /
    ``IntegerRangeFilter`` (an exact registry key), not a dynamic class.
    """
    field: ModelField = dj_models.CharField() if lookup == "in" else dj_models.FloatField()
    dynamic_class, _params = FilterSet.filter_for_lookup(field, lookup)
    assert dynamic_class is not None
    return dynamic_class


@pytest.mark.parametrize(
    ("lookup", "first_base"),
    [
        pytest.param("in", MembershipInFilter, id="in"),
        pytest.param("range", BaseRangeFilter, id="range"),
    ],
)
def test_genuine_dynamic_concrete_in_and_range_resolve_to_sequence_profile(
    lookup: str,
    first_base: type[Filter],
) -> None:
    """A genuine dynamic CSV class keeps the sequence family."""
    concrete = _genuine_dynamic_csv_class(lookup)
    assert concrete not in _FILTER_FAMILY_REGISTRY
    assert concrete.__bases__[0] is first_base
    assert _is_audited_family(object.__new__(concrete)) is True


def test_genuine_dynamic_in_wrappers_inner_class_resolves_to_sequence_profile() -> None:
    """The ``in`` membership wrapper's inner django-filter class keeps the sequence family."""
    inner = _genuine_dynamic_csv_class("in").__bases__[1]
    assert inner.__bases__ == (BaseInFilter, CharFilter)
    assert issubclass(inner, Filter)
    assert _is_audited_family(object.__new__(inner)) is True


@pytest.mark.parametrize("shape", ["unaudited-inner", "audited-inner"])
def test_membership_wrapper_only_unwraps_an_audited_scalar(shape: str) -> None:
    """An unaudited inner scalar prevents sequence-family routing."""

    class UnauditedScalar(Filter):
        pass

    class UnauditedIn(BaseInFilter, UnauditedScalar):
        pass

    class GenuineIn(BaseInFilter, CharFilter):
        pass

    wrapped = {
        "unaudited-inner": membership_in_filter_class(UnauditedIn),
        "audited-inner": membership_in_filter_class(GenuineIn),
    }[shape]
    assert _is_audited_family(object.__new__(wrapped)) is (shape == "audited-inner")


def test_in_lookup_inherited_as_a_non_base_in_filter_fails_at_build() -> None:
    """An inherited non-``BaseInFilter`` ``in`` class never generates a filter that skips ``[]``.

    A cooperative ``BaseFilterSet`` mixin behind ``FilterSet`` returns the bare scalar
    class for ``in``; the package refuses it at build instead of generating a filter
    that would skip an explicit ``[]``.
    """

    class _ScalarInDefaults(BaseFilterSet):
        @classmethod
        @override
        def filter_for_lookup(
            cls,
            field: ModelField,
            lookup_type: str,
        ) -> tuple[type[CharFilter], dict[str, object]]:
            return CharFilter, {}

    # basedpyright: ``FilterSet`` narrows ``filter_for_field`` / ``filter_for_lookup`` /
    # ``get_fields`` / ``FILTER_DEFAULTS`` against the stubs, which the plain mixin keeps; the
    # clash is the shape under test. The mixin defines no ``__init__``, so ``FilterSet``'s
    # cooperative one runs ``BaseFilterSet``'s
    class _ScalarInFilterSet(FilterSet, _ScalarInDefaults):  # pyright: ignore[reportIncompatibleMethodOverride, reportIncompatibleVariableOverride, reportUnsafeMultipleInheritance]
        pass

    with pytest.raises(
        ConfigurationError,
        match="inherited filter_for_lookup returned 'CharFilter' for the 'in' lookup on 'code'",
    ):
        _ScalarInFilterSet.filter_for_lookup(django_models.CharField(name="code"), "in")


def test_integer_in_resolves_by_exact_type_and_bare_base_in_is_unregistered() -> None:
    """``IntegerInFilter`` is an exact member; the bare ``BaseInFilter`` base is not.

    ``BaseInFilter`` / ``BaseRangeFilter`` are not registry members (the structural
    validator does their MRO-walk job), so a bare ``BaseInFilter`` instance is no audited
    family -- only the STATIC package ``IntegerInFilter`` (an exact member) still routes.
    """
    assert IntegerInFilter in _FILTER_FAMILY_REGISTRY
    assert BaseInFilter not in _FILTER_FAMILY_REGISTRY
    assert BaseRangeFilter not in _FILTER_FAMILY_REGISTRY
    assert _is_audited_family(object.__new__(IntegerInFilter))
    assert not _is_audited_family(object.__new__(BaseInFilter))
    assert not _is_audited_family(object.__new__(BaseRangeFilter))


@pytest.mark.parametrize(
    "base_cls",
    [CharFilter, ModelMultipleChoiceFilter, BaseInFilter],
    ids=["CharFilter", "ModelMultipleChoiceFilter", "BaseInFilter"],
)
def test_unregistered_subclass_of_registered_category_fails_closed(base_cls: type[Filter]) -> None:
    """An unaudited subclass of EACH broad registered category is no audited family.

    The dangerous case: a subclass of a registered base (with an overridden
    ``.filter`` and added state) is NOT accepted through its ancestor. Exact match misses
    (it is not a registry key) and the structural validator refuses it (a single-base
    subclass is not the ``(BaseInFilter|BaseRangeFilter, <scalar>)`` 2-tuple shape).
    """

    class _UnauditedSubclass(base_cls):
        extra_state = True

        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            return qs

    assert not _is_audited_family(object.__new__(_UnauditedSubclass))


@pytest.mark.parametrize("shape", ["unaudited-scalar", "non-csv-first-base"])
def test_dynamic_csv_shape_off_the_audited_bases_fails_closed(shape: str) -> None:
    """A dynamic-CSV-shaped class whose bases are not ``(CSV base, audited scalar)`` fails closed."""

    class _UnauditedScalar(Filter):
        pass

    class _InUnauditedScalar(BaseInFilter, _UnauditedScalar):
        pass

    variants = {
        "unaudited-scalar": _InUnauditedScalar,
        "non-csv-first-base": type("_TwoBaseFirstNotCsv", (CharFilter, BooleanFilter), {}),
    }
    assert not _is_audited_family(object.__new__(variants[shape]))


# Sorted by a stable key: the registry is a frozenset of classes, whose iteration
# order follows object addresses and differs between xdist worker processes.
_REGISTRY_FAMILIES = sorted(
    _FILTER_FAMILY_REGISTRY,
    key=lambda cls: (cls.__module__, cls.__qualname__),
)


@pytest.mark.parametrize(
    "family_cls",
    _REGISTRY_FAMILIES,
    ids=[cls.__name__ for cls in _REGISTRY_FAMILIES],
)
def test_registry_is_a_closed_exact_allowlist(family_cls: type[Filter]) -> None:
    """An audited family's identity is accepted, while an arbitrary subclass is refused."""
    assert _is_audited_family(object.__new__(family_cls))
    generated_subclass = type(f"Sub_{family_cls.__name__}", (family_cls,), {})
    assert not _is_audited_family(object.__new__(generated_subclass))


def test_bare_filter_base_is_not_a_registered_family() -> None:
    """The universal ``Filter`` base is no audited family (not a catch-all member)."""
    assert Filter not in _FILTER_FAMILY_REGISTRY
    assert not _is_audited_family(object.__new__(Filter))


def test_unknown_family_leaf_is_ineligible_on_framework_many_side_path() -> None:
    """An unknown family behind a framework origin on a many-side path fails CLOSED.

    Mirrors the ``_leaf_eligibility`` provenance tests: a synthetic filter with
    a stamped framework-generated provenance and a genuine to-many ``field_name``
    ("genres" is an M2M on ``Book``) DOES get an eligibility answer and DOES cross a
    many-side hop, yet is INELIGIBLE because its class resolves to no registered
    family. Without the family gate this leaf would be routable before its runtime
    reads were audited.
    """
    leaf = _UnknownFamilyFilter(field_name="genres")
    setattr(leaf, _GENERATION_PROVENANCE_ATTR, "framework_default")
    assert not _is_audited_family(leaf)
    assert classify_path(library_models.Book, "genres").first_many_index is not None
    assert getattr(leaf, "method", None) is None  # not disqualified by a method
    # ...ineligible SOLELY because the family is unknown
    assert _leaf_eligibility(library_models.Book, leaf) is False


@pytest.mark.parametrize(
    ("raw_version", "audited"),
    [
        ("25.2", True),  # the audited lower edge, included
        ("25.1", False),  # below the lower edge
        ("26.9.9", True),  # below the upper edge
        ("27.0", False),  # the upper edge, excluded
        ("27", False),  # a bare major at the upper edge
        ("26.1.dev0", True),  # a development release compares as its numeric prefix
        ("junk", False),  # no numeric component: fails closed
        ("", False),  # empty: fails closed
    ],
)
def test_release_is_audited_range_edges(raw_version: str, *, audited: bool) -> None:
    """The audited range includes its lower edge, excludes its upper one and fails closed."""
    assert _AUDITED_DJANGO_FILTER_RANGE == ((25, 2), (27,)), "update this test with the range"
    assert _release_is_audited(raw_version) is audited


def test_installed_django_filter_is_inside_the_audited_range() -> None:
    """CI tripwire: the INSTALLED django-filter must be inside the audited range.

    Deliberately couples the lock to the audit. When the dependency moves to a family
    outside ``_AUDITED_DJANGO_FILTER_RANGE`` this fails, forcing the SQL-shape and
    semantic-parity suite to be run against the new release and the range widened
    on purpose -- rather than silently optimizing on unreviewed upstream behavior. (The
    package still INSTALLS and filters correctly on such a release; only the
    optimization is declined, so this failure is an audit prompt, not a breakage.)
    """
    assert _DJANGO_FILTER_OPTIMIZER_AUDITED is True, (
        f"django-filter {django_filters.__version__} is outside the audited optimizer "
        f"range {_AUDITED_DJANGO_FILTER_RANGE}; re-audit, then widen the range."
    )


def test_audited_release_changes_only_the_frozen_candidate_routability() -> None:
    """Only Python query metadata and construction callbacks remain here.

    Observable SQL and rowsets belong to the native HTTP module
    ``examples/fakeshop/test_query/test_filter_querysets_api.py``.
    """

    def candidate(*, audited: bool) -> tuple[bool | None, bool]:
        with mock.patch.object(sets_module, "_DJANGO_FILTER_OPTIMIZER_AUDITED", audited):

            class GateBookFilter(FilterSet):
                class Meta:
                    model = library_models.Book
                    fields = {"genres__name": ["icontains"]}

            GateBookFilter.get_filters()
            name = "genres__name__icontains"
            return _eligibility(GateBookFilter, name), name in _snapshot(GateBookFilter).routed

    assert candidate(audited=True) == (True, True)
    assert candidate(audited=False) == (True, False)


def _patron_child_with_method_string() -> type[FilterSet]:
    class Child(FilterSet):
        email = CharFilter(field_name="email", method="filter_email")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

        def filter_email(
            self,
            queryset: QuerySet[library_models.Patron],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Patron]:
            return queryset.filter(email=value)

    return Child


def _patron_child_with_method_callable() -> type[FilterSet]:
    def _filter_by_name(
        queryset: QuerySet[library_models.Patron],
        name: str,
        value: object,
    ) -> QuerySet[library_models.Patron]:
        return queryset.filter(**{name: value})

    class Child(FilterSet):
        email = CharFilter(field_name="email", method=_filter_by_name)

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

    return Child


def _patron_child_with_init_override() -> type[FilterSet]:
    class Child(FilterSet):
        email = CharFilter(field_name="email")
        loans = RelatedFilter(LoanFilter, field_name="loans")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    return Child


def _patron_child_plain() -> type[FilterSet]:
    class Child(FilterSet):
        email = CharFilter(field_name="email")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

    return Child


class _OwnFilterCharFilter(CharFilter):
    """A ``CharFilter`` whose ``__init__`` stores a ``filter`` of its own on the instance.

    The bound method reads the object it was bound to, never a shallow copy of
    it with a rebound ``field_name``; it applies the filter's own lookup and
    ``exclude``.
    """

    def __init__(
        self,
        field_name: str,
        *,
        lookup_expr: str = "exact",
        exclude: bool = False,
    ) -> None:
        super().__init__(field_name=field_name, lookup_expr=lookup_expr, exclude=exclude)
        self.filter = self._own_filter

    def _own_filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return CharFilter.filter(self, qs, value)


class _OwnFilterBooleanFilter(BooleanFilter):
    """A ``BooleanFilter`` whose ``__init__`` stores a ``filter`` of its own on the instance."""

    def __init__(self, field_name: str, *, lookup_expr: str = "exact") -> None:
        super().__init__(field_name=field_name, lookup_expr=lookup_expr)
        self.filter = self._own_filter

    def _own_filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return BooleanFilter.filter(self, qs, value)


class _ClassFilterCharFilter(CharFilter):
    """A ``CharFilter`` overriding ``filter`` on its class: behavior of the filter object itself."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value)


def _patron_child_with_own_filter() -> type[FilterSet]:
    class Child(FilterSet):
        email = _OwnFilterCharFilter("email")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

    return Child


def _patron_child_with_class_filter() -> type[FilterSet]:
    class Child(FilterSet):
        email = _ClassFilterCharFilter(field_name="email")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["icontains"]}

    return Child


class _OwnerBoundCase(NamedTuple):
    """One child filter set shape, the leaf expanded under ``patron``, and the verdict."""

    build_child: Callable[[], type[FilterSet]]
    leaf: str
    projected: bool


_OWNER_BOUND_CASES = {
    "method_string": _OwnerBoundCase(_patron_child_with_method_string, "email", projected=True),
    "method_callable": _OwnerBoundCase(
        _patron_child_with_method_callable,
        "email",
        projected=True,
    ),
    "init_override_generated": _OwnerBoundCase(
        _patron_child_with_init_override,
        "name__icontains",
        projected=True,
    ),
    "init_override_declared": _OwnerBoundCase(
        _patron_child_with_init_override,
        "email",
        projected=True,
    ),
    "init_override_related_branch": _OwnerBoundCase(
        _patron_child_with_init_override,
        "loans",
        projected=False,
    ),
    "own_filter": _OwnerBoundCase(_patron_child_with_own_filter, "email", projected=True),
    "class_filter": _OwnerBoundCase(_patron_child_with_class_filter, "email", projected=False),
    "declared_plain": _OwnerBoundCase(_patron_child_plain, "email", projected=False),
    "generated_plain": _OwnerBoundCase(_patron_child_plain, "name__icontains", projected=False),
}


def _patron_parent(child: type[FilterSet]) -> type[FilterSet]:
    """A ``Loan`` set declaring ``patron`` over ``child`` and nothing else."""

    class Parent(FilterSet):
        patron = RelatedFilter(child, field_name="patron")

        class Meta:
            model = library_models.Loan
            fields = []

    return Parent


@pytest.mark.parametrize("label", list(_OWNER_BOUND_CASES))
def test_expand_related_filter_projects_owner_bound_children_only(label: str) -> None:
    """A child leaf is projected iff its behavior belongs to the child filter set.

    A ``method=`` (string or callable), any other ``filter`` the child filter
    holds on its instance, and every leaf of a child overriding ``__init__`` are
    projected; a plain declared or generated leaf, and one overriding ``filter``
    on its class, is a rebound copy; a child ``RelatedFilter`` is a branch,
    never a flat leaf, so it is copied as is even under an ``__init__``
    override. Either way the copy keeps the child filter's class and carries
    the rebound ORM path.
    """
    case = _OWNER_BOUND_CASES[label]
    child = case.build_child()
    child_filter = child.get_filters()[case.leaf]
    copy = _patron_parent(child).get_filters()[f"patron__{case.leaf}"]
    assert isinstance(copy, ProjectedChildFilter) is case.projected
    assert isinstance(copy, type(child_filter))
    assert copy.field_name == f"patron__{child_filter.field_name}"


@pytest.mark.parametrize(
    "label",
    [label for label, case in _OWNER_BOUND_CASES.items() if case.projected],
)
def test_a_projected_owner_bound_child_leaf_carries_its_child_projection(label: str) -> None:
    """A projected copy names its child set, leaf and branch, and holds no ``filter`` shadow.

    The per-instance ``filter`` shadow (a ``method=``'s ``FilterMethod``, a consumer's own
    callable) is the child's; the projection's own ``filter`` runs on the parent.
    """
    case = _OWNER_BOUND_CASES[label]
    child = case.build_child()
    projected = _patron_parent(child).get_filters()[f"patron__{case.leaf}"]
    assert isinstance(projected, ProjectedChildFilter)
    assert projected._projection == ChildProjection(child, case.leaf, "patron")
    assert "filter" not in vars(projected)


def test_customizes_instances_is_the_init_seam() -> None:
    """``_customizes_instances`` is the ``__init__`` half of ``_is_generation_capable``."""
    plain = _patron_child_plain()
    customized = _patron_child_with_init_override()
    assert plain._customizes_instances() is False
    assert plain._is_generation_capable() is True
    assert customized._customizes_instances() is True
    assert customized._is_generation_capable() is False


def test_projected_field_identity_belongs_to_its_child_but_templates_are_fresh() -> None:
    """A bound projected field is its child instance's, while every template read returns a fresh field.

    Validation answers are owned by
    ``examples/fakeshop/test_query/test_library_api.py::test_library_flat_expanded_declared_filter_keeps_its_own_validation_over_http``.
    """
    LoanFilter.get_filters()
    bound = LoanFilter(
        data={"patron__email_must_have_at_sign": "no-at"},
        queryset=library_models.Loan.objects.all(),
        request=HttpRequest(),
    )
    leaf = bound.filters["patron__email_must_have_at_sign"]
    assert isinstance(leaf, ProjectedChildFilter)
    child = leaf._child()
    assert leaf.field is child.filters["email_must_have_at_sign"].field
    template = LoanFilter.base_filters["patron__email_must_have_at_sign"]
    assert isinstance(template, ProjectedChildFilter)
    assert template.field is not template.field
    assert "parent" not in vars(template)


def test_a_twice_projected_leaf_keeps_its_child_projection_metadata() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_projected_owned_filters_api.py``.
    """
    patron_child = _patron_child_with_method_string()

    class LoanChild(FilterSet):
        patron = RelatedFilter(patron_child, field_name="patron")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class BookParent(FilterSet):
        loans = RelatedFilter(LoanChild, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = []

    _register_plain_types(library_models.Loan, library_models.Patron)
    leaf = BookParent.get_filters()["loans__patron__email"]
    assert isinstance(leaf, ProjectedChildFilter)
    assert leaf._projection == ChildProjection(LoanChild, "patron__email", "loans")
    assert leaf.field_name == "loans__patron__email"


def test_a_projection_child_binds_its_own_deferred_copy_to_its_own_instance() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_projected_owned_filters_api.py``.
    """
    patron_child = _patron_child_with_method_string()

    class LoanChild(FilterSet):
        patron = RelatedFilter(patron_child, field_name="patron")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class BookParent(FilterSet):
        loans = RelatedFilter(LoanChild, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = []

    _register_plain_types(library_models.Loan, library_models.Patron)
    BookParent.get_filters()
    assert "patron__email" in _snapshot(LoanChild).deferred_copies

    instance = BookParent(
        data={"loans__patron__email": "p1@x"},
        queryset=library_models.Book.objects.all(),
        request=HttpRequest(),
    )

    _ = instance.qs
    children = instance._projection_children
    assert children is not None
    loan_children = [child for child in children.values() if isinstance(child, LoanChild)]
    assert len(loan_children) == 1
    child = loan_children[0]
    leaf = instance.filters["loans__patron__email"]
    assert isinstance(leaf, ProjectedChildFilter)
    assert leaf._child() is child
    copied = child._copied_filters
    assert list(copied) == ["note", "patron", "patron__email"]
    assert copied["patron__email"] is not LoanChild.base_filters["patron__email"]
    assert vars(copied["patron__email"])["parent"] is child


def test_projected_leaf_gets_no_eligibility_answer() -> None:
    """A projected generated many-side leaf has eligibility ``None``.

    Its class is the projected subclass, which no audited family names, and it is
    a ``RelatedFilter`` expansion, so its eligibility is ``None``.
    """

    class LoanChild(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"note": ["icontains"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    class BookParent(FilterSet):
        loans = RelatedFilter(LoanChild, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    leaf = BookParent.get_filters()["loans__note__icontains"]
    assert isinstance(leaf, ProjectedChildFilter)
    assert not _is_audited_family(leaf)
    assert _provenance(leaf) == "framework_default"
    snapshot = BookParent._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BookParent, "loans__note__icontains") is None


def test_projected_leaf_child_runs_on_the_parents_database_with_its_request() -> None:
    """One child instance per declared hop, built on first use, on the parent's alias.

    Every projected leaf of one parent instance expanded from the same ``RelatedFilter``
    runs in the same child instance, which seeds the child model's rows on the
    parent queryset's alias and carries the parent's request; another parent
    instance builds its own.
    """
    LoanFilter.get_filters()
    request = HttpRequest()
    parent = LoanFilter(
        data={},
        queryset=library_models.Loan.objects.using("shard_b"),
        request=request,
    )
    assert parent._projection_children is None
    leaf = parent.filters["patron__email_must_have_at_sign"]
    sibling = parent.filters["patron__name__icontains"]
    assert isinstance(leaf, ProjectedChildFilter)
    assert isinstance(sibling, ProjectedChildFilter)
    child = leaf._child()
    assert isinstance(child, PatronFilter)
    assert child.queryset is not None
    assert child.queryset.db == "shard_b"
    assert child.queryset.model is library_models.Patron
    assert child.request is request
    assert sibling._child() is child
    assert parent._projection_children is not None
    assert list(parent._projection_children.values()) == [child]
    other = LoanFilter(data={}, queryset=library_models.Loan.objects.all(), request=request)
    other_leaf = other.filters["patron__email_must_have_at_sign"]
    assert isinstance(other_leaf, ProjectedChildFilter)
    assert other_leaf._child() is not child


def test_a_projected_leaf_copy_keeps_its_projected_class_and_projection() -> None:
    """A projected template survives ``deepcopy`` as the same class, still running its child filter."""
    template = LoanFilter.get_filters()["patron__email_must_have_at_sign"]
    assert isinstance(template, ProjectedChildFilter)
    restored = copy.deepcopy(template)
    assert type(restored) is type(template)
    assert restored._projection == template._projection
    assert restored.method == "filter_email_must_have_at_sign"
    assert "filter" not in vars(restored)


def test_flat_expanded_declared_child_fires_the_gates_its_nested_twin_fires() -> None:
    """``shelf__home_branch`` reaches the child's ``check_home_branch_permission`` flat as nested."""
    fired: list[str] = []

    class ChildShelfFilter(FilterSet):
        home_branch = ModelChoiceFilter(
            field_name="branch",
            queryset=library_models.Branch.objects.all(),
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def check_home_branch_permission(self, _request: object) -> None:
            fired.append("child.home_branch")

        def check_branch_permission(self, _request: object) -> None:
            fired.append("child.branch")

    class ParentBookFilter(FilterSet):
        shelf = RelatedFilter(ChildShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = []

        def check_shelf_permission(self, _request: object) -> None:
            fired.append("parent.shelf")

        def check_shelf_home_branch_permission(self, _request: object) -> None:
            fired.append("parent.shelf_home_branch")

        def check_shelf_branch_permission(self, _request: object) -> None:
            fired.append("parent.shelf_branch")

    ParentBookFilter.get_filters()
    ParentBookFilter._run_permission_checks({"shelf__home_branch": 1}, HttpRequest())
    assert sorted(fired) == ["child.home_branch", "parent.shelf", "parent.shelf_home_branch"]
    fired.clear()
    ParentBookFilter._run_permission_checks({"shelf": {"home_branch": 1}}, HttpRequest())
    assert sorted(fired) == ["child.home_branch", "parent.shelf"]


def _shelf_and_branch_filters(
    shelf_type_get_queryset: Callable[..., object] | None = None,
) -> type[FilterSet]:
    """``BranchFilter.shelves -> ShelfFilter`` plus a ``ShelfType`` whose ``get_queryset`` is given.

    ``ShelfFilter.code_is`` is a ``method=`` filter, so ``shelves__code_is`` is a
    ``ProjectedChildFilter``; ``shelves__code`` / ``shelves__topic`` and the range
    ``shelves__code_span`` are plain expansions. ``shelf_type_get_queryset`` of
    ``None`` registers no ``ShelfType``.
    """
    if shelf_type_get_queryset is not None:
        type(
            "ShelfType",
            (DjangoType,),
            {
                "Meta": type("Meta", (), {"model": library_models.Shelf}),
                "get_queryset": classmethod(shelf_type_get_queryset),
            },
        )

    class ShelfFilter(FilterSet):
        code_is = CharFilter(field_name="code", method="filter_code_is")
        code_span = RangeFilter(field_name="code", lookup_expr="range")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

        def filter_code_is(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Shelf]:
            return queryset.filter(code=value)

    BranchFilter = _branch_filter(ShelfFilter)

    BranchFilter.get_filters()
    return BranchFilter


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("filter_input", "derivations", "_names"),
    [
        ({"name": "beta"}, {"sync": 0, "async": 0}, ["beta"]),
        ({"shelves__code": ""}, {"sync": 1, "async": 1}, ["alpha", "beta"]),
        ({"shelves__code_is": ""}, {"sync": 1, "async": 1}, ["alpha", "beta"]),
        ({"shelves__code": "match"}, {"sync": 1, "async": 1}, ["alpha"]),
        (
            {"shelves__code": "match", "shelves__topic": "open", "shelves__code_is": "match"},
            {"sync": 1, "async": 1},
            ["alpha"],
        ),
        (
            {"or_": [{"shelves__code": "match"}, {"shelves__topic": "open"}]},
            {"sync": 1, "async": 1},
            ["alpha"],
        ),
        (
            {"shelves__code_span": {"start": None, "end": None}},
            {"sync": 0, "async": 0},
            ["alpha", "beta"],
        ),
        ({"shelves__code_span": dict[str, object]()}, {"sync": 0, "async": 0}, ["alpha", "beta"]),
        (
            {"or_": [{"shelves__code_span": {"start": None, "end": None}}]},
            {"sync": 0, "async": 0},
            ["alpha", "beta"],
        ),
        (
            {"or_": [{"shelves__code_span": dict[str, object]()}]},
            {"sync": 0, "async": 0},
            ["alpha", "beta"],
        ),
        ({"shelves__code_span": {"start": "a", "end": None}}, {"sync": 1, "async": 1}, ["alpha"]),
    ],
    ids=[
        "no-relation-leaf",
        "empty-expanded",
        "empty-projected",
        "one-leaf",
        "three-leaves-one-hop",
        "two-or-arms-one-hop",
        "range-both-bounds-null",
        "range-no-bounds",
        "range-both-bounds-null-in-or-arm",
        "range-no-bounds-in-or-arm",
        "range-one-bound",
    ],
)
def test_flat_hop_hook_counts_and_info_identity_match_the_named_leaves(
    filter_input: dict[str, object],
    derivations: dict[str, int],
    _names: list[str],
    mode: str,
) -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    branch_filter = _shelf_and_branch_filters(_visible_shelves)
    info = _make_info()
    base = library_models.Branch.objects.order_by("name")

    if mode == "sync":
        _ = branch_filter.apply_sync(filter_input, base, info)
    else:
        _ = asyncio.run(branch_filter.apply_async(filter_input, base, info))
    assert len(calls) == derivations[mode]
    assert all(seen is info for seen in calls)


def _seed_open_and_secret_match_shelves() -> None:
    """``alpha`` owns an open ``match`` shelf, ``beta`` a secret one."""
    alpha = library_models.Branch.objects.create(name="alpha")
    library_models.Shelf.objects.create(branch=alpha, code="match", topic="open")
    beta = library_models.Branch.objects.create(name="beta")
    library_models.Shelf.objects.create(branch=beta, code="match", topic="secret")


def _counting_branch_filters(calls: list[str]) -> type[FilterSet]:
    """``BranchCounter.shelves -> ShelfCounter``, whose filter bodies record each run in ``calls``.

    ``code_is``, ``code_among`` (``in``) and ``code_span`` (a range) are ``method=``
    filters, so their flat spellings are owner-bound ``ProjectedChildFilter``
    copies; ``topic_seen`` is a ``CharFilter`` subclass whose class-level
    ``filter`` records its run and value, so ``shelves__topic_seen`` is a plain
    walked copy; a nested ``shelves`` branch runs it with the empty value too, as
    django-filter runs every filter of a set it builds.
    ``ShelfCounter.books`` holds ``BookCounter.title_is`` flat as
    ``books__title_is`` (a projected copy) for a nested ``shelves`` branch to carry.
    """
    _register_plain_types(library_models.Shelf, library_models.Book)

    class TopicSeen(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            calls.append(f"topic_seen={value}")
            return super().filter(qs, value)

    class BookCounter(FilterSet):
        title_is = CharFilter(field_name="title", method="filter_title_is")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        def filter_title_is(
            self,
            queryset: QuerySet[library_models.Book],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Book]:
            calls.append("title_is")
            return queryset.filter(title=value)

    class ShelfCounter(FilterSet):
        books = RelatedFilter(BookCounter, field_name="books")
        code_is = CharFilter(field_name="code", method="filter_code_is")
        code_among = ListFilter(field_name="code", lookup_expr="in", method="filter_code_among")
        code_span = RangeFilter(field_name="code", lookup_expr="range", method="filter_code_span")
        topic_seen = TopicSeen(field_name="topic")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def filter_code_is(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Shelf]:
            calls.append("code_is")
            return queryset.filter(code=value)

        def filter_code_among(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Shelf]:
            calls.append("code_among")
            return queryset.filter(code__in=require(value, is_list_or_tuple))

        def filter_code_span(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Shelf]:
            calls.append("code_span")
            return queryset.filter(code__range=tuple(require(value, is_list_or_tuple)))

    class BranchCounter(FilterSet):
        shelves = RelatedFilter(ShelfCounter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    BranchCounter.get_filters()
    return BranchCounter


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("filter_input", "runs", "_names"),
    [
        ({"shelves__code_is": "match"}, ["code_is"], ["alpha"]),
        ({"shelves__topic_seen": "open"}, ["topic_seen=open"], ["alpha"]),
        (
            {"shelves__code_is": "match", "shelves__topic_seen": "open"},
            ["code_is", "topic_seen=open"],
            ["alpha"],
        ),
        (
            {"shelves__code_is": "match", "shelves": {"some": {"code_is": "match"}}},
            ["code_is", "code_is", "topic_seen="],
            ["alpha"],
        ),
        ({"not_": {"shelves__code_is": "match"}}, ["code_is"], ["beta"]),
        ({"and_": [{"or_": [{"shelves__topic_seen": "open"}]}]}, ["topic_seen=open"], ["alpha"]),
        ({"shelves__code_among": ["match"]}, ["code_among"], ["alpha"]),
        ({"shelves__code_span": {"start": "m", "end": "n"}}, ["code_span"], ["alpha"]),
        ({"shelves": {"some": {"books__title_is": "x"}}}, ["title_is", "topic_seen="], ["alpha"]),
        ({"shelves__code_is": ""}, [], ["alpha", "beta"]),
        ({"shelves__topic_seen": ""}, ["topic_seen="], ["alpha", "beta"]),
        ({"name": "alpha"}, [], ["alpha"]),
    ],
    ids=[
        "projected",
        "plain-copy",
        "two-leaves-one-relation",
        "flat-beside-nested",
        "in-not-arm",
        "in-and-or-arms",
        "in-value",
        "range-value",
        "nested-branch-holding-a-projected-copy",
        "empty-projected",
        "empty-plain-copy",
        "omitted",
    ],
)
def test_flat_leaf_callback_counts_match_the_supplied_values(
    filter_input: dict[str, object],
    runs: list[str],
    _names: list[str],
    mode: str,
) -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[str] = []
    branch_filter = _counting_branch_filters(calls)
    info = _make_info()
    base = library_models.Branch.objects.order_by("name")

    if mode == "sync":
        _ = branch_filter.apply_sync(filter_input, base, info)
    else:
        _ = asyncio.run(branch_filter.apply_async(filter_input, base, info))
    assert sorted(calls) == runs


def _counting_patron_chain(calls: list[str]) -> type[FilterSet]:
    """``BranchTop`` reaches ``PatronCounter`` through ``shelves``, ``books``, ``loans`` and ``patron``.

    ``PatronCounter.fines_span`` is a ``method=`` range, so
    ``shelves__books__loans__patron__fines_span`` is a projected copy four hops deep
    (every set between expands the child's projected copy as one of its own).
    """
    _register_plain_types(
        library_models.Shelf,
        library_models.Book,
        library_models.Loan,
        library_models.Patron,
    )

    class PatronCounter(FilterSet):
        fines_span = RangeFilter(
            field_name="lifetime_fines_cents",
            lookup_expr="range",
            method="filter_fines_span",
        )

        class Meta:
            model = library_models.Patron
            fields = {"name": ["exact"]}

        def filter_fines_span(
            self,
            queryset: QuerySet[library_models.Patron],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.Patron]:
            calls.append("fines_span")
            bounds = tuple(require(value, is_list_or_tuple))
            return queryset.filter(lifetime_fines_cents__range=bounds)

    class LoanMid(FilterSet):
        patron = RelatedFilter(PatronCounter, field_name="patron")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class BookMid(FilterSet):
        loans = RelatedFilter(LoanMid, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class ShelfMid(FilterSet):
        books = RelatedFilter(BookMid, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class BranchTop(FilterSet):
        shelves = RelatedFilter(ShelfMid, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    BranchTop.get_filters()
    return BranchTop


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("filter_input", "_names"),
    [
        ({"shelves__books__loans__patron__fines_span": {"start": 5, "end": 9}}, ["alpha"]),
        (
            {
                "shelves": {
                    "some": {
                        "books": {
                            "some": {
                                "loans": {
                                    "some": {"patron": {"fines_span": {"start": 5, "end": 9}}},
                                },
                            },
                        },
                    },
                },
            },
            ["alpha"],
        ),
    ],
    ids=["flat", "nested"],
)
def test_four_hop_projected_range_callback_runs_once(
    filter_input: dict[str, object],
    _names: list[str],
    mode: str,
) -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[str] = []
    branch_filter = _counting_patron_chain(calls)
    info = _make_info()
    base = library_models.Branch.objects.order_by("name")

    if mode == "sync":
        _ = branch_filter.apply_sync(filter_input, base, info)
    else:
        _ = asyncio.run(branch_filter.apply_async(filter_input, base, info))
    assert calls == ["fines_span"]


@pytest.mark.parametrize("projected", [True, False], ids=["projected", "plain-copy"])
def test_an_unresolved_children_customization_selects_the_projected_leaf_class(
    *,
    projected: bool,
) -> None:
    """Projection class identity is private; native unresolved-hop holders own both wire verdicts."""
    _register_plain_types(library_models.Shelf)

    class ShelfChild(FilterSet):
        branch = RelatedFilter(
            None,
            field_name="branch",
            queryset=library_models.Branch.objects.all(),
        )

        class Meta:
            model = library_models.Shelf
            fields = {"branch__name": ["exact"]}

    child: type[FilterSet] = ShelfChild
    if projected:

        class OwnedShelfChild(ShelfChild):
            def __init__(
                self,
                data: QueryDict | dict[str, object] | None = None,
                queryset: QuerySet[django_models.Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = OwnedShelfChild

    class BranchParent(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    leaf = BranchParent.get_filters()["shelves__branch__name"]
    assert isinstance(leaf, ProjectedChildFilter) is projected


class _SkipEmptyCodeFilter(CharFilter):
    """A consumer ``CharFilter`` whose class ``filter`` skips an empty value."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if value is None or value == "":
            return qs
        return super().filter(qs, value)


@pytest.mark.parametrize(
    ("declared", "derivations"),
    [
        (CharFilter(field_name="shelves__code", empty_value="match"), 1),
        (
            BooleanFilter(
                field_name="shelves__topic",
                lookup_expr="isnull",
                widget=forms.CheckboxInput,
            ),
            1,
        ),
        (CharFilter(field_name="shelves__code"), 0),
        (_SkipEmptyCodeFilter(field_name="shelves__code"), 0),
        (
            ModelMultipleChoiceFilter(
                field_name="shelves__books",
                queryset=library_models.Book.objects.all(),
            ),
            0,
        ),
    ],
    ids=[
        "empty-value-field",
        "checkbox",
        "empty",
        "consumer-filter-skipping-empty",
        "model-multiple-choice",
    ],
)
def test_omitted_walked_leaf_hook_counts_follow_its_filter_default(
    declared: Filter,
    derivations: int,
) -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_relation_filter_defaults_api.py``.
    """
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    _register_plain_types(library_models.Book)
    branch_filter = _shelf_and_branch_filters(_visible_shelves)
    parent = type(
        "BranchOwnLeaf",
        (branch_filter,),
        {
            "own": declared,
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": {"name": ["exact"]}},
            ),
        },
    )
    parent.get_filters()
    _ = parent.apply_sync({}, library_models.Branch.objects.order_by("name"), _make_info())
    assert len(calls) == derivations


@pytest.mark.parametrize(
    ("declared", "data"),
    [
        (CharFilter(field_name="shelves__code"), {"own": ""}),
        (django_filters.RangeFilter(field_name="shelves__code"), {"own_min": "", "own_max": ""}),
    ],
    ids=["text", "range-widget-keys"],
)
def test_supplied_empty_walked_leaf_hook_count_is_one(
    declared: Filter,
    data: dict[str, object],
) -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_relation_filter_form_paths_api.py``.
    """
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    branch_filter = _shelf_and_branch_filters(_visible_shelves)
    parent = type(
        "BranchOwnLeaf",
        (branch_filter,),
        {
            "own": declared,
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": {"name": ["exact"]}},
            ),
        },
    )
    parent.get_filters()
    built = parent(
        data=data,
        queryset=library_models.Branch.objects.order_by("name"),
        request=HttpRequest(),
    )
    _ = built.qs
    assert len(calls) == 1


class _DefaultCodeFilter(CharFilter):
    """A consumer ``CharFilter`` whose class ``filter`` reads an absent value as ``"match"``."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value or "match")


@pytest.mark.parametrize(
    ("leaf", "mode"),
    [
        ("walked", "sync"),
        ("walked", "async"),
        ("walked", "direct"),
        ("projected", "direct"),
    ],
)
def test_an_absent_class_default_derives_its_target_hook_once(leaf: str, mode: str) -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    type(
        "ShelfType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Shelf}),
            "get_queryset": classmethod(_visible_shelves),
        },
    )

    class OwnedShelf(FilterSet):
        code_default = _DefaultCodeFilter(field_name="code")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    attrs: dict[str, object] = {
        "shelves": RelatedFilter(OwnedShelf, field_name="shelves"),
        "Meta": type("Meta", (), {"model": library_models.Branch, "fields": {"name": ["exact"]}}),
    }
    if leaf == "walked":
        attrs["own"] = _DefaultCodeFilter(field_name="shelves__code")
    parent = type("BranchOwn", (FilterSet,), attrs)
    assert issubclass(parent, FilterSet)
    assert isinstance(parent.get_filters()["shelves__code_default"], ProjectedChildFilter)
    base = library_models.Branch.objects.order_by("name")
    if mode == "sync":
        _ = parent.apply_sync({}, base, _make_info())
    elif mode == "async":
        _ = asyncio.run(parent.apply_async({}, base, _make_info()))
    else:
        _ = parent(data={}, queryset=base, request=HttpRequest()).qs
    assert len(calls) == 1


@pytest.mark.parametrize("projected", [True, False], ids=["projected", "plain-copy"])
def test_an_unresolved_child_default_keeps_its_projection_class(
    *,
    projected: bool,
) -> None:
    """Projection class identity is private; native unresolved-hop holders own both wire verdicts."""
    _register_plain_types(library_models.Shelf)

    class ShelfChild(FilterSet):
        branch = RelatedFilter(
            None,
            field_name="branch",
            queryset=library_models.Branch.objects.all(),
        )
        branch_default = _DefaultCodeFilter(field_name="branch__name")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    child: type[FilterSet] = ShelfChild
    if projected:

        class OwnedShelfChild(ShelfChild):
            def __init__(
                self,
                data: QueryDict | dict[str, object] | None = None,
                queryset: QuerySet[django_models.Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = OwnedShelfChild

    class BranchParent(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    leaf = BranchParent.get_filters()["shelves__branch_default"]
    assert isinstance(leaf, ProjectedChildFilter) is projected


def test_a_consumer_upstream_loop_keeps_its_projected_filter_class() -> None:
    """The copied filter class is private; the native upstream-loop holder owns its visible rows."""

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        return queryset.exclude(topic="secret")

    branch_filter = _shelf_and_branch_filters(_visible_shelves)

    class UpstreamLoop(branch_filter):
        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            return BaseFilterSet.filter_queryset(self, queryset)

    UpstreamLoop.get_filters()
    built = UpstreamLoop(
        data={"shelves__code_is": "match"},
        queryset=library_models.Branch.objects.all(),
        request=HttpRequest(),
    )
    assert isinstance(built.filters["shelves__code_is"], ProjectedChildFilter)


def test_a_prefixed_direct_form_runs_only_the_supplied_method_and_absence_probe() -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[str] = []
    branch_filter = _counting_branch_filters(calls)
    built = branch_filter(
        data={"p-shelves__code_is": "match"},
        queryset=library_models.Branch.objects.order_by("name"),
        request=HttpRequest(),
        prefix="p",
    )
    # The absent ``topic_seen`` copy runs once over unscoped rows to learn it constrains nothing.
    _ = built.qs
    assert sorted(calls) == ["code_is", "topic_seen="]


def test_one_bound_projected_range_calls_only_the_named_method_once() -> None:
    """One physical range axis invokes its method once, without a false absence probe.

    A second invocation can produce the same response, so wire JSON cannot
    distinguish this callback-count contract. Live open-bound filtering lives in
    ``examples/fakeshop/test_query/test_relation_filter_form_paths_api.py``.
    """
    calls: list[str] = []
    branch_filter = _counting_branch_filters(calls)
    leaf = branch_filter.get_filters()["shelves__code_span"]
    keys = multi_widget_keys(read_attr(leaf.field, "widget"), "shelves__code_span")
    assert keys is not None
    built = branch_filter(
        data={keys[0]: "m"},
        queryset=library_models.Branch.objects.order_by("name"),
        request=HttpRequest(),
    )
    _ = built.qs
    # The absent ``topic_seen`` copy runs once over unscoped rows to learn it constrains nothing.
    assert sorted(calls) == ["code_span", "topic_seen="]


def test_a_direct_form_keeps_its_omitted_projected_field_without_deriving_its_hook() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_relation_filter_defaults_api.py``.
    """
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset

    branch_filter = _shelf_and_branch_filters(_visible_shelves)
    assert isinstance(branch_filter.get_filters()["shelves__code_is"], ProjectedChildFilter)
    built = branch_filter(
        data={"name": "alpha"},
        queryset=library_models.Branch.objects.order_by("name"),
        request=HttpRequest(),
    )
    assert "shelves__code_is" in built.form.fields
    _ = built.qs
    assert calls == []


@pytest.mark.parametrize("name", ["on_shelf", "not_on_shelf"], ids=["key", "excluding-key"])
def test_a_supplied_empty_forward_key_derives_its_target_hook_once(name: str) -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[object] = []

    def _visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        calls.append(info)
        return queryset.exclude(topic="secret")

    type(
        "ShelfCountingType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Shelf}),
            "get_queryset": classmethod(_visible_shelves),
        },
    )

    class ShelfChild(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class BookParent(FilterSet):
        visible_shelf = RelatedFilter(ShelfChild, field_name="shelf")
        on_shelf = ModelChoiceFilter(
            field_name="shelf",
            queryset=library_models.Shelf.objects.all(),
        )
        not_on_shelf = ModelChoiceFilter(
            field_name="shelf",
            queryset=library_models.Shelf.objects.all(),
            exclude=True,
        )

        class Meta:
            model = library_models.Book
            fields = {"shelf": ["exact"]}

    BookParent.get_filters()
    built = BookParent(
        data={name: ""},
        queryset=library_models.Book.objects.all(),
        request=HttpRequest(),
    )
    _ = built.qs
    assert len(calls) == 1


def test_a_supplied_empty_many_key_derives_its_target_hook_once() -> None:
    """Callback counts and request identity are private; native relation form holders own the rows."""
    calls: list[object] = []

    def _visible_books(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Book],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Book]:
        calls.append(info)
        return queryset

    type(
        "BookCountingType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Book}),
            "get_queryset": classmethod(_visible_books),
        },
    )

    class BookChild(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class GenreKeys(FilterSet):
        visible_books = RelatedFilter(BookChild, field_name="books")
        has_any_book = ModelMultipleChoiceFilter(
            field_name="books",
            queryset=library_models.Book.objects.all(),
        )

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    GenreKeys.get_filters()
    built = GenreKeys(
        data={"has_any_book": []},
        queryset=library_models.Genre.objects.all(),
        request=HttpRequest(),
    )
    _ = built.qs
    assert len(calls) == 1


def test_kanban_multirelation_method_callback_count_matches_the_nested_spelling() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_visible_relation_boundaries_api.py``.
    """
    _register_plain_types(kanban_models.Milestone, kanban_models.TargetVersion)
    calls: list[str] = []

    class MilestoneCounter(FilterSet):
        key_is = CharFilter(field_name="key", method="filter_key_is")

        class Meta:
            model = kanban_models.Milestone
            fields = {"key": ["exact"]}

        def filter_key_is(
            self,
            queryset: QuerySet[kanban_models.Milestone],
            _name: str,
            value: object,
        ) -> QuerySet[kanban_models.Milestone]:
            calls.append("key_is")
            return queryset.filter(key=value)

    class CardCounter(FilterSet):
        milestone = RelatedFilter(MilestoneCounter, field_name="target_version__milestone")

        class Meta:
            model = kanban_models.Card
            fields = {"title": ["exact"]}

    CardCounter.get_filters()
    for filter_input in ({"milestone__key_is": "alpha"}, {"milestone": {"key_is": "alpha"}}):
        _ = CardCounter.apply_sync(filter_input, kanban_models.Card.objects.all(), _make_info())
    assert calls == ["key_is", "key_is"]


def test_mti_projected_child_method_is_invoked_once() -> None:
    """An MTI child's projected method is called once before the parent queryset is evaluated.

    Descendant correlation and rowsets are owned by
    ``examples/fakeshop/test_query/test_relation_filter_boundaries_api.py``.
    """
    _register_plain_types(library_models.LendingDesk)
    calls: list[str] = []

    class DeskCounter(FilterSet):
        windows_are = NumberFilter(field_name="window_count", method="filter_windows_are")

        class Meta:
            model = library_models.LendingDesk
            fields = {"window_count": ["exact"]}

        def filter_windows_are(
            self,
            queryset: QuerySet[library_models.LendingDesk],
            _name: str,
            value: object,
        ) -> QuerySet[library_models.LendingDesk]:
            calls.append("windows_are")
            return queryset.filter(window_count=value)

    class TicketCounter(FilterSet):
        desk = RelatedFilter(DeskCounter, field_name="venue")

        class Meta:
            model = library_models.RepairTicket
            fields = {"code": ["exact"]}

    TicketCounter.get_filters()
    TicketCounter.apply_sync(
        {"desk__windows_are": 2},
        library_models.RepairTicket.objects.all(),
        _make_info(),
    )
    assert calls == ["windows_are"]


def test_a_customized_children_walked_leaf_keeps_its_projection_class() -> None:
    """The projection class is private; native Loan reentry holders own intermediate and target rows."""

    def _visible_patrons(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Patron],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Patron]:
        return queryset.exclude(name="hidden")

    def _visible_loans(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Loan],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Loan]:
        return queryset.exclude(note__startswith="secret")

    for model, hook in (
        (library_models.Patron, classmethod(_visible_patrons)),
        (library_models.Loan, classmethod(_visible_loans)),
    ):
        type(
            f"{model.__name__}VisibleType",
            (DjangoType,),
            {"Meta": type("Meta", (), {"model": model}), "get_queryset": hook},
        )

    class LoanChild(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class PatronChild(FilterSet):
        loans = RelatedFilter(LoanChild, field_name="loans")

        class Meta:
            model = library_models.Patron
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    class LoanParent(FilterSet):
        patron = RelatedFilter(PatronChild, field_name="patron")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    leaf = LoanParent.get_filters()["patron__loans__note"]
    assert isinstance(leaf, ProjectedChildFilter)


_ACTING_ABSENT_SHAPES: dict[str, tuple[str, dict[str, object], list[str], int]] = {
    # shape: (leaf, input, visible result, consumer ``filter`` calls)
    "omitted": (
        "text",
        {},
        ["alpha"],
        2,
    ),
    "range-no-bounds": (
        "range",
        {"own": dict[str, object]()},
        ["alpha"],
        2,
    ),
    "range-both-bounds-null": (
        "range",
        {"own": {"start": None, "end": None}},
        ["alpha"],
        2,
    ),
    "omitted-in-or-arm": (
        "text",
        {"or_": [{"name": "alpha"}, {"name": "beta"}]},
        ["alpha"],
        4,
    ),
    "undeclared-scoped-hop": (
        "alt",
        {},
        ["alpha"],
        2,
    ),
    "nested-child-level": (
        "text",
        {"branch": {"name": {"exact": "beta"}}},
        [],
        2,
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("shape", list(_ACTING_ABSENT_SHAPES))
def test_absent_walking_leaf_acting_on_its_absent_value_awaits_its_hops_under_apply_async(
    shape: str,
    mode: str,
) -> None:
    """``apply_async`` awaits the hops of an absent walking leaf whose filter acts on the absent value.

    ``own`` reads an absent value as a default (``"match"``; ``"a"``..``"z"`` for
    the range, absent when omitted or naming no bound), so it constrains to
    branches with a visible ``match`` shelf (``beta``'s is hidden). Under
    ``apply_async`` the target type's ``get_queryset`` is async-only and the
    hop it scopes is awaited before the ``.qs`` read; under ``apply_sync`` it
    is sync. Both run the hook once and the consumer ``filter`` as often: once
    per request to learn the absent value acts, then once over the visible rows
    per set or arm the leaf is absent on. The hop is a declared ``shelves`` branch, or the
    undeclared ``alt_shelves`` relation ``ShelfType`` scopes; at the nested
    child level the walking set is a ``RelatedFilter`` target on shelves, asked for
    ``beta``, whose shelf only the leaf drops.
    """
    leaf, filter_input, visible, filter_runs = _ACTING_ABSENT_SHAPES[shape]
    hook_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        hook_calls.append(info)
        return queryset.exclude(topic="secret")

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        hook_calls.append(info)
        return await sync_to_async(lambda: queryset.exclude(topic="secret"))()

    class _DefaultText(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            return super().filter(qs, value or "match")

    class _DefaultSpan(RangeFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            return super().filter(qs, value or ["a", "z"])

    branch_filter = _shelf_and_branch_filters(_sync_visible if mode == "sync" else _async_visible)
    own: Filter = (
        _DefaultSpan(field_name="shelves__code", lookup_expr="range")
        if leaf == "range"
        else _DefaultText(field_name="alt_shelves__code" if leaf == "alt" else "shelves__code")
    )
    walking = type(
        "BranchOwn",
        (branch_filter,),
        {
            "own": own,
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": {"name": ["exact"]}},
            ),
        },
    )
    walking.get_filters()
    _seed_open_and_secret_match_shelves()
    for shelf in library_models.Shelf.objects.select_related("branch"):
        shelf.alt_branches.add(shelf.branch)
    applied: type[FilterSet] = walking
    base: QuerySet[django_models.Model] = library_models.Branch.objects.order_by("name")
    column = "name"
    if shape == "nested-child-level":
        _register_plain_types(library_models.Branch)

        class ShelfOverBranchOwn(FilterSet):
            branch = RelatedFilter(walking, field_name="branch")

            class Meta:
                model = library_models.Shelf
                fields = {"code": ["exact"]}

        applied = ShelfOverBranchOwn
        applied.get_filters()
        base = library_models.Shelf.objects.order_by("topic")
        column = "topic"
    if mode == "sync":
        qs = applied.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(applied.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list(column, flat=True)) == visible
    assert len(hook_calls) == 1
    assert len(filter_calls) == filter_runs


@pytest.mark.django_db
def test_apply_async_derives_nothing_for_an_inert_absent_walking_leaf_over_an_unregistered_target() -> (
    None
):
    """An absent walking leaf whose filter skips the absent value awaits no hop, so nothing raises.

    ``own`` walks ``shelves`` whose target model has no registered ``DjangoType``:
    deriving the hop would raise the branch's ``ConfigurationError``, so the
    absent leaf returning its rows by identity derives nothing, as on
    ``apply_sync``, and every branch comes back.
    """
    branch_filter = _shelf_and_branch_filters()
    walking = type(
        "BranchOwn",
        (branch_filter,),
        {
            "own": CharFilter(field_name="shelves__code"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": {"name": ["exact"]}},
            ),
        },
    )
    walking.get_filters()
    _seed_open_and_secret_match_shelves()
    base = library_models.Branch.objects.order_by("name")
    synced = walking.apply_sync({}, base, _make_info())
    awaited = asyncio.run(walking.apply_async({}, base, _make_info()))
    answers = {
        "apply_sync": list(synced.values_list("name", flat=True)),
        "apply_async": list(awaited.values_list("name", flat=True)),
    }
    assert answers == {"apply_sync": ["alpha", "beta"], "apply_async": ["alpha", "beta"]}


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "reads_queryset",
        "visible",
        "filter_runs",
        "hook_runs",
    ),
    [
        (
            False,
            ["open"],
            2,
            1,
        ),
        (
            True,
            ["open", "secret"],
            1,
            0,
        ),
    ],
    ids=["value-default", "queryset-state"],
)
def test_absent_relation_key_leaf_on_one_forward_hop_answers_alike_on_both_colors(
    mode: str,
    *,
    reads_queryset: bool,
    visible: list[str],
    filter_runs: int,
    hook_runs: int,
) -> None:
    """An absent relation-key leaf on one forward hop is asked over the rows the set was built over.

    ``home`` compares ``Shelf.branch``'s key, so its chain walks no hop and its
    absent probe reads the set's own rows, never the rows ``code_first`` left:
    ``apply_sync`` and ``apply_async`` (whose ``BranchType.get_queryset`` is
    async-only) agree on rows, hook runs and filter runs. Read as a default,
    the absent value names ``alpha`` (``beta`` is hidden), so the leaf acts and
    the key hop is awaited; a filter acting only on rows another leaf already
    filtered sees unfiltered rows when asked, so it constrains nothing on either
    color.
    """
    hook_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset.exclude(name="beta")

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return await sync_to_async(lambda: queryset.exclude(name="beta"))()

    _seed_open_and_secret_match_shelves()
    alpha_pk = library_models.Branch.objects.get(name="alpha").pk

    class _DefaultHome(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            if reads_queryset:
                if not value and qs.query.has_filters():
                    return qs.filter(branch=alpha_pk)
                return super().filter(qs, value)
            return super().filter(qs, value or str(alpha_pk))

    type(
        "BranchType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Branch}),
            "get_queryset": classmethod(_sync_visible if mode == "sync" else _async_visible),
        },
    )

    class BranchOnly(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    shelf_filter = type(
        "ShelfOverBranch",
        (FilterSet,),
        {
            "branch": RelatedFilter(BranchOnly, field_name="branch"),
            "code_first": CharFilter(field_name="code"),
            "home": _DefaultHome(field_name="branch"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": {"topic": ["exact"]}},
            ),
        },
    )
    assert issubclass(shelf_filter, FilterSet)
    shelf_filter.get_filters()
    base = library_models.Shelf.objects.order_by("topic")
    filter_input = {"code_first": "match"}
    if mode == "sync":
        qs = shelf_filter.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(shelf_filter.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("topic", flat=True)) == visible
    assert len(hook_calls) == hook_runs
    assert len(filter_calls) == filter_runs


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_absent_leaf_verdict_holds_in_every_logical_arm_on_both_colors(mode: str) -> None:
    """An absent walking leaf is asked once per request, over the rows the root set was built over.

    ``home`` compares ``Shelf.branch``'s key and acts on its absent value only
    over rows something already filtered. The root set is built over unfiltered
    shelves, so ``home`` constrains nothing there, and the ``or`` arm reads that
    answer instead of asking again over the rows its ``branch`` clause left:
    ``apply_sync`` and ``apply_async`` (whose ``BranchType.get_queryset`` is
    async-only) agree on rows, hook runs and filter runs, and the ``.qs`` read
    derives no hop ``home`` walks.
    """
    hook_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset.exclude(name="beta")

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return await sync_to_async(lambda: queryset.exclude(name="beta"))()

    _seed_open_and_secret_match_shelves()
    alpha_pk = library_models.Branch.objects.get(name="alpha").pk

    class _FilteredRowsHome(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            if not value and qs.query.has_filters():
                return qs.filter(branch=alpha_pk)
            return super().filter(qs, value)

    type(
        "BranchType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Branch}),
            "get_queryset": classmethod(_sync_visible if mode == "sync" else _async_visible),
        },
    )

    class BranchOnly(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    shelf_filter = type(
        "ShelfOverBranch",
        (FilterSet,),
        {
            "branch": RelatedFilter(BranchOnly, field_name="branch"),
            "home": _FilteredRowsHome(field_name="branch"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": {"topic": ["exact"]}},
            ),
        },
    )
    assert issubclass(shelf_filter, FilterSet)
    shelf_filter.get_filters()
    base = library_models.Shelf.objects.order_by("topic")
    filter_input = {"or_": [{"branch": {"name": "alpha"}}]}
    if mode == "sync":
        qs = shelf_filter.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(shelf_filter.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("topic", flat=True)) == ["open"]
    assert len(hook_calls) == 1
    assert len(filter_calls) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_an_arm_cleaning_an_absent_leaf_to_another_value_asks_it_again_on_both_colors(
    mode: str,
) -> None:
    """A verdict is per (leaf, cleaned value): an arm cleaning the leaf to another value asks again.

    The consumer ``Meta.form`` cleans the absent ``home`` to ``"alpha"`` wherever
    ``topic`` is supplied. The root set names no ``topic``, so its ``home`` cleans
    to ``""`` and constrains nothing; each ``or`` arm names a ``topic``, so its
    ``home`` cleans to ``"alpha"``, which the root never answered for, and the arm
    asks it over its own value and applies it, as django-filter applies each
    arm's cleaned value: the secret shelf's branch is ``beta``, so only the open
    shelf matches, on ``apply_sync`` and ``apply_async`` alike. The arm asks
    before the ``.qs`` read, so under ``apply_async`` (whose
    ``BranchType.get_queryset`` is async-only) the hop ``home`` walks is awaited
    first; both colors run the hook once.
    """
    hook_calls: list[object] = []
    filter_calls: list[object] = []

    def _visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    class _TopicDefaultsHome(forms.Form):
        @override
        def clean(self) -> dict[str, object]:
            cleaned: dict[str, object] = self.cleaned_data
            if not cleaned.get("home") and cleaned.get("topic"):
                cleaned["home"] = "alpha"
            return cleaned

    class _CountedHome(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            return super().filter(qs, value)

    type(
        "BranchType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Branch}),
            "get_queryset": classmethod(_visible if mode == "sync" else _async_visible),
        },
    )

    class BranchOnly(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    shelf_filter = type(
        "ShelfDefaultingHome",
        (FilterSet,),
        {
            "branch": RelatedFilter(BranchOnly, field_name="branch"),
            "home": _CountedHome(field_name="branch__name"),
            "Meta": type(
                "Meta",
                (),
                {
                    "model": library_models.Shelf,
                    "fields": {"topic": ["exact"]},
                    "form": _TopicDefaultsHome,
                },
            ),
        },
    )
    assert issubclass(shelf_filter, FilterSet)
    shelf_filter.get_filters()
    _seed_open_and_secret_match_shelves()
    base = library_models.Shelf.objects.order_by("topic")
    filter_input = {"or_": [{"topic": "secret"}, {"topic": "open"}]}
    if mode == "sync":
        qs = shelf_filter.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(shelf_filter.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("topic", flat=True)) == ["open"]
    assert len(hook_calls) == 1
    assert filter_calls == [
        "",
        "alpha",
        "alpha",
        "alpha",
        "alpha",
    ]


def _shelf_filter_adding_home_from_topic(
    hook: Callable[..., object],
    init_calls: list[object],
    filter_calls: list[object],
) -> type[FilterSet]:
    """A ``Shelf`` set whose ``__init__`` adds an absent ``home`` leaf wherever ``topic`` is sent.

    ``home`` walks the declared ``branch`` hop and reads its absent value as
    ``"alpha"``, so it acts; ``BranchType.get_queryset`` is ``hook``.
    """
    type(
        "BranchType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Branch}),
            "get_queryset": classmethod(hook),
        },
    )

    class _ActingHome(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            return super().filter(qs, value or "alpha")

    class BranchOnly(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class ShelfAddingHome(FilterSet):
        branch = RelatedFilter(BranchOnly, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            init_calls.append(data)
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if data and "topic" in data:
                self.filters["home"] = _ActingHome(field_name="branch__name")

    ShelfAddingHome.get_filters()
    return ShelfAddingHome


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("filter_input", "inits"),
    [
        ({"or_": [{"topic": "secret"}, {"topic": "open"}]}, 3),
        ({"or_": [{"and_": [{"topic": "secret"}]}, {"and_": [{"topic": "open"}]}]}, 5),
    ],
    ids=["arm", "nested-arm"],
)
def test_an_arm_only_absent_leaf_a_consumer_init_adds_is_awaited_on_both_colors(
    filter_input: dict[str, object],
    inits: int,
    mode: str,
) -> None:
    """An absent leaf only an arm's ``__init__`` adds is asked before the ``.qs`` read.

    The root set names no ``topic``, so it has no ``home``; each arm (or each arm
    of an arm) naming one gets an acting ``home``, which the root's probe never
    saw. The probe builds every arm as the ``.qs`` read will, asks its ``home``,
    and under ``apply_async`` (whose ``BranchType.get_queryset`` is async-only)
    awaits the ``branch`` hop before the ``.qs`` read, which reuses the arms: the
    secret shelf's branch is ``beta``, so only the open shelf matches, and both
    colors run the hook once, each arm's ``__init__`` once and each ``home``
    twice (asked, then applied).
    """
    hook_calls: list[object] = []
    init_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    shelf_filter = _shelf_filter_adding_home_from_topic(
        _sync_visible if mode == "sync" else _async_visible,
        init_calls,
        filter_calls,
    )
    _seed_open_and_secret_match_shelves()
    base = library_models.Shelf.objects.order_by("topic")
    if mode == "sync":
        qs = shelf_filter.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(shelf_filter.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("topic", flat=True)) == ["open"]
    assert len(hook_calls) == 1
    assert len(init_calls) == inits
    assert filter_calls == [
        "",
        "",
        "",
        "",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_an_inert_arm_only_absent_leaf_over_an_unregistered_target_derives_nothing(
    mode: str,
) -> None:
    """An arm-only absent leaf whose filter skips its value derives no hop, whatever its target.

    ``own`` walks ``shelves``, whose target has no registered ``DjangoType``, so
    deriving that hop raises; an ``__init__`` adds it only to an arm naming
    ``name``. Its absent value cleans to ``""``, which django-filter's
    ``CharFilter`` skips, so the probe derives nothing and the arm matches on
    ``name`` alone, on both colors.
    """
    branch_filter = _shelf_and_branch_filters()

    class InitAddsOwn(branch_filter):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if data and "name" in data:
                self.filters["own"] = CharFilter(field_name="shelves__code")

    InitAddsOwn.get_filters()
    _seed_open_and_secret_match_shelves()
    base = library_models.Branch.objects.order_by("name")
    filter_input = {"or_": [{"name": "alpha"}]}
    if mode == "sync":
        qs = InitAddsOwn.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(InitAddsOwn.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("name", flat=True)) == ["alpha"]


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_an_arm_whose_init_replaces_its_queryset_is_built_again_over_the_arm_rows(
    mode: str,
) -> None:
    """A probed arm whose ``__init__`` replaced its queryset is built again for the ``.qs`` read.

    The probe builds each arm over the rows the root set was built over; an arm
    reusing it would have its ``queryset`` reset to the arm's rows, losing what
    the ``__init__`` narrowed. This set's ``__init__`` drops ``beta``'s shelves
    wherever ``topic`` is sent and its ``qs`` override reads ``self.queryset``,
    so the ``secret`` arm matches nothing and only the open shelf survives. Each
    arm is built twice (probe, then ``.qs`` read), keeping the probe's verdict
    for ``home``: both colors run the hook once, ``__init__`` five times and
    ``home`` four times.
    """
    hook_calls: list[object] = []
    init_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        hook_calls.append(info)
        return queryset

    adding_home = _shelf_filter_adding_home_from_topic(
        _sync_visible if mode == "sync" else _async_visible,
        init_calls,
        filter_calls,
    )

    class NarrowingShelf(adding_home):
        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            if data and "topic" in data and queryset is not None:
                queryset = queryset.exclude(branch__name="beta")
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        @property
        @override
        def qs(self) -> QuerySet[django_models.Model]:
            return super().qs

    NarrowingShelf.get_filters()
    _seed_open_and_secret_match_shelves()
    base = library_models.Shelf.objects.order_by("topic")
    filter_input = {"or_": [{"topic": "secret"}, {"topic": "open"}]}
    if mode == "sync":
        qs = NarrowingShelf.apply_sync(filter_input, base, _make_info())
    else:
        qs = asyncio.run(NarrowingShelf.apply_async(filter_input, base, _make_info()))
    assert list(qs.values_list("topic", flat=True)) == ["open"]
    assert len(hook_calls) == 1
    assert len(init_calls) == 5
    assert filter_calls == [
        "",
        "",
        "",
        "",
    ]


@pytest.mark.django_db
def test_an_arm_a_filter_queryset_override_replaces_is_built_from_the_new_input() -> None:
    """An arm input a consumer ``filter_queryset`` swaps in is built from that input, not the probed one.

    The override swaps the ``OPEN`` arm for an ``open`` one before django-filter's
    pipeline runs; the probe built the arm from the input sent, so the ``.qs``
    read builds it from the swapped-in input instead of reusing it, and the arm
    matches the ``open`` shelf.
    """

    class LoweringShelf(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"topic": ["exact"]}

        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            if self.data == {"or": [{"topic": "OPEN"}]}:
                self.data = {"or": [{"topic": "open"}]}
            return super().filter_queryset(queryset)

    LoweringShelf.get_filters()
    _seed_open_and_secret_match_shelves()
    qs = LoweringShelf.apply_sync(
        {"or_": [{"topic": "OPEN"}]},
        library_models.Shelf.objects.order_by("topic"),
        _make_info(),
    )
    assert list(qs.values_list("topic", flat=True)) == ["open"]


def _with_own_leaf(branch_filter: type[FilterSet], leaf: str) -> type[FilterSet]:
    """``branch_filter``'s subclass declaring ``own`` over ``leaf``."""
    walking = type(
        "BranchOwn",
        (branch_filter,),
        {
            "own": CharFilter(field_name=leaf),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": {"name": ["exact"]}},
            ),
        },
    )
    assert issubclass(walking, FilterSet)
    return walking


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("leaf", "filter_input"),
    [
        (None, {"shelves": {"some": {"code": "match"}}}),
        (None, {"shelves__code": "match"}),
        ("alt_shelves__code", {"own": "match"}),
    ],
    ids=["nested-branch", "declared-hop", "undeclared-hop"],
)
def test_apply_sync_over_an_async_only_hop_hook_names_the_filter_recourse(
    leaf: str | None,
    filter_input: dict[str, object],
) -> None:
    """An async-only ``get_queryset`` a filter reads on ``apply_sync`` raises naming ``apply_async``.

    The ``shelves`` branch, a flat leaf over its declared hop and a flat leaf over
    the undeclared ``alt_shelves`` relation ``ShelfType`` scopes each read
    ``ShelfType.get_queryset``; the ``SyncMisuseError`` points at
    ``FilterSet.apply_async`` or a sync hook, never at the Relay node defaults.
    """

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        return queryset

    applied = _shelf_and_branch_filters(_async_visible)
    if leaf is not None:
        applied = _with_own_leaf(applied, leaf)
        applied.get_filters()
    _seed_open_and_secret_match_shelves()
    with pytest.raises(SyncMisuseError) as raised:
        list(applied.apply_sync(filter_input, library_models.Branch.objects.all(), _make_info()))
    assert raised.type is SyncMisuseError
    assert str(raised.value) == (
        "ShelfType.get_queryset returned a coroutine in a sync resolver context. A related "
        "filter reads its target type's get_queryset; await FilterSet.apply_async from an async "
        "resolver (a connection field does under await schema.execute() or the async view) "
        "instead, or redefine get_queryset as a sync method."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "path",
    ["shelves__code", "alt_shelves__code"],
    ids=["declared", "undeclared"],
)
def test_walking_leaf_a_consumer_init_adds_awaits_its_hops_under_apply_async(
    path: str,
    mode: str,
) -> None:
    """A walking leaf a consumer ``__init__`` puts on the set is probed like a declared one.

    ``own`` acts on its absent value (``"match"``), so it constrains to branches
    with a visible ``match`` shelf (``beta``'s is hidden). Its hop is the
    declared ``shelves`` branch, or the undeclared ``alt_shelves`` relation
    ``ShelfType`` scopes. Under ``apply_async`` ``ShelfType.get_queryset`` is
    async-only and the hop is awaited before the ``.qs`` read; both colors run
    the hook once and the filter twice.
    """
    hook_calls: list[object] = []
    filter_calls: list[object] = []

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        hook_calls.append(info)
        return queryset.exclude(topic="secret")

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Shelf],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Shelf]:
        hook_calls.append(info)
        return await sync_to_async(lambda: queryset.exclude(topic="secret"))()

    class _DefaultText(CharFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            filter_calls.append(value)
            return super().filter(qs, value or "match")

    branch_filter = _shelf_and_branch_filters(_sync_visible if mode == "sync" else _async_visible)

    class InitAdded(branch_filter):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            self.filters["own"] = _DefaultText(field_name=path)

    InitAdded.get_filters()
    _seed_open_and_secret_match_shelves()
    for shelf in library_models.Shelf.objects.select_related("branch"):
        shelf.alt_branches.add(shelf.branch)
    base = library_models.Branch.objects.order_by("name")
    if mode == "sync":
        qs = InitAdded.apply_sync({}, base, _make_info())
    else:
        qs = asyncio.run(InitAdded.apply_async({}, base, _make_info()))
    assert list(qs.values_list("name", flat=True)) == ["alpha"]
    assert len(hook_calls) == 1
    assert len(filter_calls) == 2


def _hide(model: type[django_models.Model], fields: object = "__all__", **lookups: object) -> None:
    """Register a type for ``model`` whose ``get_queryset`` hides the rows matching ``lookups``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[django_models.Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[django_models.Model]:
        return queryset.exclude(**lookups)

    type(
        f"{model.__name__}HidingType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": model, "fields": fields}),
            "get_queryset": classmethod(get_queryset),
        },
    )


def _applied(
    filterset: type[FilterSet],
    filter_input: object,
    base: QuerySet[django_models.Model],
) -> set[object]:
    """The pks ``filterset.apply_sync`` keeps for ``filter_input`` over ``base``."""
    return set(filterset.apply_sync(filter_input, base, _make_info()).values_list("pk", flat=True))


def _genre_parent(*, declared: bool = True) -> type[FilterSet]:
    """Genres filtered through ``books``, declared as ``visible_books`` unless ``declared`` is off."""

    class BookChild(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"], "subtitle": ["exact", "isnull"]}

    class GenreParent(FilterSet):
        if declared:
            visible_books = RelatedFilter(BookChild, field_name="books")
        without_title = CharFilter(field_name="books__title", exclude=True)

        class Meta:
            model = library_models.Genre
            fields = {
                "name": ["exact"],
                "books": ["exact", "isnull"],
                "books__title": ["exact"],
                "books__subtitle": ["isnull"],
            }

    GenreParent.get_filters()
    return GenreParent


@pytest.mark.parametrize(
    "filter_input",
    [
        {"books": {"is_null": True}},
        {"books": {"exact": [0]}},
        {"without_title": "x"},
        {"not_": {"books": {"is_null": False}}},
    ],
    ids=[
        "key-isnull",
        "key-membership",
        "exclude",
        "key-in-not-arm",
    ],
)
def test_async_relation_key_and_exclusion_hops_derive_the_target_once(
    filter_input: dict[str, object],
) -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_visible_relation_boundaries_api.py``.
    """
    calls: list[object] = []

    async def _visible_books(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Book],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Book]:
        calls.append(info)
        return await sync_to_async(lambda: queryset.exclude(circulation_status="repair"))()

    type(
        "BookAsyncType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Book}),
            "get_queryset": classmethod(_visible_books),
        },
    )
    parent = _genre_parent()
    _ = asyncio.run(
        parent.apply_async(filter_input, library_models.Genre.objects.all(), _make_info()),
    )
    assert len(calls) == 1


def test_inactive_relation_key_leaf_derives_no_target_hook() -> None:
    """A skipped relation-key leaf calls no target hook.

    Complete linked/empty root membership and child SQL are owned by
    ``examples/fakeshop/test_query/test_visible_relation_keys_api.py::test_inactive_relation_key_keeps_empty_and_linked_roots_without_child_sql``.
    """
    calls: list[object] = []

    def _visible_books(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Book],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Book]:
        calls.append(info)
        return queryset

    type(
        "BookCountingType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Book}),
            "get_queryset": classmethod(_visible_books),
        },
    )
    _genre_parent().apply_sync(
        {"books": {"is_null": None}},
        library_models.Genre.objects.all(),
        _make_info(),
    )
    assert calls == []


@pytest.mark.parametrize(
    "register",
    [False, True],
    ids=["unregistered-target", "identity-hook-target"],
)
def test_undeclared_relation_no_type_scopes_is_not_walked(*, register: bool) -> None:
    """A relation whose target no type scopes keeps Django's own join: the leaf walks no hop.

    Neither an unregistered target model nor a type keeping the identity
    ``get_queryset`` changes a row, so the leaf keeps its original invocation
    (and its routing); a target type with a hook of its own is walked.
    """
    if register:
        type(
            "ShelfType",
            (DjangoType,),
            {"Meta": type("Meta", (), {"model": library_models.Shelf})},
        )

    class BranchKeys(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"alt_shelves": ["exact"], "alt_shelves__code": ["exact"]}

    filters = BranchKeys.get_filters()
    assert BranchKeys._flat_leaf_walk(filters["alt_shelves"]) is None
    assert BranchKeys._flat_leaf_walk(filters["alt_shelves__code"]) is None


def test_undeclared_relation_to_a_hooked_type_walks_one_hop_per_relation() -> None:
    """Each relation segment past the declared hops is one undeclared hop; a column ends the walk."""
    _hide(library_models.Book, circulation_status="repair")

    class BranchPaths(FilterSet):
        by_pk = NumberFilter(field_name="pk")

        class Meta:
            model = library_models.Branch
            fields = {"shelves__books__title": ["exact"]}

    filters = BranchPaths.get_filters()
    walk = BranchPaths._flat_leaf_walk(filters["shelves__books__title"])
    assert walk is not None
    hops, rest = walk
    assert all(isinstance(hop, UndeclaredHop) for hop in hops)
    assert [(hop.declared_attr, hop.model) for hop in hops if isinstance(hop, UndeclaredHop)] == [
        ("shelves", library_models.Shelf),
        ("books", library_models.Book),
    ]
    assert [hop.owner for hop in hops] == [BranchPaths, None]
    assert rest == "title"
    assert BranchPaths._flat_leaf_walk(filters["by_pk"]) is None


def _by_tier(
    queryset: QuerySet[library_models.Book],
    _name: str,
    _value: object,
) -> QuerySet[library_models.Book]:
    """A ``method=`` handler applying nothing."""
    return queryset


class _CrossingBookFilter(FilterSet):
    """A Book set whose ``lookup_expr`` continues the path across ``shelf``."""

    tiers = ListFilter(field_name="shelf", lookup_expr="tier__in")
    tiers_by_method = ListFilter(field_name="shelf", lookup_expr="tier__in", method=_by_tier)
    shelf = RelatedFilter("_CrossingShelfFilter", field_name="shelf")

    class Meta:
        model = library_models.Book
        fields = ()


class _CrossingShelfFilter(FilterSet):
    """The Shelf side of a cycle through ``_CrossingBookFilter``'s crossing leaf."""

    books = RelatedFilter(_CrossingBookFilter, field_name="books")

    class Meta:
        model = library_models.Shelf
        fields = ()


def test_a_lookup_crossing_a_relation_walks_the_path_django_walks() -> None:
    """A leaf whose ``lookup_expr`` crosses a relation walks, scopes and gates that hop.

    ``field_name="shelf", lookup_expr="tier__in"`` walks the ``shelf`` hop and runs ``in``
    on ``tier`` over its visible rows, as ``field_name="shelf__tier"`` does, and fires the
    hop's gates; a ``method=`` twin reads its pair as declared and walks nothing.
    """
    _hide(library_models.Shelf, topic="secret")
    table = _CrossingBookFilter._filter_table()

    walk = _CrossingBookFilter._flat_leaf_walk(table["tiers"])
    assert walk is not None
    hops, rest = walk
    assert [hop.declared_attr for hop in hops] == ["shelf"]
    assert rest == "tier"
    assert _CrossingBookFilter._leaf_gates(table["tiers"]) == relation_path_gates(
        _CrossingBookFilter,
        "shelf__tier",
    )
    assert _CrossingBookFilter._flat_leaf_walk(table["tiers_by_method"]) is None
    assert _filterset_walked_lookup(_CrossingBookFilter, table["tiers_by_method"]) == (
        "shelf",
        "tier__in",
    )


def test_a_crossing_leaf_keeps_its_declared_pair_wherever_it_is_read() -> None:
    """The package never rewrites the filter: every consumer read sees the declared pair.

    The class's declaration, its published table, an instance's copy (after the instance
    built its rows, whose walk applies the walked pair to a copy of its own,
    ``filters/sets.py::_rebound_terminal``) and the label django-filter derives from them
    read ``("shelf", "tier__in")``; only the package's own reads walk ``("shelf__tier", "in")``.
    """
    _hide(library_models.Shelf, topic="secret")
    instance = _CrossingBookFilter(
        data={"tiers": "1"},
        queryset=library_models.Book.objects.none(),
    )
    _ = instance.qs
    reads = {
        "declared": _CrossingBookFilter.declared_filters["tiers"],
        "published": _CrossingBookFilter.base_filters["tiers"],
        "table": _CrossingBookFilter._filter_table()["tiers"],
        "instance": instance.filters["tiers"],
    }
    pairs = {read: (fltr.field_name, fltr.lookup_expr) for read, fltr in reads.items()}
    assert pairs == dict.fromkeys(reads, ("shelf", "tier__in"))
    assert instance.filters["tiers"].label == label_for_filter(
        library_models.Book,
        "shelf",
        "tier__in",
    )
    assert _filterset_walked_lookup(_CrossingBookFilter, instance.filters["tiers"]) == (
        "shelf__tier",
        "in",
    )


def test_an_expanded_copy_of_a_crossing_leaf_walks_from_the_set_holding_it() -> None:
    """A copy expanded around a cycle walks its rebased path on the set holding it.

    ``_CrossingShelfFilter.books`` copies the Book leaf as ``books__shelf`` +
    ``tier__in``, and ``_CrossingBookFilter.shelf`` copies that copy back as
    ``shelf__books__shelf`` + ``tier__in``: each reads the path its own model walks,
    whichever set published first, and keeps the pair its expansion gave it.
    """
    shelf_table = _CrossingShelfFilter._filter_table()
    book_table = _CrossingBookFilter._filter_table()
    shelf_copy = shelf_table["books__tiers"]
    cycle_copy = book_table["shelf__books__tiers"]

    assert (shelf_copy.field_name, shelf_copy.lookup_expr) == ("books__shelf", "tier__in")
    assert _filterset_walked_lookup(_CrossingShelfFilter, shelf_copy) == (
        "books__shelf__tier",
        "in",
    )
    assert (cycle_copy.field_name, cycle_copy.lookup_expr) == ("shelf__books__shelf", "tier__in")
    assert _filterset_walked_lookup(_CrossingBookFilter, cycle_copy) == (
        "shelf__books__shelf__tier",
        "in",
    )


def test_a_refused_crossing_lookup_names_the_pair_it_was_declared_with() -> None:
    """A crossing lookup Django resolves on no queryset is refused naming the declared pair."""

    class RefusedCrossing(FilterSet):
        tiers = ListFilter(field_name="shelf", lookup_expr="tier__bogus")

        class Meta:
            model = library_models.Book
            fields = ()

    with pytest.raises(
        ConfigurationError,
        match=r"'tiers' has field_name 'shelf' and lookup_expr 'tier__bogus'",
    ):
        _ = RefusedCrossing._filter_table()


@pytest.mark.parametrize(
    ("field_name", "lookup_expr"),
    [
        pytest.param("shelf_alias", "tier__in", id="queryset-alias-first-name"),
        pytest.param("tier_total", "in", id="annotation-first-name"),
        pytest.param("shelf", "in", id="no-hop-past-the-field-name"),
        pytest.param("shelf", "isnull", id="lookup-on-the-relation"),
    ],
)
def test_a_pair_crossing_no_relation_django_walks_is_read_as_declared(
    field_name: str,
    lookup_expr: str,
) -> None:
    """Only a ``lookup_expr`` Django walks as a path past ``field_name`` moves into it.

    A first name only the queryset holds (a ``FilteredRelation`` alias, an annotation)
    is refused by Django on a fresh query, so the pair is read as declared; so is one
    whose lookup applies to the field itself.
    """

    class Declared(FilterSet):
        f = ListFilter(field_name=field_name, lookup_expr=lookup_expr)

        class Meta:
            model = library_models.Book
            fields = ()

    assert _filterset_walked_lookup(Declared, Declared.declared_filters["f"]) == (
        field_name,
        lookup_expr,
    )


def test_a_crossing_pair_on_a_set_with_no_model_is_read_as_declared() -> None:
    """With no model there is no path to walk: the filter's own pair answers."""
    crossing = ListFilter(field_name="shelf", lookup_expr="tier__in")

    assert _filterset_walked_lookup(None, crossing) == ("shelf", "tier__in")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "key",
    ["publisher_is", "publishers_in", "control"],
)
def test_a_globalid_crossing_into_a_node_id_column_matches_its_joined_spelling(key: str) -> None:
    """``edition`` + ``publisher`` compares the publisher's ``relay.NodeID`` column.

    The target type's id is ``house_code``, so the predicate compiles on
    ``edition__publisher__house_code`` with the lookup applied where the walked path ends
    (``exact`` / ``in``), never the declared ``publisher`` tail, and matches the printing
    ``field_name="edition__publisher"`` matches. The target type keeps the default hook.
    """

    class PublisherNode(DjangoType):
        house_code: strawberry.relay.NodeID[str]

        class Meta:
            model = library_models.Publisher
            fields = ("id", "name", "house_code")
            interfaces = (strawberry.relay.Node,)

    class CrossingPrintingFilter(FilterSet):
        publisher_is = GlobalIDFilter(field_name="edition", lookup_expr="publisher")
        publishers_in = GlobalIDMultipleChoiceFilter(
            field_name="edition",
            lookup_expr="publisher__in",
        )
        control = GlobalIDFilter(field_name="edition__publisher")

        class Meta:
            model = library_models.Printing
            fields = ()

    class PrintingNode(DjangoType):
        class Meta:
            model = library_models.Printing
            fields = ("id", "run_size")
            interfaces = (strawberry.relay.Node,)
            filterset_class = CrossingPrintingFilter

    finalize_django_types()
    assert registry.get(library_models.Publisher) is PublisherNode
    assert registry.get(library_models.Printing) is PrintingNode
    houses = [
        library_models.Publisher.objects.create(name=name, house_code=code)
        for name, code in (("H", "H1"), ("J", "H2"))
    ]
    for index, house in enumerate(houses):
        edition = library_models.Edition.objects.create(
            isbn_13=f"978000000000{index}",
            publisher=house,
        )
        _ = library_models.Printing.objects.create(edition=edition, run_size=5 + index)
    # The model-label strategy names the publisher; its node id is the ``house_code``.
    node_id = strawberry.relay.to_base64("library.publisher", houses[1].house_code)
    value: object = [node_id] if key == "publishers_in" else node_id
    printings = library_models.Printing.objects.order_by("pk")
    filterset = CrossingPrintingFilter(data=QueryDict(mutable=True), queryset=printings)

    matched: QuerySet[library_models.Printing] = filterset.filters[key].filter(printings, value)

    assert [printing.run_size for printing in matched] == [6]


class _HopShelfFilter(FilterSet):
    """A model-backed target set for the declared-hop reads below."""

    class Meta:
        model = library_models.Shelf
        fields = ("code",)


class _HopModellessFilter(FilterSet):
    """A target set declaring no ``Meta.model``."""


class _HopBranchFilter(FilterSet):
    """The set declaring the ``shelves`` branch the declared-hop reads walk."""

    shelves = RelatedFilter(_HopShelfFilter, field_name="shelves")

    class Meta:
        model = library_models.Branch
        fields = ("name",)


def _declared_hop(
    *,
    owner: type[object] = _HopBranchFilter,
    related_obj: object = None,
    target: type[object] | None = _HopShelfFilter,
) -> DeclaredHop:
    """A declared ``shelves`` hop, its declaration ``_HopBranchFilter``'s unless one is given."""
    declaration = (
        _HopBranchFilter.related_filters["shelves"] if related_obj is None else related_obj
    )
    return DeclaredHop(owner, "shelves", declaration, target)


def test_a_declared_filter_hop_reads_its_declaring_set_and_relation() -> None:
    """A declared hop answers for its owner set, its ``RelatedFilter``, its relation and its model."""
    hop = _declared_hop()
    owner, declaration = sets_module._filter_declaration(hop)
    assert owner is _HopBranchFilter
    assert declaration is _HopBranchFilter.related_filters["shelves"]
    assert sets_module._hop_relation(hop) == "shelves"
    assert sets_module._hop_model(hop) is library_models.Shelf
    assert sets_module._hop_source_model((hop,), 0) is library_models.Branch


@pytest.mark.parametrize(
    "hop",
    [
        pytest.param(_declared_hop(owner=library_models.Branch), id="owner-not-a-filter-set"),
        pytest.param(_declared_hop(related_obj=object()), id="declaration-not-a-related-filter"),
    ],
)
def test_a_declared_filter_hop_off_the_filter_family_is_refused(hop: DeclaredHop) -> None:
    """A filter set's walk reads only ``RelatedFilter`` declarations on ``FilterSet`` classes."""
    with pytest.raises(TypeError):
        sets_module._filter_declaration(hop)
    with pytest.raises(TypeError):
        sets_module._hop_relation(hop)


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(None, id="unresolved"),
        pytest.param(library_models.Shelf, id="not-a-filter-set"),
    ],
)
def test_a_declared_hop_with_no_target_set_is_refused(target: type[object] | None) -> None:
    """A hop's target set is read only once the walk resolved it to a ``FilterSet``."""
    hop = _declared_hop(target=target)
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        sets_module._hop_model(hop)


def test_a_declared_hop_whose_target_set_has_no_model_is_refused() -> None:
    """A resolved branch target declares ``Meta.model``; one declaring none reaches no model."""
    hop = _declared_hop(target=_HopModellessFilter)
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        sets_module._hop_model(hop)


@pytest.mark.parametrize(
    "owner",
    [
        pytest.param(library_models.Branch, id="not-a-filter-set"),
        pytest.param(_HopModellessFilter, id="filter-set-without-model"),
    ],
)
def test_an_owner_of_a_walked_hop_with_no_model_is_refused(owner: type[object]) -> None:
    """The model a hop starts on is its owner set's ``Meta.model``; an owner with none has none."""
    hop = UndeclaredHop(owner, "shelves", library_models.Shelf, None)
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        sets_module._hop_source_model((hop,), 0)


def test_a_leaf_walking_no_hop_has_no_chain_to_apply() -> None:
    """Only a leaf ``_flat_leaf_walk`` reads or a projected copy reaches the relation-leaf path."""

    class BranchLeaves(FilterSet):
        by_pk = NumberFilter(field_name="pk")

        class Meta:
            model = library_models.Branch
            fields = ("name",)

    rows = library_models.Branch.objects.all()
    instance = BranchLeaves(data={}, queryset=rows)
    leaf = instance.filters["by_pk"]
    with pytest.raises(TypeError, match="expected an instance of _LeafChain, got NoneType"):
        instance._absent_leaf_applies(leaf, 1)
    with pytest.raises(TypeError, match="expected an instance of _LeafChain, got NoneType"):
        instance._apply_relation_leaf(rows, leaf, 1, supplied=True)


@pytest.mark.parametrize(
    ("parent_model", "field_name", "segment"),
    [
        (library_models.Book, "title__shelf", "title"),
        (library_models.Book, "shelf__nowhere", "nowhere"),
        (library_models.TaggedItem, "content_object", "content_object"),
    ],
    ids=["column", "missing", "generic-foreign-key"],
)
def test_branch_declared_over_a_non_relation_path_is_refused_at_expansion(
    parent_model: type[django_models.Model],
    field_name: str,
    segment: str,
) -> None:
    """A ``RelatedFilter`` whose ``field_name`` crosses a non-relation fails when the expansion builds.

    The check reads the parent model only: the unresolvable string target is
    never looked up.
    """
    parent = type(
        "Parent",
        (FilterSet,),
        {
            "misdeclared": RelatedFilter("NoSuchFilterSet", field_name=field_name),
            "Meta": type("Meta", (), {"model": parent_model, "fields": {"id": ["exact"]}}),
        },
    )
    with pytest.raises(
        ConfigurationError,
        match=rf"RelatedFilter 'misdeclared' has field_name '{field_name}', but '{segment}' is not",
    ):
        parent.get_filters()


def _branch_parent(
    parent_model: type[django_models.Model],
    field_name: str,
    child_model: type[django_models.Model],
    child_field: str = "id",
) -> type[FilterSet]:
    """A ``parent_model`` set declaring ``branch = RelatedFilter(<set on child_model>, field_name)``."""
    child = type(
        "Child",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": child_model, "fields": {child_field: ["exact"]}})},
    )
    return type(
        "Parent",
        (FilterSet,),
        {
            "branch": RelatedFilter(child, field_name=field_name),
            "Meta": type("Meta", (), {"model": parent_model, "fields": {"id": ["exact"]}}),
        },
    )


@pytest.mark.parametrize(
    (
        "parent_model",
        "field_name",
        "child_model",
        "reached",
    ),
    [
        (
            library_models.Book,
            "shelf",
            library_models.Genre,
            library_models.Shelf,
        ),
        (
            library_models.Book,
            "genres",
            library_models.Shelf,
            library_models.Genre,
        ),
        (
            library_models.Book,
            "loans",
            library_models.Patron,
            library_models.Loan,
        ),
        (
            library_models.Venue,
            "lendingdesk",
            library_models.Venue,
            library_models.LendingDesk,
        ),
        (
            library_models.LendingDesk,
            "selfservedesk",
            library_models.LendingDesk,
            library_models.SelfServeDesk,
        ),
        (
            library_models.LendingDesk,
            "selfservedesk",
            library_models.Venue,
            library_models.SelfServeDesk,
        ),
        (
            _CrLamp,
            "kiosk",
            _CrDesk,
            _CrKioskDesk,
        ),
        (
            _CrLamp,
            "spare_kiosk",
            _CrDesk,
            _CrKioskDesk,
        ),
        (
            _CrLamp,
            "kiosks",
            _CrDesk,
            _CrKioskDesk,
        ),
        (
            _CrLamp,
            "desk",
            _CrOwnKeyDesk,
            _CrDesk,
        ),
        (
            _CrLamp,
            "spare_desk",
            _CrOwnKeyDesk,
            _CrDesk,
        ),
        (
            _CrLamp,
            "desks",
            _CrOwnKeyDesk,
            _CrDesk,
        ),
        (
            _CrDeskNote,
            "note_desk",
            _CrNoteRoot,
            _CrNoteDesk,
        ),
        (
            _CrLooseLamp,
            "loose_kiosk",
            _CrDesk,
            _CrKioskDesk,
        ),
        (
            _CrLooseLamp,
            "loose_kiosks",
            _CrDesk,
            _CrKioskDesk,
        ),
        (
            _CrLooseLamp,
            "object_kiosk",
            _CrDesk,
            _CrKioskDesk,
        ),
    ],
    ids=[
        "unrelated-forward",
        "unrelated-many-to-many",
        "unrelated-reverse",
        "mti-ancestor-across-a-reverse-link",
        "mti-parent-across-a-reverse-link",
        "mti-grandparent-across-a-reverse-link",
        "mti-ancestor-without-the-foreign-key-to-field",
        "mti-ancestor-without-the-one-to-one-to-field",
        "mti-ancestor-without-the-many-to-many-to-field",
        "mti-descendant-keyed-off-its-parent-link-by-foreign-key",
        "mti-descendant-keyed-off-its-parent-link-by-one-to-one",
        "mti-descendant-keyed-off-its-parent-link-by-many-to-many",
        "mti-ancestor-across-a-reverse-generic-relation",
        "mti-ancestor-across-an-unconstrained-foreign-key",
        "mti-ancestor-across-an-unconstrained-many-to-many",
        "mti-ancestor-across-a-foreign-object",
    ],
)
def test_branch_whose_target_set_model_the_relation_cannot_correlate_is_refused(
    parent_model: type[django_models.Model],
    field_name: str,
    child_model: type[django_models.Model],
    reached: type[django_models.Model],
) -> None:
    """A target set keyed on a model whose rows the relation's columns do not name fails at expansion.

    The branch correlates the target set's rows by the relation's own link
    columns (``optimizer/predicates.py::correlates_related_rows``): on an
    unrelated model, on an MTI ancestor lacking a column the target declares,
    or on an MTI descendant whose key is not its parent link, those columns
    hold other rows' values, and across a reverse link an ancestor's row
    matches itself whether or not a target row extends it. A reverse
    ``GenericRel``'s ``object_id`` is no foreign key, so it proves no target row
    exists either: an ancestor row would answer for a note no target row backs.
    Nor does a key the database does not enforce (``db_constraint=False``, a
    ``ForeignObject``): it may name an ancestor row no target row extends.
    """
    parent = _branch_parent(parent_model, field_name, child_model)
    with pytest.raises(
        ConfigurationError,
        match=(
            rf"FilterSet Parent: RelatedFilter 'branch' has field_name '{field_name}', "
            rf"which reaches {reached.__qualname__}, but its target FilterSet Child is "
            rf"keyed on {child_model.__qualname__}\."
        ),
    ):
        parent.get_filters()


def test_branch_whose_target_set_declares_no_model_is_refused() -> None:
    """A target set with no ``Meta.model`` has no rows to correlate, so the expansion refuses it."""
    child = type("Child", (FilterSet,), {"name": CharFilter(field_name="name")})
    parent = type(
        "Parent",
        (FilterSet,),
        {
            "branch": RelatedFilter(child, field_name="shelf"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Book, "fields": {"id": ["exact"]}},
            ),
        },
    )
    with pytest.raises(
        ConfigurationError,
        match=r"which reaches Shelf, but its target FilterSet Child declares no Meta\.model\.",
    ):
        parent.get_filters()


@pytest.mark.parametrize(
    ("parent_model", "field_name", "child_model"),
    [
        (library_models.Book, "shelf", library_models.Shelf),
        (library_models.RepairTicket, "venue", library_models.OpenVenue),
        (library_models.BranchSignage, "branch", library_models.Branch),
        (library_models.BranchSignage, "branch", library_models.ProxyBranch),
        (library_models.RepairTicket, "venue", library_models.LendingDesk),
        (library_models.RepairTicket, "venue", library_models.SelfServeDesk),
        (library_models.VenueSponsor, "venues", library_models.LendingDesk),
        (library_models.SelfServeDesk, "lendingdesk_ptr", library_models.Venue),
        (_CrLooseLamp, "kiosk", _CrDesk),
        (_CrLooseLamp, "kiosks", _CrDesk),
    ],
    ids=[
        "the-target",
        "proxy-of-the-target",
        "concrete-model-of-a-proxy-target",
        "sibling-proxy-of-a-proxy-target",
        "mti-child",
        "mti-grandchild",
        "mti-child-across-a-many-to-many",
        "mti-ancestor-across-a-forward-link",
        "mti-ancestor-across-an-enforced-foreign-key",
        "mti-ancestor-across-an-enforced-many-to-many",
    ],
)
def test_branch_whose_target_set_model_the_relation_correlates_expands(
    parent_model: type[django_models.Model],
    field_name: str,
    child_model: type[django_models.Model],
) -> None:
    """The target, a proxy on its table, an MTI descendant, or a forward link's MTI ancestor expands."""
    parent = _branch_parent(parent_model, field_name, child_model)
    assert "branch__id" in parent.get_filters()


@pytest.mark.django_db
def test_consumer_qs_override_runs_inside_a_logical_arm() -> None:
    """A ``FilterSet.qs`` override (django-filter's seam) shapes a logical arm as it does the root.

    The override keeps only worn shelves when the input names ``worn_only``; a
    ``worn_only`` filter that itself returns its queryset unchanged still makes
    ``not: { worn_only }`` the complement of the worn shelves.
    """

    class WornOnlyShelfFilter(FilterSet):
        worn_only = CharFilter(method="keep_all")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        def keep_all(
            self,
            queryset: QuerySet[library_models.Shelf],
            _name: str,
            _value: object,
        ) -> QuerySet[library_models.Shelf]:
            return queryset

        @property
        @override
        def qs(self) -> QuerySet[library_models.Shelf]:
            rows = super().qs
            if self.form.cleaned_data.get("worn_only"):
                rows = rows.filter(condition="worn")
            return rows

    WornOnlyShelfFilter.get_filters()
    branch = library_models.Branch.objects.create(name="North", city="Boston")
    good = library_models.Shelf.objects.create(
        code="G",
        topic="t",
        branch=branch,
        condition="good",
    )
    library_models.Shelf.objects.create(code="W", topic="t", branch=branch, condition="worn")

    kept = _applied(
        WornOnlyShelfFilter,
        {"not_": {"worn_only": "y"}},
        library_models.Shelf.objects.all(),
    )

    assert kept == {saved_pk(good)}


@pytest.mark.django_db
def test_an_unbound_set_is_invalid_and_holds_no_error_as_django_filters_is() -> None:
    """An unbound set answers ``is_valid()`` and ``errors`` without reading a cleaned form.

    The set's ``is_valid()`` and ``errors`` settle a value waiting for the queryset its own
    ``filter_queryset`` receives (``FilterSet._settle_late_comparisons``) only on a bound
    form: an unbound one carries no value and its form no ``cleaned_data``. No live driver
    asks an unbound set (django-filter's ``FilterView`` reads ``is_bound`` first, DRF's
    backend always binds the query string), so this is a package row.
    """

    class LateCountFilter(FilterSet):
        children_span = RangeFilter(field_name="children_count", lookup_expr="range")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = ()

        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            return super().filter_queryset(queryset.annotate(children_count=Count("children")))

    unbound = LateCountFilter(queryset=scalar_models.ScalarSpecimen.objects.all())

    assert unbound.is_valid() is False
    assert unbound.errors == {}


def _book_genre_book_parent(*, customize_child: bool) -> type[FilterSet]:
    """``BookParent.genres -> GenreChild.books -> BookChild``; ``GenreChild`` declares an excluding leaf.

    With ``customize_child`` the genre set overrides ``__init__``, so every
    expanded genre leaf is a ``ProjectedChildFilter``; without it the excluding
    leaf expands as a plain copy walking both hops.
    """

    class BookChild(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    def filter_named(
        _self: FilterSet,
        queryset: QuerySet[library_models.Genre],
        _name: str,
        value: object,
    ) -> QuerySet[library_models.Genre]:
        return queryset.filter(name=value)

    attrs: dict[str, object] = {
        "books": RelatedFilter(BookChild, field_name="books"),
        "without_book_titled": CharFilter(field_name="books__title", exclude=True),
        "subtitle_missing": BooleanFilter(field_name="books__subtitle", lookup_expr="isnull"),
        "named_by_method": CharFilter(field_name="name", method="filter_named", exclude=True),
        "filter_named": filter_named,
        "Meta": type("Meta", (), {"model": library_models.Genre, "fields": {"name": ["exact"]}}),
    }
    if customize_child:

        def _forwarding_init(
            self: FilterSet,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            FilterSet.__init__(self, data=data, queryset=queryset, request=request, prefix=prefix)

        attrs["__init__"] = _forwarding_init
    genre_child = type("GenreChild", (FilterSet,), attrs)

    class BookParent(FilterSet):
        genres = RelatedFilter(genre_child, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    BookParent.get_filters()
    return BookParent


@pytest.mark.parametrize("customize_child", [True, False], ids=["projected", "expanded"])
@pytest.mark.parametrize("leaf", ["genres__without_book_titled", "genres__subtitle_missing"])
def test_child_customization_selects_the_projected_leaf_class(
    leaf: str,
    *,
    customize_child: bool,
) -> None:
    """The copied leaf class records child customization, which the wire cannot distinguish.

    ``test_relation_authority_worlds_api.py`` owns the exclusion/null-extension payloads.
    """
    _hide(library_models.Book, circulation_status="repair")
    _hide(library_models.Genre, name__startswith="secret")
    parent = _book_genre_book_parent(customize_child=customize_child)
    assert isinstance(parent.get_filters()[leaf], ProjectedChildFilter) is customize_child


def _own_filter_sets() -> dict[type[django_models.Model], type[FilterSet]]:
    """Filter sets whose leaves hold a ``filter`` of their own, keyed by root model.

    ``Loan`` reaches ``Patron`` and ``Book`` to-one; ``Shelf`` reaches ``Book``
    to-many and declares ``book_titled`` on the same path beside the branch;
    ``Genre`` reaches ``Book`` many-to-many; ``Book`` filters its own column.
    """
    _register_plain_types(library_models.Patron)

    class PatronChild(FilterSet):
        email = _OwnFilterCharFilter("email")

        class Meta:
            model = library_models.Patron
            fields = []

    class BookChild(FilterSet):
        titled = _OwnFilterCharFilter("title")
        not_titled = _OwnFilterCharFilter("title", exclude=True)
        subtitle_missing = _OwnFilterBooleanFilter("subtitle", lookup_expr="isnull")

        class Meta:
            model = library_models.Book
            fields = []

    class LoanParent(FilterSet):
        patron = RelatedFilter(PatronChild, field_name="patron")
        book = RelatedFilter(BookChild, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = []

    class ShelfParent(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")
        book_titled = _OwnFilterCharFilter("books__title")

        class Meta:
            model = library_models.Shelf
            fields = []

    class GenreParent(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")

        class Meta:
            model = library_models.Genre
            fields = []

    return {
        library_models.Loan: LoanParent,
        library_models.Shelf: ShelfParent,
        library_models.Genre: GenreParent,
        library_models.Book: BookChild,
    }


class _OwnFilterRow(NamedTuple):
    """One own callable's root, declared name and projection class."""

    root: type[django_models.Model]
    filter_input: dict[str, object]
    projected: bool


_OWN_FILTER_ROWS = {
    "child-to-one": _OwnFilterRow(library_models.Loan, {"patron__email": "p1@x"}, projected=True),
    "child-to-one-over-a-hidden-row": _OwnFilterRow(
        library_models.Loan,
        {"book__titled": "x"},
        projected=True,
    ),
    "child-to-many": _OwnFilterRow(library_models.Shelf, {"books__titled": "x"}, projected=True),
    "parent-declared-beside-the-branch": _OwnFilterRow(
        library_models.Shelf,
        {"book_titled": "x"},
        projected=False,
    ),
    "child-to-one-exclude": _OwnFilterRow(
        library_models.Loan,
        {"book__not_titled": "x"},
        projected=True,
    ),
    "child-to-many-exclude": _OwnFilterRow(
        library_models.Shelf,
        {"books__not_titled": "x"},
        projected=True,
    ),
    "child-to-many-isnull-null-extends": _OwnFilterRow(
        library_models.Shelf,
        {"books__subtitle_missing": True},
        projected=True,
    ),
    "child-many-to-many-exclude": _OwnFilterRow(
        library_models.Genre,
        {"books__not_titled": "x"},
        projected=True,
    ),
    "child-many-to-many-isnull-null-extends": _OwnFilterRow(
        library_models.Genre,
        {"books__subtitle_missing": True},
        projected=True,
    ),
    "flat": _OwnFilterRow(library_models.Book, {"titled": "x"}, projected=False),
}


@pytest.mark.parametrize("shape", list(_OWN_FILTER_ROWS))
def test_instance_owned_filter_templates_keep_their_projection_class(shape: str) -> None:
    """An instance-owned child callable becomes projected; an own filter on the parent does not.

    Payloads, exclusion and null extension are owned by
    ``examples/fakeshop/test_query/test_projected_owned_filters_api.py::test_own_callable_keeps_its_owner_exclusion_and_null_extension_on_each_executor``.
    """
    _hide(library_models.Book, circulation_status="repair")
    sets = _own_filter_sets()
    row = _OWN_FILTER_ROWS[shape]
    filterset = sets[row.root]
    leaf = filterset.get_filters()[next(iter(row.filter_input))]
    assert isinstance(leaf, ProjectedChildFilter) is row.projected


class _RawOwnFilterGlobalIDFilter(GlobalIDFilter):
    """A ``GlobalIDFilter`` whose ``__init__`` stores its own ``filter``, binding the raw value."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name=field_name)
        self.filter = self._raw_filter

    def _raw_filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return qs.filter(title=value)


class _DecodingOwnFilterGlobalIDFilter(GlobalIDFilter):
    """A ``GlobalIDFilter`` whose ``__init__`` stores its own ``filter``, delegating to the decode."""

    def __init__(self, field_name: str) -> None:
        super().__init__(field_name=field_name)
        self.filter = self._decoding_filter

    def _decoding_filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return GlobalIDFilter.filter(self, qs, value)


def _book_ids_by_raw_title(
    queryset: QuerySet[library_models.Book],
    _name: str,
    value: object,
) -> QuerySet[library_models.Book]:
    """A ``method=`` body binding a GlobalID filter's value undecoded."""
    return queryset.filter(title=value)


def _global_id_child(kind: str) -> GlobalIDFilter:
    """The ``gid`` filter of a ``Book`` child set: a ``method=``, an own ``filter``, or plain."""
    if kind == "method":
        return GlobalIDFilter(field_name="id", method=_book_ids_by_raw_title)
    if kind == "own-raw":
        return _RawOwnFilterGlobalIDFilter("id")
    if kind == "own-decoding":
        return _DecodingOwnFilterGlobalIDFilter("id")
    return GlobalIDFilter(field_name="id")


@pytest.mark.parametrize(
    "kind",
    [
        "method",
        "own-raw",
        "own-decoding",
        "plain",
    ],
)
def test_global_id_child_callables_select_the_projected_filter_class(
    kind: str,
) -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_projected_owned_filters_api.py``.
    """
    _register_plain_types(library_models.Book)

    class BookChild(FilterSet):
        gid = _global_id_child(kind)

        class Meta:
            model = library_models.Book
            fields = []

    class ShelfParent(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = []

    assert isinstance(ShelfParent.get_filters()["books__gid"], ProjectedChildFilter) is (
        kind != "plain"
    )


def _desk_ticket_parent() -> type[FilterSet]:
    """``TicketParent.desk`` targets ``Venue`` (``field_name="venue"``) with a child set on ``LendingDesk``.

    ``LendingDesk`` is a multi-table-inheritance child of ``Venue``, so the
    expanded ``desk__window_count`` leaf reads ``venue__lendingdesk__window_count``:
    the relation continued down the parent link to the child set's rows.
    """

    class DeskChild(FilterSet):
        class Meta:
            model = library_models.LendingDesk
            fields = {"window_count": ["exact"]}

    class TicketParent(FilterSet):
        desk = RelatedFilter(DeskChild, field_name="venue")

        class Meta:
            model = library_models.RepairTicket
            fields = {"code": ["exact"]}

    TicketParent.get_filters()
    return TicketParent


def test_a_flat_copy_into_a_descendant_set_is_published_under_its_declaration_spelling() -> None:
    """The copy reads the child's rows down the parent link; the input types its declared path.

    ``desk__window_count`` carries ``venue__lendingdesk__window_count`` and is published
    as a copy under ``venue__window_count``, the path the declaration spells; the
    ticket set's own ``code`` is published as itself.
    """
    parent = _desk_ticket_parent()
    leaf = parent.base_filters["desk__window_count"]

    published = parent._published_filter(leaf)

    assert leaf.field_name == "venue__lendingdesk__window_count"
    assert published is not leaf
    assert published.field_name == "venue__window_count"
    assert parent._published_filter(parent.base_filters["code"]) is parent.base_filters["code"]


def test_a_flat_copy_through_two_descendant_branches_is_published_under_both_declarations() -> (
    None
):
    """Each branch's continuation down the parent links leaves the published spelling.

    ``venue`` into a kiosk set whose ``lead_ticket`` reaches a ticket set whose
    ``venue`` is a kiosk set again: the copy reads both continuations and is published
    as ``venue__lead_ticket__venue__window_count``.
    """

    class InnerKiosk(FilterSet):
        class Meta:
            model = library_models.SelfServeDesk
            fields = {"window_count": ["exact"]}

    class InnerTicket(FilterSet):
        venue = RelatedFilter(InnerKiosk, field_name="venue")

        class Meta:
            model = library_models.RepairTicket
            fields = {"code": ["exact"]}

    class OuterKiosk(FilterSet):
        lead_ticket = RelatedFilter(InnerTicket, field_name="lead_ticket")

        class Meta:
            model = library_models.SelfServeDesk
            fields = {"kiosk_code": ["exact"]}

    class OuterTicket(FilterSet):
        venue = RelatedFilter(OuterKiosk, field_name="venue")

        class Meta:
            model = library_models.RepairTicket
            fields = {"code": ["exact"]}

    leaf = OuterTicket._filter_table()["venue__lead_ticket__venue__window_count"]

    assert leaf.field_name == (
        "venue__lendingdesk__selfservedesk__lead_ticket__venue__lendingdesk__selfservedesk"
        "__window_count"
    )
    assert OuterTicket._published_filter(leaf).field_name == (
        "venue__lead_ticket__venue__window_count"
    )


def test_a_flat_copy_an_override_rebinds_off_its_branch_is_published_as_rebound() -> None:
    """A ``get_filters()`` override moving a copy off its branch's path keeps the copy's own path.

    The rebound ``field_name`` no longer starts with the path the branch reads rows
    by, so no declaration spells it and the copy is published as it is.
    """

    class DeskChild(FilterSet):
        class Meta:
            model = library_models.LendingDesk
            fields = {"window_count": ["exact"]}

    class RebindingTicket(FilterSet):
        desk = RelatedFilter(DeskChild, field_name="venue")

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = OrderedDict(super().get_filters())
            # The metaclass's first read is unexpanded: no copy is published yet.
            if "desk__window_count" in filters:
                filters["desk__window_count"].field_name = "code"
            return filters

        class Meta:
            model = library_models.RepairTicket
            fields = {"code": ["exact"]}

    leaf = RebindingTicket._filter_table()["desk__window_count"]

    assert leaf.field_name == "code"

    assert RebindingTicket._published_filter(leaf) is leaf


def test_omitted_mti_child_leaf_runs_no_visibility_hook() -> None:
    """An empty child value derives no hook; HTTP owns ancestor/descendant payloads and SQL."""
    calls: list[object] = []

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.LendingDesk],
        info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.LendingDesk]:
        calls.append(info)
        return queryset.exclude(name__startswith="secret")

    type(
        "LendingDeskHidingType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.LendingDesk}),
            "get_queryset": classmethod(get_queryset),
        },
    )
    parent = _desk_ticket_parent()
    parent.apply_sync(
        {"desk__window_count": None},
        library_models.RepairTicket.objects.all(),
        _make_info(),
    )
    assert calls == []


class _GateProbeRequest(HttpRequest):
    """An ``HttpRequest`` carrying the probe slots the gate tests hang on it."""

    denied: bool
    fired: set[str]


def test_a_customized_child_walking_its_branch_expands_as_a_projected_leaf() -> None:
    """Only private metadata or callback observations remain here.

    Live sibling: ``examples/fakeshop/test_query/test_filter_consumer_contracts_api.py``.
    """
    _register_plain_types(library_models.Genre, library_models.Book)

    class BookChild(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class GenreChild(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")
        named = CharFilter(field_name="books__title")

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        def check_books_permission(self, request: object) -> None:
            if getattr(request, "denied", False):
                raise GraphQLError("books denied")

    class BookParent(FilterSet):
        genres = RelatedFilter(GenreChild, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    BookParent.get_filters()
    assert isinstance(BookParent.get_filters()["genres__named"], ProjectedChildFilter)


def _gate(label: str) -> Callable[[FilterSet, _GateProbeRequest], None]:
    """A ``check_*_permission`` that records ``label`` on the request it is handed."""

    def check(_self: FilterSet, request: _GateProbeRequest) -> None:
        request.fired.add(label)

    return check


def _fired_gates(
    filterset: type[FilterSet],
    filter_input: object,
    root: QuerySet[django_models.Model],
) -> set[str]:
    """The labels of every gate ``filterset.apply_sync`` fires for ``filter_input``."""
    request = _GateProbeRequest()
    request.fired = set()
    list(filterset.apply_sync(filter_input, root, _make_info(request)))
    return request.fired


def _gate_recording_branch_parent(branch_attr: str) -> type[FilterSet]:
    """``BranchParent.<branch_attr>`` over ``shelves``; every set records each gate it fires."""
    _register_plain_types(library_models.Shelf)

    class ShelfChild(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"id": ["exact", "isnull"], "code": ["exact", "isnull"]}

        check_id_permission = _gate("Shelf.id")
        check_code_permission = _gate("Shelf.code")

    def code_by_method(
        _self: FilterSet,
        queryset: QuerySet[library_models.Branch],
        _name: str,
        value: object,
    ) -> QuerySet[library_models.Branch]:
        return queryset.filter(shelves__code=value)

    declared = {
        "has_code": CharFilter(field_name="shelves__code"),
        "not_code": CharFilter(field_name="shelves__code", exclude=True),
        "code_missing": BooleanFilter(field_name="shelves__code", lookup_expr="isnull"),
        "no_shelf": BooleanFilter(field_name="shelves", lookup_expr="isnull"),
        "shelf_is": NumberFilter(field_name="shelves"),
        "code_by_method": CharFilter(field_name="shelves__code", method="filter_code"),
        "code_by_own_filter": _OwnFilterCharFilter("shelves__code"),
    }
    attrs = {
        branch_attr: RelatedFilter(ShelfChild, field_name="shelves"),
        **declared,
        "filter_code": code_by_method,
        f"check_{branch_attr}_permission": _gate(f"Branch.{branch_attr}"),
        "Meta": type("Meta", (), {"model": library_models.Branch, "fields": {"name": ["exact"]}}),
    }
    for name in declared:
        attrs[f"check_{name}_permission"] = _gate(f"Branch.{name}")
    parent = type("BranchParent", (FilterSet,), attrs)
    parent.get_filters()
    return parent


@pytest.mark.django_db
@pytest.mark.parametrize(
    "branch_attr",
    ["shelves", "visible_shelves"],
    ids=["same-name", "renamed"],
)
@pytest.mark.parametrize(
    ("leaf", "value", "twin"),
    [
        ("has_code", "x", {"code": "x"}),
        ("not_code", "x", {"code": "x"}),
        ("code_missing", True, {"code": {"is_null": True}}),
        ("no_shelf", True, {"id": {"is_null": True}}),
        ("shelf_is", 1, {"id": 1}),
    ],
    ids=[
        "positive",
        "exclude",
        "isnull",
        "key-isnull",
        "key-membership",
    ],
)
def test_declared_walked_leaf_fires_exactly_its_nested_twins_gates_plus_its_own(
    branch_attr: str,
    leaf: str,
    value: object,
    twin: dict[str, object],
) -> None:
    """A declared leaf walking a branch fires the twin's branch AND target field gates, plus its own."""
    parent = _gate_recording_branch_parent(branch_attr)
    root = library_models.Branch.objects.all()
    flat = _fired_gates(parent, {leaf: value}, root)
    nested = _fired_gates(parent, {branch_attr: {"some": twin}}, root)
    assert nested
    assert flat == nested | {f"Branch.{leaf}"}


@pytest.mark.django_db
@pytest.mark.parametrize("leaf", ["code_by_method", "code_by_own_filter"], ids=["method", "own"])
def test_parent_method_filter_fires_only_its_own_gate(leaf: str) -> None:
    """A parent filter holding a ``filter`` of its own owns its scoping, walking no branch or twin gate.

    ``method=`` installs one; ``code_by_own_filter``'s ``__init__`` stores another.
    """
    parent = _gate_recording_branch_parent("shelves")
    fired = _fired_gates(parent, {leaf: "x"}, library_models.Branch.objects.all())
    assert fired == {f"Branch.{leaf}"}


def _gate_recording_genre_parent(branch_attr: str, *, customize_child: bool) -> type[FilterSet]:
    """``BookParent.<branch_attr>`` over ``genres``; every set records each gate it fires.

    ``GenreChild`` declares ``named`` and ``title_missing`` walking its own
    ``books`` branch beside its generated ``name``. When ``customize_child`` it
    overrides ``__init__``, so the parent projects its filters
    (``ProjectedChildFilter``) instead of rebinding them.
    """
    _register_plain_types(library_models.Genre, library_models.Book)

    class BookChild(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        check_title_permission = _gate("Book.title")

    class GenreChild(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")
        named = CharFilter(field_name="books__title")
        title_missing = BooleanFilter(field_name="books__title", lookup_expr="isnull")

        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

        check_books_permission = _gate("Genre.books")
        check_named_permission = _gate("Genre.named")
        check_title_missing_permission = _gate("Genre.title_missing")
        check_name_permission = _gate("Genre.name")

    class CustomizedGenreChild(GenreChild):
        def __init__(
            self,
            data: QueryDict | dict[str, object] | None = None,
            queryset: QuerySet[django_models.Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    attrs: dict[str, object] = {
        branch_attr: RelatedFilter(
            CustomizedGenreChild if customize_child else GenreChild,
            field_name="genres",
        ),
        f"check_{branch_attr}_permission": _gate(f"Book.{branch_attr}"),
        "Meta": type("Meta", (), {"model": library_models.Book, "fields": {"title": ["exact"]}}),
    }
    return type("BookParent", (FilterSet,), attrs)


#: Each ``GenreChild`` leaf of ``_gate_recording_genre_parent``: its value and the
#: gates it fires supplied on ``GenreChild``, its own and its walk's.
_GENRE_CHILD_LEAVES = {
    "walking": ("named", "x", {"Genre.named", "Genre.books", "Book.title"}),
    "isnull-walking": (
        "title_missing",
        True,
        {"Genre.title_missing", "Genre.books", "Book.title"},
    ),
    "plain": ("name", "x", {"Genre.name"}),
}


@pytest.mark.django_db
@pytest.mark.parametrize("leaf_case", list(_GENRE_CHILD_LEAVES))
@pytest.mark.parametrize("customize_child", [True, False], ids=["projected", "expanded"])
@pytest.mark.parametrize("branch_attr", ["genres", "aliased_genres"], ids=["same-name", "renamed"])
def test_child_set_leaf_reached_flat_fires_exactly_its_nested_twins_gates(
    branch_attr: str,
    leaf_case: str,
    *,
    customize_child: bool,
) -> None:
    """A child set's leaf reached flat fires the branch gate, the child filter's gate and its own walk's.

    Projected (the child overrides ``__init__``) or expanded as a plain copy,
    under a branch named as its relation or renamed (``aliased_genres`` over
    ``genres``, whose flat key spells no relation), the flat leaf fires the
    same gates as ``<branch>: {some: {<child filter>: ...}}``.
    """
    child_name, value, child_gates = _GENRE_CHILD_LEAVES[leaf_case]
    parent = _gate_recording_genre_parent(branch_attr, customize_child=customize_child)
    leaf = f"{branch_attr}__{child_name}"
    assert isinstance(parent.get_filters()[leaf], ProjectedChildFilter) is customize_child
    root = library_models.Book.objects.all()
    expected = {f"Book.{branch_attr}", *child_gates}
    nested = {branch_attr: {"some": {child_name: value}}}
    assert _fired_gates(parent, nested, root) == expected
    assert _fired_gates(parent, {leaf: value}, root) == expected


def _rekeyed(
    parent: type[FilterSet],
    *,
    rename: bool,
    fresh: bool,
    branch_attr: str | None = None,
) -> type[FilterSet]:
    """``parent`` under a ``get_filters()`` override reshaping its expanded child leaves.

    Each ``_GENRE_CHILD_LEAVES`` copy of ``branch_attr`` (``parent``'s one
    branch when ``None``) is held under ``alias_<child name>`` when
    ``rename``, and every filter is a deep copy of the one ``super()`` returns
    when ``fresh``.
    """
    if branch_attr is None:
        (branch_attr,) = parent.related_filters
    aliases = {
        f"{branch_attr}__{child_name}": f"alias_{child_name}"
        for child_name, _value, _gates in _GENRE_CHILD_LEAVES.values()
    }

    class Rekeyed(parent):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return OrderedDict(
                (
                    aliases.get(name, name) if rename else name,
                    copy.deepcopy(filter_instance) if fresh else filter_instance,
                )
                for name, filter_instance in super().get_filters().items()
            )

    return Rekeyed


@pytest.mark.django_db
@pytest.mark.parametrize("leaf_case", list(_GENRE_CHILD_LEAVES))
@pytest.mark.parametrize("customize_child", [True, False], ids=["projected", "expanded"])
@pytest.mark.parametrize("branch_attr", ["genres", "aliased_genres"], ids=["same-name", "renamed"])
@pytest.mark.parametrize(
    ("rename", "fresh"),
    [(False, True), (True, True), (True, False)],
    ids=["deep-copies", "deep-copies-rekeyed", "rekeyed"],
)
def test_a_get_filters_override_keeps_each_copy_gated_as_its_nested_twin(
    branch_attr: str,
    leaf_case: str,
    *,
    customize_child: bool,
    rename: bool,
    fresh: bool,
) -> None:
    """Copies a ``get_filters()`` override deep-copies or holds under keys of its own keep their gates.

    Each copy carries the child filter it stands for, so whatever key holds it
    and however often it is copied, it fires the branch gate and the child
    filter's gates, as ``<branch>: {some: {<child filter>: ...}}`` does.
    """
    child_name, value, child_gates = _GENRE_CHILD_LEAVES[leaf_case]
    parent = _rekeyed(
        _gate_recording_genre_parent(branch_attr, customize_child=customize_child),
        rename=rename,
        fresh=fresh,
    )
    leaf = f"alias_{child_name}" if rename else f"{branch_attr}__{child_name}"
    assert isinstance(parent.get_filters()[leaf], ProjectedChildFilter) is customize_child
    root = library_models.Book.objects.all()
    expected = {f"Book.{branch_attr}", *child_gates}
    nested = {branch_attr: {"some": {child_name: value}}}
    assert _fired_gates(parent, nested, root) == expected
    assert _fired_gates(parent, {leaf: value}, root) == expected


@pytest.mark.django_db
@pytest.mark.parametrize("leaf_case", list(_GENRE_CHILD_LEAVES))
@pytest.mark.parametrize("customize_child", [True, False], ids=["projected", "expanded"])
@pytest.mark.parametrize("branch_attr", ["genres", "aliased_genres"], ids=["same-name", "renamed"])
def test_a_leaf_reached_flat_across_two_hops_fires_its_fully_nested_twins_gates(
    branch_attr: str,
    leaf_case: str,
    *,
    customize_child: bool,
) -> None:
    """``lent__<branch>__<child filter>`` fires both branch gates and the child filter's gates.

    ``LoanParent.lent`` hops over ``book`` under a name of its own and expands
    ``BookParent``'s copy again, so the flat leaf answers as
    ``lent: {<branch>: {some: {<child filter>: ...}}}`` does.
    """
    child_name, value, child_gates = _GENRE_CHILD_LEAVES[leaf_case]
    book_parent = _gate_recording_genre_parent(branch_attr, customize_child=customize_child)
    _register_plain_types(library_models.Loan)

    class LoanParent(FilterSet):
        lent = RelatedFilter(book_parent, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

        check_lent_permission = _gate("Loan.lent")

    root = library_models.Loan.objects.all()
    expected = {"Loan.lent", f"Book.{branch_attr}", *child_gates}
    nested = {"lent": {branch_attr: {"some": {child_name: value}}}}
    assert _fired_gates(LoanParent, nested, root) == expected
    flat = {f"lent__{branch_attr}__{child_name}": value}
    assert _fired_gates(LoanParent, flat, root) == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("borrower_branch", "borrower_gates"),
    [(False, {"Borrower.aliased"}), (True, {"Borrower.aliased", "Borrower.genres"})],
    ids=["no-branch", "branch-to-another-set"],
)
def test_a_borrowed_expanded_copy_is_its_borrowers_own_filter(
    *,
    borrower_branch: bool,
    borrower_gates: set[str],
) -> None:
    """A set declaring another set's expanded copy gates it as its own filter; the donor keeps its gates.

    ``Borrower.aliased`` is the object ``BookParent.get_filters()`` holds as
    ``genres__named``. ``Borrower`` expands no ``genres`` branch into
    ``GenreChild`` (it declares none, or one into another set), so the copy
    fires its own gate and the walk of its ``field_name`` on ``Borrower``,
    never ``GenreChild``'s. ``Borrower`` declares a deep copy of it, so the
    donor's object keeps its own records and ``BookParent``'s flat leaf still
    fires its nested twin's gates.
    """
    donor = _gate_recording_genre_parent("genres", customize_child=False)
    borrowed = donor.get_filters()["genres__named"]
    donor_expansion = _expansion_record(borrowed)
    assert filter_generation_provenance(borrowed) is not None
    assert donor_expansion is not None

    class OtherGenreChild(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    attrs: dict[str, object] = {
        "aliased": borrowed,
        "check_aliased_permission": _gate("Borrower.aliased"),
        "check_genres_permission": _gate("Borrower.genres"),
        "Meta": type("Meta", (), {"model": library_models.Book, "fields": {"title": ["exact"]}}),
    }
    if borrower_branch:
        attrs["genres"] = RelatedFilter(OtherGenreChild, field_name="genres")
    borrower = type("Borrower", (FilterSet,), attrs)
    aliased = borrower.get_filters()["aliased"]
    assert aliased is not borrowed
    assert aliased is borrower.declared_filters["aliased"]
    assert _expansion_record(aliased) is donor_expansion
    assert _expansion_record(borrowed) is donor_expansion
    assert donor.get_filters()["genres__named"] is borrowed

    root = library_models.Book.objects.all()
    assert _fired_gates(borrower, {"aliased": "x"}, root) == borrower_gates
    donor_gates = {
        "Book.genres",
        "Genre.named",
        "Genre.books",
        "Book.title",
    }
    assert _fired_gates(donor, {"genres": {"some": {"named": "x"}}}, root) == donor_gates
    assert _fired_gates(donor, {"genres__named": "x"}, root) == donor_gates


@pytest.mark.django_db
def test_a_borrowed_copy_reached_through_a_branch_is_gated_as_its_borrowers_own_filter() -> None:
    """A child set's borrowed copy reached flat fires the gates ``lent: {aliased: ...}`` fires.

    ``BorrowerChild.aliased`` is the object ``BookParent.get_filters()`` holds as
    ``genres__named``; ``BorrowerChild`` expands no ``genres`` branch, so the copy
    is its own filter there. ``LoanParent.lent`` (over ``book``) expands it again:
    the flat leaf fires the branch gate and the borrower's own gate, never the
    donor's ``GenreChild`` gates, as the nested spelling does.
    """
    donor = _gate_recording_genre_parent("genres", customize_child=False)
    borrowed = donor.get_filters()["genres__named"]
    _register_plain_types(library_models.Loan)

    class BorrowerChild(FilterSet):
        aliased = borrowed

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        check_aliased_permission = _gate("BorrowerChild.aliased")

    class LoanParent(FilterSet):
        lent = RelatedFilter(BorrowerChild, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

        check_lent_permission = _gate("Loan.lent")

    root = library_models.Loan.objects.all()
    expected = {"Loan.lent", "BorrowerChild.aliased"}
    assert _fired_gates(LoanParent, {"lent": {"aliased": "x"}}, root) == expected
    assert _fired_gates(LoanParent, {"lent__aliased": "x"}, root) == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    "borrower_branch",
    [False, True],
    ids=["no-branch", "branch-to-another-set"],
)
def test_a_borrowed_projected_copy_is_refused_where_its_branch_is_not_held(
    *,
    borrower_branch: bool,
) -> None:
    """A projected copy declared on a set that does not expand its branch into its child set is refused.

    ``Borrower.aliased`` is the ``ProjectedChildFilter`` ``BookParent.get_filters()``
    holds as ``genres__named``: it runs ``CustomizedGenreChild.named`` across the
    ``genres`` hop inside a child set instance, which ``Borrower`` lacks (it
    declares no ``genres`` branch, or one into another set), so the table
    publishing it is a ``ConfigurationError`` naming the remedy. The donor's
    object keeps its records and its flat leaf its nested twin's gates.
    """
    donor = _gate_recording_genre_parent("genres", customize_child=True)
    borrowed = donor.get_filters()["genres__named"]
    assert isinstance(borrowed, ProjectedChildFilter)
    donor_expansion = _expansion_record(borrowed)

    class OtherGenreChild(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    attrs: dict[str, object] = {
        "aliased": borrowed,
        "Meta": type("Meta", (), {"model": library_models.Book, "fields": {"title": ["exact"]}}),
    }
    if borrower_branch:
        attrs["genres"] = RelatedFilter(OtherGenreChild, field_name="genres")
    borrower = type("Borrower", (FilterSet,), attrs)
    assert borrower.declared_filters["aliased"] is not borrowed
    with pytest.raises(ConfigurationError) as exc_info:
        borrower.get_filters()
    message = str(exc_info.value)
    assert "Borrower: filter 'aliased' is a projected copy of" in message
    assert "CustomizedGenreChild.named expanded through a 'genres' branch" in message
    assert "declares no 'genres' RelatedFilter into" in message
    assert "Declare that RelatedFilter, or declare a filter of this set's own." in message

    assert _expansion_record(borrowed) is donor_expansion
    root = library_models.Book.objects.all()
    donor_gates = {
        "Book.genres",
        "Genre.named",
        "Genre.books",
        "Book.title",
    }
    assert _fired_gates(donor, {"genres": {"some": {"named": "x"}}}, root) == donor_gates
    assert _fired_gates(donor, {"genres__named": "x"}, root) == donor_gates


@pytest.mark.django_db
def test_a_projected_copy_publishes_where_its_branch_is_held() -> None:
    """A set expanding the copy's branch into its child set holds a borrowed projected copy.

    ``Borrower`` declares ``genres`` into the donor's own child set, so
    ``aliased`` runs as ``genres: {some: {named: ...}}`` and fires its gates; a subclass
    of the donor keeping the inherited branch publishes its own projected copies.
    """
    donor = _gate_recording_genre_parent("genres", customize_child=True)
    borrowed = donor.get_filters()["genres__named"]
    child = donor.related_filters["genres"].filterset
    borrower = type(
        "Borrower",
        (FilterSet,),
        {
            "aliased": borrowed,
            "genres": RelatedFilter(child, field_name="genres"),
            "check_aliased_permission": _gate("Borrower.aliased"),
            "check_genres_permission": _gate("Borrower.genres"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Book, "fields": {"title": ["exact"]}},
            ),
        },
    )
    assert isinstance(borrower.get_filters()["aliased"], ProjectedChildFilter)
    root = library_models.Book.objects.all()
    child_gates = {
        "Borrower.genres",
        "Genre.named",
        "Genre.books",
        "Book.title",
    }
    assert _fired_gates(borrower, {"aliased": "x"}, root) == {"Borrower.aliased", *child_gates}
    assert _fired_gates(borrower, {"genres": {"some": {"named": "x"}}}, root) == child_gates

    subclass = type("BookParentSubclass", (donor,), {})
    assert isinstance(subclass.get_filters()["genres__named"], ProjectedChildFilter)
    donor_gates = {
        "Book.genres",
        "Genre.named",
        "Genre.books",
        "Book.title",
    }
    assert _fired_gates(subclass, {"genres__named": "x"}, root) == donor_gates


def _real_shelf_child() -> type[FilterSet]:
    """``ShelfChild``, recording each ``_GENRE_CHILD_LEAVES`` and key gate."""
    _register_plain_types(library_models.Shelf)
    gates = {
        f"check_{child_name}_permission": _gate(f"Shelf.{child_name}")
        for child_name, _value, _gates in _GENRE_CHILD_LEAVES.values()
    }
    return type(
        "ShelfChild",
        (FilterSet,),
        {
            **gates,
            "check_id_permission": _gate("Shelf.id"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": {"code": ["exact"]}},
            ),
        },
    )


@pytest.mark.django_db
@pytest.mark.parametrize("leaf_case", list(_GENRE_CHILD_LEAVES))
@pytest.mark.parametrize("customize_child", [True, False], ids=["projected", "expanded"])
@pytest.mark.parametrize(
    ("rename", "fresh"),
    [
        (False, False),
        (False, True),
        (True, True),
        (True, False),
    ],
    ids=[
        "published",
        "deep-copies",
        "deep-copies-rekeyed",
        "rekeyed",
    ],
)
def test_a_flat_copy_named_like_another_branches_relation_fires_only_its_nested_twins_gates(
    leaf_case: str,
    *,
    customize_child: bool,
    rename: bool,
    fresh: bool,
) -> None:
    """``shelf__<child filter>`` beside ``real_shelf`` over ``shelf`` fires no ``real_shelf`` gate.

    ``BookParent.shelf`` is a branch over ``genres``; ``real_shelf`` declares
    the ``shelf`` relation. The flat copy's key is a name, not an ORM path, so
    its first segment names no hop of ``real_shelf``: flat and nested fire the
    same gates, held as published or under a ``get_filters()`` override. No gate
    from the unrelated ``ShelfChild`` branch is called.
    """
    child_name, value, child_gates = _GENRE_CHILD_LEAVES[leaf_case]
    collision = type(
        "Collision",
        (_gate_recording_genre_parent("shelf", customize_child=customize_child),),
        {
            "real_shelf": RelatedFilter(_real_shelf_child(), field_name="shelf"),
            "check_real_shelf_permission": _gate("Book.real_shelf"),
        },
    )
    parent = (
        _rekeyed(collision, rename=rename, fresh=fresh, branch_attr="shelf")
        if rename or fresh
        else collision
    )
    leaf = f"alias_{child_name}" if rename else f"shelf__{child_name}"
    assert isinstance(parent.get_filters()[leaf], ProjectedChildFilter) is customize_child
    root = library_models.Book.objects.all()
    expected = {"Book.shelf", *child_gates}
    nested = {"shelf": {"some": {child_name: value}}}
    assert _fired_gates(parent, nested, root) == expected
    assert _fired_gates(parent, {leaf: value}, root) == expected


@pytest.mark.django_db
def test_a_declared_filter_named_like_another_branches_relation_fires_only_its_own_gate() -> None:
    """``shelf = CharFilter(field_name="title")`` beside ``real_shelf`` over ``shelf`` walks no hop.

    Its gate path is its name, never read as the ``shelf`` relation, so it fires
    ``check_shelf_permission`` alone and calls no gate from the unrelated ``ShelfChild``
    branch. Reached flat through ``LoanParent.lent`` it
    fires the gates ``lent: {shelf: ...}`` fires.
    """
    parent = type(
        "PlainParent",
        (FilterSet,),
        {
            "shelf": CharFilter(field_name="title"),
            "real_shelf": RelatedFilter(_real_shelf_child(), field_name="shelf"),
            "check_shelf_permission": _gate("Book.shelf"),
            "check_real_shelf_permission": _gate("Book.real_shelf"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Book, "fields": {"title": ["exact"]}},
            ),
        },
    )
    root = library_models.Book.objects.all()
    assert _fired_gates(parent, {"shelf": "x"}, root) == {"Book.shelf"}

    _register_plain_types(library_models.Loan, library_models.Book)

    class LoanParent(FilterSet):
        lent = RelatedFilter(parent, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

        check_lent_permission = _gate("Loan.lent")

    loans = library_models.Loan.objects.all()
    expected = {"Loan.lent", "Book.shelf"}
    assert _fired_gates(LoanParent, {"lent": {"shelf": "x"}}, loans) == expected
    assert _fired_gates(LoanParent, {"lent__shelf": "x"}, loans) == expected


def _code_parent(*, declared: bool) -> type[FilterSet]:
    """``CodeParent``: ``real_shelf`` over ``shelf`` and a ``by_code`` leaf over ``shelf__code``.

    With ``declared`` it also declares ``shelf__code`` over ``title``.
    """
    _register_plain_types(library_models.Shelf, library_models.Loan, library_models.Book)

    class CodeShelfChild(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

        check_code_permission = _gate("Shelf.code")

    def filter_code(
        _self: FilterSet,
        queryset: QuerySet[library_models.Book],
        _name: str,
        value: object,
    ) -> QuerySet[library_models.Book]:
        return queryset.filter(shelf__code=value)

    attrs: dict[str, object] = {
        "real_shelf": RelatedFilter(CodeShelfChild, field_name="shelf"),
        "filter_code": filter_code,
        "check_real_shelf_permission": _gate("Book.real_shelf"),
        "check_shelf_code_permission": _gate("Book.shelf_code"),
        "Meta": type("Meta", (), {"model": library_models.Book, "fields": {"title": ["exact"]}}),
    }
    if declared:
        attrs["shelf__code"] = CharFilter(field_name="title")
    base = type("CodeParent", (FilterSet,), attrs)

    class CodeParent(base):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["by_code"] = CharFilter(field_name="shelf__code", method="filter_code")
            return filters

    return CodeParent


@pytest.mark.django_db
@pytest.mark.parametrize("declared", [False, True], ids=["alone", "beside-a-declared-name"])
def test_a_leaf_gating_on_its_field_name_walks_it_where_a_declared_name_spells_it(
    *,
    declared: bool,
) -> None:
    """A leaf that is no declared head walks its ``field_name`` whatever declared name spells it.

    ``by_code``, a ``method=`` filter over ``shelf__code`` a ``get_filters()``
    override adds, gates on its ``field_name``: an ORM path through
    ``real_shelf``, walked alone and beside a declared ``shelf__code`` over
    ``title``, whose gate path is the same string; reached flat through
    ``LoanParent.lent`` it fires the gates ``lent: {by_code: ...}`` fires.
    ``test_a_declared_name_spelling_an_orm_path_fires_only_its_own_gate`` holds the
    declared ``shelf__code``.
    """
    code_parent = _code_parent(declared=declared)
    root = library_models.Book.objects.all()
    walked = {"Book.shelf_code", "Book.real_shelf", "Shelf.code"}
    assert _fired_gates(code_parent, {"by_code": "x"}, root) == walked

    class LoanParent(FilterSet):
        lent = RelatedFilter(code_parent, field_name="book")

        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

        check_lent_permission = _gate("Loan.lent")

    loans = library_models.Loan.objects.all()
    expected = {"Loan.lent", *walked}
    assert _fired_gates(LoanParent, {"lent": {"by_code": "x"}}, loans) == expected
    assert _fired_gates(LoanParent, {"lent__by_code": "x"}, loans) == expected


@pytest.mark.django_db
def test_a_declared_name_spelling_an_orm_path_fires_only_its_own_gate() -> None:
    """A declared ``shelf__code`` over ``title`` walks nothing: its gate path is its name alone."""
    code_parent = _code_parent(declared=True)
    root = library_models.Book.objects.all()
    assert _fired_gates(code_parent, {"shelf__code": "x"}, root) == {"Book.shelf_code"}


@pytest.mark.parametrize("how", ["pickle", "deepcopy"])
def test_a_rebound_copy_keeps_the_child_filter_it_copies(how: str) -> None:
    """A rebound copy's ``ChildProjection`` survives ``pickle`` and ``deepcopy`` as a projected one's."""
    template = LoanFilter.get_filters()["book__id"]
    assert not isinstance(template, ProjectedChildFilter)
    record = _expansion_record(template)
    assert record is not None
    assert (record.name, record.branch) == ("id", "book")
    restored = pickle_roundtrip(template) if how == "pickle" else copy.deepcopy(template)
    assert _expansion_record(restored) == record
    assert _expansion_record(LoanFilter.get_filters()["book"]) is None


def test_enum_choice_filter_resolves_to_the_choice_family_profile() -> None:
    """The generated choice ``exact`` class shares ``ChoiceFilter``'s audited family.

    ``EnumChoiceFilter`` only adds the enum-member-is-a-value predicate, so it is an exact
    registry member; without it a generated to-many choice leaf
    would resolve to no family and lose its row-preserving routing.
    """
    instance = object.__new__(EnumChoiceFilter)
    assert _is_audited_family(instance)


def test_generated_choice_exact_over_to_many_path_is_an_eligible_enum_choice_leaf() -> None:
    """A generated to-many choice ``exact`` is an eligible ``EnumChoiceFilter`` leaf."""

    class BranchConditionFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"shelves__condition": ["exact"]}

    leaf = BranchConditionFilter.get_filters()["shelves__condition"]
    assert type(leaf) is EnumChoiceFilter
    snapshot = BranchConditionFilter._expansion_snapshot()
    assert snapshot is not None
    assert _eligibility(BranchConditionFilter, "shelves__condition") is True


_TEXT_CHOICE_SINGLE_VALUE_LOOKUPS = (
    "iexact",
    "contains",
    "icontains",
    "startswith",
    "istartswith",
    "endswith",
    "iendswith",
    "regex",
    "iregex",
    "gt",
    "gte",
    "lt",
    "lte",
)


class _ShelfConditionLookupFilter(FilterSet):
    """Every single-value lookup on the blank-admitting ``Shelf.condition`` choice column."""

    class Meta:
        model = library_models.Shelf
        fields = {"condition": ["exact", *_TEXT_CHOICE_SINGLE_VALUE_LOOKUPS]}


def _condition_filter_name(lookup: str) -> str:
    """The form-data key of ``_ShelfConditionLookupFilter``'s ``condition`` ``lookup``."""
    return "condition" if lookup == "exact" else f"condition__{lookup}"


@pytest.mark.parametrize(
    ("lookup", "expected"),
    [
        pytest.param("exact", EnumChoiceFilter, id="exact"),
        *(
            pytest.param(lookup, EnumLookupFilter, id=lookup)
            for lookup in _TEXT_CHOICE_SINGLE_VALUE_LOOKUPS
        ),
    ],
)
def test_every_text_choice_lookup_resolves_to_an_enum_member_filter(
    lookup: str,
    expected: type[Filter],
) -> None:
    """A text choice column's single-value lookups are the enum-member filter classes.

    ``exact`` is ``EnumChoiceFilter`` under the choice family and every other single-value
    lookup is ``EnumLookupFilter`` under ``CharFilter``'s scalar family, each an exact registry
    key: without the key a flat to-many leaf over the lookup resolves to no family and is
    unroutable.
    """
    leaf = _ShelfConditionLookupFilter.get_filters()[_condition_filter_name(lookup)]
    assert type(leaf) is expected
    assert _is_audited_family(leaf)


@pytest.mark.parametrize("clone", [copy.deepcopy, pickle_roundtrip])
def test_enum_member_value_survives_copy_and_pickle(clone: Callable[[object], object]) -> None:
    """The marker is matched by type and compared by value, so a copied one still applies.

    A deep copy or a pickle round trip of ``EnumMemberValue("")`` is equal to the original
    and is still applied by the generated filter as the ``''`` predicate.
    """
    cloned = clone(EnumMemberValue(""))
    assert isinstance(cloned, EnumMemberValue)
    assert cloned == EnumMemberValue("")
    leaf = _ShelfConditionLookupFilter.get_filters()["condition__iexact"]
    filtered = leaf.filter(library_models.Shelf.objects.all(), cloned)
    where = filtered.query.where.children
    assert len(where) == 1
    assert isinstance(where[0], Lookup)
    assert read_attr(where[0], "rhs") == ""


def test_visibility_unresolved_model_less_child_names_unresolved() -> None:
    """The pre-publication helper labels an unexpandable model-less child as unresolved.

    Ordinary expansion already rejects a child with no Meta.model, so no schema can
    reach this earlier internal diagnostic. Construction refusal is pinned by
    ``tests/filters/test_sets.py::test_branch_whose_target_set_declares_no_model_is_refused``.
    """

    class OrphanFilter(FilterSet):
        class Meta:
            model = None
            fields = {"code": ["exact"]}

    class BranchFilter(FilterSet):
        orphans = RelatedFilter(OrphanFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    with pytest.raises(ConfigurationError) as excinfo:
        BranchFilter._derive_related_visibility_querysets_sync(
            {"orphans": {"some": {"code": "x"}}},
            info=None,
            hop_visibility={},
        )
    assert "<unresolved>" in str(excinfo.value)


def test_visibility_unregistered_branch_carries_the_shared_tail() -> None:
    """Both runtime refusal reasons carry the one rationale-and-remedy tail.

    Spelled here independently of the owner: a wording change at
    ``FilterSet._unregistered_related_target_tail`` that skips this test's
    spelling fails it, as does the build-time sibling's (``test_finalizer.py``).
    """

    class OrphanFilter(FilterSet):
        class Meta:
            model = None
            fields = {"code": ["exact"]}

    class BranchFilter(FilterSet):
        orphans = RelatedFilter(OrphanFilter, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    tail = (
        "The branch's visibility scoping runs the target type's get_queryset "
        "(spec-027 Decision 8); without a registered type it would silently "
        "return unfiltered rows. Register a DjangoType for the target model "
        "or remove the RelatedFilter."
    )
    with pytest.raises(ConfigurationError) as excinfo:
        BranchFilter._derive_related_visibility_querysets_sync(
            {"orphans": {"some": {"code": "x"}}},
            info=None,
            hop_visibility={},
        )
    msg = str(excinfo.value)
    assert "no DjangoType is registered for its target model <unresolved>" in msg
    assert tail in msg

    with pytest.raises(ConfigurationError) as placeholder_info:
        BranchFilter._branch_visibility_seed(
            "orphans",
            RelatedFilter(None, field_name="shelves", queryset=library_models.Shelf.objects.all()),
            None,
        )
    placeholder_msg = str(placeholder_info.value)
    assert "its target FilterSet could not be resolved" in placeholder_msg
    assert tail in placeholder_msg


_BAD_BRANCH = {"branch": {"name": "bad"}}


def _arm_error_order_filter(
    mode: str,
    *,
    gated: bool,
    hook_runs: list[str] | None = None,
) -> type[FilterSet]:
    """A shelf set whose ``topic`` and ``branch`` ``name`` reject ``"bad"`` (``NumberFilter``).

    ``BranchType.get_queryset`` is sync for ``"sync"`` and ``"async_sync_hooks"``
    and async-only for ``"async_only_hooks"``, and appends to ``hook_runs`` when
    given; with ``gated`` the set's ``check_topic_permission`` denies every
    request naming ``topic``.
    """
    runs = [] if hook_runs is None else hook_runs

    def _sync_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        runs.append("branch")
        return queryset

    async def _async_visible(
        _cls: type[DjangoType],
        queryset: QuerySet[library_models.Branch],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[library_models.Branch]:
        runs.append("branch")
        return queryset

    type(
        "BranchType",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": library_models.Branch}),
            "get_queryset": classmethod(
                _async_visible if mode == "async_only_hooks" else _sync_visible,
            ),
        },
    )

    class BranchByNumber(FilterSet):
        name = NumberFilter(field_name="name")

        class Meta:
            model = library_models.Branch
            fields: dict[str, list[str]] = {}

    class ShelfByNumber(FilterSet):
        branch = RelatedFilter(BranchByNumber, field_name="branch")
        topic = NumberFilter(field_name="topic")

        class Meta:
            model = library_models.Shelf
            fields: dict[str, list[str]] = {}

    if not gated:
        return ShelfByNumber

    class GatedShelfByNumber(ShelfByNumber):
        def check_topic_permission(self, _request: object) -> bool:
            return False

    return GatedShelfByNumber


def _first_filter_error(
    filter_set: type[FilterSet],
    filter_input: dict[str, object],
    mode: str,
) -> tuple[type[BaseException], object, list[str]]:
    """Run ``filter_set`` on ``mode``'s color; return the error's type, code and error keys."""
    filter_set.get_filters()
    base = library_models.Shelf.objects.all()

    def _apply() -> object:
        if mode == "sync":
            return filter_set.apply_sync(filter_input, base, _make_info())
        return asyncio.run(filter_set.apply_async(filter_input, base, _make_info()))

    with pytest.raises(GraphQLError) as excinfo:
        _apply()
    extensions = excinfo.value.extensions
    assert extensions is not None
    errors = extensions.get("errors")
    assert is_dict(errors)
    return type(excinfo.value), extensions.get("code"), sorted(str(key) for key in errors)


_ARM_FORM_VERSUS_BRANCH_CASES = [
    pytest.param(
        {"or_": [_BAD_BRANCH, {"topic": "bad"}]},
        ["or_0__branch__name"],
        id="branch-arm-first",
    ),
    pytest.param(
        {"or_": [{"topic": "bad"}, _BAD_BRANCH]},
        ["or_1__branch__name"],
        id="form-arm-first",
    ),
    pytest.param(
        {"or_": [{**_BAD_BRANCH, "topic": "bad"}]},
        ["or_0__branch__name"],
        id="one-arm-both",
    ),
    pytest.param(
        {"and_": [{"topic": "bad"}], "or_": [_BAD_BRANCH]},
        ["or_0__branch__name"],
        id="and-form-or-branch",
    ),
    pytest.param(
        {"or_": [{"topic": "bad", "or_": [_BAD_BRANCH]}]},
        ["or_0__or_0__branch__name"],
        id="nested-arm-branch",
    ),
    pytest.param(
        {"and_": [{"or_": [{"topic": "bad"}, _BAD_BRANCH]}]},
        ["and_0__or_1__branch__name"],
        id="nested-or-in-and",
    ),
    pytest.param(
        {"or_": [{"topic": "bad"}, {"and_": [_BAD_BRANCH]}]},
        ["or_1__and_0__branch__name"],
        id="deeper-branch-later-arm",
    ),
    pytest.param(
        {"not_": _BAD_BRANCH, "topic": "bad"},
        ["not__branch__name"],
        id="not-branch-root-form",
    ),
    pytest.param(
        {"not_": {"topic": "bad"}, "or_": [_BAD_BRANCH]},
        ["or_0__branch__name"],
        id="not-form-or-branch",
    ),
    pytest.param(
        {"not_": {"or_": [{"topic": "bad"}, _BAD_BRANCH]}},
        ["not__or_1__branch__name"],
        id="nested-or-in-not",
    ),
    pytest.param(
        {"topic": "bad", "or_": [_BAD_BRANCH]},
        ["or_0__branch__name"],
        id="root-form-arm-branch",
    ),
    pytest.param(
        {**_BAD_BRANCH, "or_": [{"topic": "bad"}]},
        ["branch__name"],
        id="root-branch-arm-form",
    ),
    pytest.param(
        {"or_": [_BAD_BRANCH, _BAD_BRANCH]},
        ["or_0__branch__name"],
        id="two-branch-arms",
    ),
    pytest.param(
        {"or_": [{**_BAD_BRANCH, "or_": [_BAD_BRANCH]}]},
        ["or_0__branch__name"],
        id="arm-branch-before-its-nested-arm",
    ),
    pytest.param({"or_": [{"topic": "bad"}]}, ["or_0__topic"], id="control-arm-form-alone"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("filter_input", "keys"), _ARM_FORM_VERSUS_BRANCH_CASES)
@pytest.mark.parametrize("mode", ["sync", "async_sync_hooks", "async_only_hooks"])
def test_an_arm_branch_error_answers_before_any_form_error_on_both_colors(
    filter_input: dict[str, object],
    keys: list[str],
    mode: str,
) -> None:
    """Every arm's related branches derive, in tree order, before any set's form validates.

    Both colors derive the root's and every ``and`` / ``or`` / ``not`` arm's
    ``branch`` before the root form and the arm forms validate (spec-027
    Decision 8), so an input holding a rejected ``topic`` beside a
    rejected ``branch`` ``name`` answers the branch's ``FILTER_INVALID`` key,
    the first in tree order, on ``apply_sync`` and on ``apply_async`` with a sync
    or an async-only ``BranchType.get_queryset``.
    """
    filter_set = _arm_error_order_filter(mode, gated=False)
    assert _first_filter_error(filter_set, filter_input, mode) == (
        GraphQLError,
        "FILTER_INVALID",
        keys,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "filter_input",
    [
        pytest.param({"or_": [{"topic": "1"}]}, id="arm-gate-alone"),
        pytest.param({"topic": "1", "or_": [_BAD_BRANCH]}, id="root-gate-arm-branch"),
        pytest.param({"or_": [_BAD_BRANCH, {"topic": "1"}]}, id="arm-branch-before-its-gate"),
        pytest.param({"or_": [{"topic": "1", **_BAD_BRANCH}]}, id="one-arm-gate-branch"),
        pytest.param(
            {"and_": [{"or_": [{"topic": "1"}]}], "not_": _BAD_BRANCH},
            id="nested-gate-not-branch",
        ),
    ],
)
@pytest.mark.parametrize("mode", ["sync", "async_sync_hooks", "async_only_hooks"])
def test_a_permission_denial_answers_before_any_branch_derives_on_both_colors(
    filter_input: dict[str, object],
    mode: str,
) -> None:
    """The permission pass runs before any related branch, wherever the gate and branch sit.

    ``check_topic_permission`` denies any ``topic``; a rejected ``branch`` ``name`` beside it
    changes nothing: the denial, a ``GraphQLError`` with no code, answers and
    ``BranchType.get_queryset`` never runs (spec-027 Decision 8).
    """
    hook_runs: list[str] = []
    filter_set = _arm_error_order_filter(mode, gated=True, hook_runs=hook_runs)
    filter_set.get_filters()
    base = library_models.Shelf.objects.all()

    def _apply() -> object:
        if mode == "sync":
            return filter_set.apply_sync(filter_input, base, _make_info())
        return asyncio.run(filter_set.apply_async(filter_input, base, _make_info()))

    with pytest.raises(GraphQLError) as excinfo:
        _ = _apply()
    assert excinfo.type is GraphQLError
    assert excinfo.value.message == "Not authorized to use topic on GatedShelfByNumber."
    assert excinfo.value.extensions == {}
    assert hook_runs == []


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["sync", "async_sync_hooks", "async_only_hooks"])
def test_each_arm_branch_derives_once_on_both_colors(mode: str) -> None:
    """The ``.qs`` read reuses each arm's pre-derived branch rather than deriving it again.

    ``BranchType.get_queryset`` runs once per request for the one ``branch``
    declaration, however many of the root and the ``and`` / ``or`` / ``not`` arms
    hold it, on ``apply_sync`` and on ``apply_async`` with a sync or an async-only
    hook: every arm reads the request-wide hop map (``_declared_hop_rows``).
    """
    hook_runs: list[str] = []
    filter_set = _arm_error_order_filter(mode, gated=False, hook_runs=hook_runs)
    filter_set.get_filters()
    filter_input = {
        "branch": {"name": "1"},
        "or_": [{"branch": {"name": "2"}}, {"and_": [{"branch": {"name": "3"}}]}],
        "not_": {"branch": {"name": "4"}},
    }
    base = library_models.Shelf.objects.all()
    if mode == "sync":
        rows = filter_set.apply_sync(filter_input, base, _make_info())
    else:
        rows = asyncio.run(filter_set.apply_async(filter_input, base, _make_info()))
    assert list(rows) == []
    assert hook_runs == ["branch"]


@pytest.mark.django_db(transaction=True)
def test_filters_over_a_visible_reverse_generic_relation_compare_the_one_holder() -> None:
    """The reverse ``GenericRel`` filters as the single-valued relation it is.

    A key naming the holder matches the tag that holder carries, and a path through it
    compares that one holder's column, as Django's own ``filter(holder=...)`` does; a
    tag whose ``object_id`` matches under another content type belongs to no holder.
    """

    class RpGenericTagFilter(FilterSet):
        class Meta:
            model = RpGenericTag
            fields = {"holder": ["exact"], "holder__title": ["exact"]}

    with generic_fixture_rows(connection) as (first, _second):
        rows = RpGenericTag.objects.all()
        by_holder = RpGenericTagFilter({"holder": first.pk}, queryset=rows).qs
        by_title = RpGenericTagFilter({"holder__title": "a"}, queryset=rows).qs
        assert list(by_holder.values_list("name", flat=True)) == ["t1"]
        assert list(by_title.values_list("name", flat=True)) == ["t2"]


@pytest.mark.django_db(transaction=True)
def test_related_filter_over_a_visible_reverse_generic_relation_requires_the_tag_content_type() -> (
    None
):
    """A ``RelatedFilter`` branch through the reverse ``GenericRel`` reads Django's own join.

    The branch correlates the holder to the tag's ``object_id`` AND requires the tag's
    content type to be the holder's, as ``filter(holder__title=...)`` does, so the stray
    tag storing holder ``"a"``'s pk under another content type never matches.
    """

    class RpGenericHolderType(DjangoType):
        class Meta:
            model = RpGenericHolder
            fields = ("id", "title")

    class RpGenericHolderFilter(FilterSet):
        class Meta:
            model = RpGenericHolder
            fields = {"title": ["exact"]}

    class RpGenericTagBranchFilter(FilterSet):
        holder = RelatedFilter(RpGenericHolderFilter, field_name="holder")

        class Meta:
            model = RpGenericTag
            fields = {"name": ["exact"]}

    assert registry.get(RpGenericHolder) is RpGenericHolderType
    with generic_fixture_rows(connection):
        rows = RpGenericTag.objects.order_by("name")
        filtered = RpGenericTagBranchFilter.apply_sync(
            {"holder": {"title": {"exact": "a"}}},
            rows,
            _make_info(),
        )
        django_answer = list(rows.filter(holder__title="a").values_list("name", flat=True))
        assert django_answer == ["t2"]
        assert list(filtered.values_list("name", flat=True)) == django_answer


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "title"),
    [("proxy_holder", "a"), ("proxy_only_holder", "b")],
    ids=["for_concrete_model", "proxy_content_type"],
)
def test_related_filter_over_a_proxy_reverse_generic_relation_reads_its_content_type(
    relation: str,
    title: str,
) -> None:
    """The reverse ``GenericRel`` of a proxy's ``GenericRelation`` reads Django's content type.

    With the default ``for_concrete_model=True`` the tag's content type must be the
    concrete holder's; with ``for_concrete_model=False`` the proxy's own. Each branch
    returns exactly the rows Django's own ``filter(<relation>__title=...)`` does.
    """

    class RpGenericProxyHolderType(DjangoType):
        class Meta:
            model = RpGenericProxyHolder
            fields = ("id", "title")

    class RpGenericProxyHolderFilter(FilterSet):
        class Meta:
            model = RpGenericProxyHolder
            fields = {"title": ["exact"]}

    branch_filter = type(
        "RpGenericTagProxyBranchFilter",
        (FilterSet,),
        {
            "__module__": __name__,
            relation: RelatedFilter(RpGenericProxyHolderFilter, field_name=relation),
            "Meta": type("Meta", (), {"model": RpGenericTag, "fields": {"name": ["exact"]}}),
        },
    )
    assert registry.get(RpGenericProxyHolder) is RpGenericProxyHolderType
    with generic_fixture_rows(connection):
        rows = RpGenericTag.objects.order_by("name")
        filtered = branch_filter.apply_sync(
            {relation: {"title": {"exact": title}}},
            rows,
            _make_info(),
        )
        django_answer = list(
            rows.filter(**{f"{relation}__title": title}).values_list("name", flat=True),
        )
        assert django_answer
        assert list(filtered.values_list("name", flat=True)) == django_answer


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "name"),
    [("proxy_tags", "t2"), ("proxy_only_tags", "p1")],
    ids=["for_concrete_model", "proxy_content_type"],
)
def test_related_filter_over_a_proxy_generic_relation_reads_its_content_type(
    relation: str,
    name: str,
) -> None:
    """A proxy's ``GenericRelation`` branch restricts the tags to Django's content type.

    With the default ``for_concrete_model=True`` the concrete holder's content type,
    with ``for_concrete_model=False`` the proxy's own: each branch returns exactly the
    holders Django's own ``filter(<relation>__name=...)`` does.
    """

    class RpGenericTagType(DjangoType):
        class Meta:
            model = RpGenericTag
            fields = ("id", "name")

    class RpGenericTagNameFilter(FilterSet):
        class Meta:
            model = RpGenericTag
            fields = {"name": ["exact"]}

    branch_filter = type(
        "RpGenericProxyHolderBranchFilter",
        (FilterSet,),
        {
            "__module__": __name__,
            relation: RelatedFilter(RpGenericTagNameFilter, field_name=relation),
            "Meta": type(
                "Meta",
                (),
                {"model": RpGenericProxyHolder, "fields": {"title": ["exact"]}},
            ),
        },
    )
    assert registry.get(RpGenericTag) is RpGenericTagType
    with generic_fixture_rows(connection):
        rows = RpGenericProxyHolder.objects.order_by("title")
        filtered = branch_filter.apply_sync(
            {relation: {"some": {"name": {"exact": name}}}},
            rows,
            _make_info(),
        )
        django_answer = list(
            rows.filter(**{f"{relation}__name": name}).values_list("title", flat=True),
        )
        assert django_answer
        assert list(filtered.values_list("title", flat=True)) == django_answer


@pytest.mark.parametrize("default_lookup", ["exact", "gte"])
def test_generated_column_filter_for_field_reads_the_default_lookup_when_none_is_given(
    default_lookup: str,
) -> None:
    """A direct ``filter_for_field`` call with no lookup builds django-filter's default lookup.

    django-filter's signature defaults ``lookup_expr`` to ``None`` and its body reads
    ``FILTERS_DEFAULT_LOOKUP_EXPR``; a ``GeneratedField`` runs the adapted body, which
    reads the same setting, so the call builds what naming that lookup builds.
    """

    class ShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = ()

    field = library_models.Shelf._meta.get_field("code_length")
    with override_settings(FILTERS_DEFAULT_LOOKUP_EXPR=default_lookup):
        defaulted = ShelfFilter.filter_for_field(field, "code_length")
    named = ShelfFilter.filter_for_field(field, "code_length", default_lookup)
    assert defaulted is not None
    assert named is not None
    assert (type(defaulted), defaulted.field_name, defaulted.lookup_expr) == (
        type(named),
        "code_length",
        default_lookup,
    )


def _generated_filter_owner(**columns: django_models.GeneratedField) -> type[django_models.Model]:
    """Return a ``library`` model with a text ``source`` and the generated ``columns``.

    Declared inside ``isolate_apps("apps.library")`` by each caller.
    """
    attrs: dict[str, object] = {
        "__module__": __name__,
        "source": django_models.TextField(),
        "Meta": type("Meta", (), {"app_label": "library"}),
        **columns,
    }
    return type("GeneratedFilterOwner", (django_models.Model,), attrs)


def _computed(
    output_field: django_models.Field[Never, object],
    *,
    choices: list[tuple[object, str]] | None = None,
) -> django_models.GeneratedField:
    """A ``GeneratedField`` over ``source`` whose expression the output type matches."""
    expression = (
        Upper("source") if isinstance(output_field, django_models.TextField) else Length("source")
    )
    return django_models.GeneratedField(
        expression=expression,
        output_field=output_field,
        db_persist=True,
        choices=choices,
    )


@isolate_apps("apps.library")
def test_generated_columns_publish_their_output_lookups_in_one_filterset() -> None:
    """Two generated columns of different output types each expand ``"__all__"`` as their output.

    The text output keeps the text-pattern lookups; the integer output keeps its comparisons
    and drops the patterns, as each output column would. Each leaf's filter class is the one
    django-filter builds for the output column.
    """
    owner = _generated_filter_owner(
        shout=_computed(django_models.TextField()),
        size=_computed(django_models.IntegerField()),
    )

    class GeneratedLookupFilter(FilterSet):
        class Meta:
            model = owner
            fields = {"shout": "__all__", "size": "__all__"}

    fields = GeneratedLookupFilter.get_fields()
    shout = set(require(fields["shout"], is_list_or_tuple))
    size = set(require(fields["size"], is_list_or_tuple))
    assert {"icontains", "startswith", "gt"} <= shout
    assert {"gt", "in", "range"} <= size
    assert not {"icontains", "startswith", "regex"} & size
    filters = GeneratedLookupFilter.base_filters
    assert type(filters["shout__icontains"]) is CharFilter
    assert type(filters["size__gt"]) is NumberFilter
    assert type(filters["size__in"]) is IntegerInFilter


@isolate_apps("apps.library")
def test_choice_bearing_generated_column_filters_through_its_enum_filters() -> None:
    """The generated field's choices give its leaves the choice filters a choice column gets.

    ``exact`` is ``EnumChoiceFilter`` (``BLANK`` is a value, never django-filter's empty-value
    skip that widens to every row) and another single-value text lookup ``EnumLookupFilter``.
    """
    owner = _generated_filter_owner(
        grade=_computed(django_models.TextField(), choices=[("A", "Top"), ("B", "Next")]),
    )

    class GeneratedGradeFilter(FilterSet):
        class Meta:
            model = owner
            fields = {"grade": ["exact", "iexact"]}

    filters = GeneratedGradeFilter.base_filters
    assert type(filters["grade"]) is EnumChoiceFilter
    assert type(filters["grade__iexact"]) is EnumLookupFilter


@isolate_apps("apps.library")
def test_generated_column_filter_override_is_honoured() -> None:
    """A ``Meta.filter_overrides`` entry for ``GeneratedField`` selects the filter as written."""
    owner = _generated_filter_owner(size=_computed(django_models.IntegerField()))

    class GeneratedOverrideFilter(FilterSet):
        class Meta:
            model = owner
            fields = {"size": ["exact", "gt"]}
            filter_overrides: ClassVar[dict[type[django_models.Field[Never, object]], object]] = {
                django_models.GeneratedField: {"filter_class": CharFilter},
            }

    filters = GeneratedOverrideFilter.base_filters
    assert type(filters["size"]) is CharFilter
    assert type(filters["size__gt"]) is CharFilter


@isolate_apps("apps.library")
@pytest.mark.parametrize(
    ("output_class", "refusal"),
    [
        pytest.param(
            django_models.FileField,
            "Meta.fields names GeneratedField GeneratedFilterOwner.computed with an unsupported "
            "FileField output; remove the generated field from Meta.fields.",
            id="file",
        ),
        pytest.param(
            django_models.DurationField,
            "Meta.fields names GeneratedField GeneratedFilterOwner.computed with an unsupported "
            "DurationField output; register DurationField in SCALAR_MAP or remove it from "
            "Meta.fields.",
            id="unsupported",
        ),
    ],
)
def test_generated_column_filter_refuses_an_output_no_conversion_publishes(
    output_class: type[django_models.Field[Never, object]],
    refusal: str,
) -> None:
    """The filter side refuses the outputs the type side refuses, naming the generated field."""
    owner = _generated_filter_owner(
        computed=django_models.GeneratedField(
            expression=Length("source"),
            output_field=output_class(),
            db_persist=True,
        ),
    )

    with pytest.raises(ConfigurationError, match=re.escape(refusal)):

        @definition_raises
        class GeneratedRefusedFilter(FilterSet):
            class Meta:
                model = owner
                fields = {"computed": ["exact"]}


@isolate_apps("apps.library")
def test_generated_column_filter_refuses_a_lookup_its_column_does_not_resolve() -> None:
    """A lookup Django's query cannot resolve on the computed column is upstream's refusal."""
    owner = _generated_filter_owner(size=_computed(django_models.IntegerField()))

    with pytest.raises(FieldLookupError, match=re.escape("'bogus'")):

        @definition_raises
        class GeneratedBogusFilter(FilterSet):
            class Meta:
                model = owner
                fields = {"size": ["bogus"]}


@isolate_apps("apps.library")
@pytest.mark.parametrize("column", ["size", "source"], ids=["generated", "plain"])
def test_an_empty_lookup_expression_is_refused_on_a_generated_column_as_on_a_plain_one(
    column: str,
) -> None:
    """``""`` is a lookup expression, never django-filter's ``DEFAULT_LOOKUP_EXPR`` fallback.

    Upstream falls back only for ``None``, so ``Meta.fields`` naming ``""`` resolves the empty
    name and refuses it on the generated column as on the plain ``source`` column, never
    building a ``size__`` filter.
    """
    owner = _generated_filter_owner(size=_computed(django_models.IntegerField()))

    with pytest.raises(FieldLookupError, match=re.escape("Unsupported lookup ''")):

        @definition_raises
        class GeneratedEmptyLookupFilter(FilterSet):
            class Meta:
                model = owner
                fields: ClassVar[dict[str, list[str]]] = {column: [""]}


@isolate_apps("apps.library")
def test_generated_column_with_no_default_filter_takes_the_unrecognized_field_behavior() -> None:
    """A generated ``JSONField`` output has no default filter: ``IGNORE`` skips it, ``RAISE`` names it."""
    owner = _generated_filter_owner(
        computed=django_models.GeneratedField(
            expression=Length("source"),
            output_field=django_models.JSONField(),
            db_persist=True,
        ),
    )

    class GeneratedIgnoredFilter(FilterSet):
        class Meta:
            model = owner
            fields = {"source": ["exact"], "computed": ["exact"]}
            unknown_field_behavior = UnknownFieldBehavior.IGNORE

    assert list(GeneratedIgnoredFilter.base_filters) == ["source"]
    with pytest.raises(
        AssertionError,
        match=re.escape(
            "resolved field 'computed' with 'exact' lookup to an unrecognized field type "
            "GeneratedField.",
        ),
    ):

        @definition_raises
        class GeneratedRaisedFilter(FilterSet):
            class Meta:
                model = owner
                fields = {"computed": ["exact"]}


@isolate_apps("apps.library")
def test_a_relation_view_alias_never_takes_a_name_a_model_field_holds() -> None:
    """A ``<relation>_visible`` alias is numbered past a model field of that name.

    Django refuses an alias equal to a model field, so a model holding ``shelves_visible``
    reads its relation through ``shelves_visible_2``, numbered past a name the query holds.
    """

    class _Holder(django_models.Model):
        shelves_visible: django_models.TextField[str, str] = django_models.TextField()

        class Meta:
            app_label = "library"

    with pytest.raises(ValueError, match="conflicts with a field on the model"):
        _ = _Holder.objects.alias(shelves_visible=django_models.Value(1))
    assert sets_module._free_alias(_Holder, set(), "shelves_visible") == "shelves_visible_2"
    taken = {"shelves_visible_2"}
    assert sets_module._free_alias(_Holder, taken, "shelves_visible") == "shelves_visible_3"


def _shelves_relation_view(
    rows: QuerySet[library_models.Branch],
) -> tuple[QuerySet[django_models.Model], Filter]:
    """The view and terminal a ``shelves__topic`` leaf's relation view builds over ``rows``."""

    class BranchNameFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    hop = UndeclaredHop(None, "shelves", library_models.Shelf, None)
    return BranchNameFilter(data={}, queryset=rows)._relation_view(
        (hop,),
        CharFilter(field_name="shelves__topic"),
        rows,
        None,
    )


def _consumer_shelves_visible() -> QuerySet[library_models.Branch]:
    """Branches holding the consumer's own ``shelves_visible`` filtered relation."""
    return library_models.Branch.objects.annotate(
        shelves_visible=dj_models.FilteredRelation(
            "shelves",
            condition=Q(shelves__topic="open"),
        ),
    )


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(_consumer_shelves_visible, id="filtered_relation"),
        pytest.param(
            lambda: library_models.Branch.objects.alias(shelves_visible=dj_models.Value(1)),
            id="annotation",
        ),
    ],
)
def test_a_relation_view_alias_never_takes_a_name_the_queryset_holds(
    rows: Callable[[], QuerySet[library_models.Branch]],
) -> None:
    """A ``<relation>_visible`` alias is numbered past a name the input queryset holds.

    ``Query.add_filtered_relation`` overwrites an alias by name, so reusing the consumer's
    ``shelves_visible`` would drop its condition; the view reads ``shelves_visible_2``.
    """
    _view, terminal = _shelves_relation_view(rows())
    assert terminal.field_name == "shelves_visible_2"


def test_a_relation_view_keeps_the_consumers_filtered_relation_condition() -> None:
    """The consumer's ``shelves_visible`` keeps its condition in the view's query."""
    rows = _consumer_shelves_visible()
    view, _terminal = _shelves_relation_view(rows)
    given, kept = (
        require(read_attr(query, "_filtered_relations"), is_dict)["shelves_visible"]
        for query in (rows.query, view.query)
    )
    relation = dj_models.FilteredRelation
    assert (
        require_instance(kept, relation).condition == require_instance(given, relation).condition
    )


@isolate_apps("apps.library")
def test_a_self_referential_through_its_rows_cannot_name_is_joined_as_django_joins_it() -> None:
    """Only a through key its model can name by itself carries the relation view's condition.

    Both keys of an auto-created self-referential through model share one hidden reverse
    name, which names one of them: the direction starting on that key joins its through
    rows by it, the other reads none (``None``), as does a relation that is no many-to-many.
    """

    class RkPeer(django_models.Model):
        follows: django_models.ManyToManyField[RkPeer, django_models.Model] = (
            django_models.ManyToManyField(
                "self",
                symmetrical=False,
                related_name="followed_by",
            )
        )

        class Meta:
            app_label = "library"

    meta = RkPeer._meta
    assert sets_module._through_link(RkPeer, meta.get_field("follows")) is None
    assert sets_module._through_link(RkPeer, meta.get_field("followed_by")) == (
        "RkPeer_follows+",
        "from_rkpeer",
        RkPeer.follows.through,
    )
    assert sets_module._through_link(RkPeer, meta.get_field("id")) is None


def _unconstrained_shelf_key() -> object:
    """A non-null key onto ``Shelf`` the database does not enforce (``db_constraint=False``)."""
    key: django_models.ForeignKey[library_models.Shelf, library_models.Shelf] = (
        django_models.ForeignKey(
            library_models.Shelf,
            on_delete=django_models.CASCADE,
            db_constraint=False,
        )
    )
    return key


@pytest.mark.parametrize(
    ("field", "back"),
    [
        pytest.param(
            lambda: library_models.Book._meta.get_field("shelf"),
            "books",
            id="enforced-key",
        ),
        pytest.param(
            lambda: library_models.Edition._meta.get_field("publisher_2"),
            None,
            id="nullable-key",
        ),
        pytest.param(
            lambda: library_models.ShelfLabel._meta.get_field("shelf"),
            None,
            id="foreign-object",
        ),
        pytest.param(
            lambda: _DecimalKeyedHolder._meta.get_field("owner"),
            None,
            id="no-reverse-name",
        ),
        pytest.param(
            _unconstrained_shelf_key,
            None,
            id="no-constraint",
        ),
        pytest.param(
            lambda: library_models.BranchSignage._meta.get_field("branch"),
            "signage",
            id="proxy-target",
        ),
        pytest.param(
            lambda: library_models.KioskFault._meta.get_field("kiosk"),
            None,
            id="inheritance-child",
        ),
        pytest.param(
            lambda: library_models.Book._meta.get_field("genres"),
            None,
            id="many-to-many",
        ),
    ],
)
def test_which_forward_keys_the_relation_view_joins_round_their_target(
    field: Callable[[], object],
    back: str | None,
) -> None:
    """Only an enforced non-null ``ForeignKey`` with a reverse name is joined round its target.

    A nullable key needs no round trip; a key onto a proxy (``VisibleBranch``) is joined
    as one onto its concrete model is. A bare ``ForeignObject``, a ``db_constraint=False``
    key, a key whose reverse is ``related_name="+"``, one onto a multi-table-inheritance
    child (``SelfServeDesk``) and a many-to-many get none.
    """
    assert sets_module._round_trip(field()) == back


class RkSelfPeer(django_models.Model):
    """Self-referential many-to-manys whose through rows Django creates (table made per test)."""

    name: django_models.TextField[str, str] = django_models.TextField()
    follows: django_models.ManyToManyField[RkSelfPeer, django_models.Model] = (
        django_models.ManyToManyField(
            "self",
            symmetrical=False,
            related_name="followed_by",
        )
    )
    peers: django_models.ManyToManyField[RkSelfPeer, django_models.Model] = (
        django_models.ManyToManyField("self")
    )

    class Meta:
        app_label = "products"
        managed = False


class _NoPeerWhenEmpty(ModelMultipleChoiceFilter):
    """Reads an empty selection as "no related row", recording the ``field_name`` it ran with."""

    seen: ClassVar[list[str]] = []

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        _NoPeerWhenEmpty.seen.append(str(self.field_name))
        if not value:
            return qs.filter(**{f"{self.field_name}__isnull": True}).distinct()
        return super().filter(qs, value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "received", "answer"),
    [
        pytest.param("follows", "id", [], id="forward"),
        pytest.param("peers", "id", [], id="symmetrical"),
        pytest.param("followed_by", "followed_by_visible", ["a", "b"], id="reverse"),
    ],
)
def test_a_through_key_django_cannot_name_keeps_the_key_column_fallback(
    relation: str,
    received: str,
    answer: list[str],
) -> None:
    """A key override's empty value runs re-bound to the target key where no through key is named.

    An auto-created self-referential many-to-many names no through key in its forward
    direction (symmetrical or not), so the relation view cannot condition its through rows:
    the override runs on the target key column over the visible targets. The reverse
    direction names its key and runs as declared through the relation's visible rows.
    """

    class RkSelfPeerType(DjangoType):
        class Meta:
            model = RkSelfPeer
            fields = ("id", "name")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[RkSelfPeer],
            info: object,
        ) -> QuerySet[RkSelfPeer]:
            return queryset.exclude(name="hidden")

    class Peers(FilterSet):
        probe = _NoPeerWhenEmpty(field_name=relation, queryset=RkSelfPeer.objects.all())

        class Meta:
            model = RkSelfPeer
            fields = ["name"]

    assert registry.get(RkSelfPeer) is RkSelfPeerType
    with connection.schema_editor() as editor:
        editor.create_model(RkSelfPeer)
    try:
        rows = {
            name: RkSelfPeer.objects.create(name=name)
            for name in (
                "a",
                "b",
                "c",
                "hidden",
            )
        }
        rows["a"].follows.add(rows["hidden"])
        rows["b"].follows.add(rows["c"])
        rows["a"].peers.add(rows["hidden"])
        rows["b"].peers.add(rows["c"])
        _NoPeerWhenEmpty.seen.clear()
        kept = Peers.apply_sync({"probe": []}, RkSelfPeer.objects.order_by("name"), _make_info())
        assert [peer.name for peer in kept] == answer
        assert _NoPeerWhenEmpty.seen == [received]
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(RkSelfPeer)


# ---------------------------------------------------------------------------
# Raw-form RelatedFilter heads: shapes no fakeshop set declares. The live rows (DRF's
# backend, ``FilterView``, a consumer's set against the ``/graphql/`` twin) are
# ``examples/fakeshop/test_query/test_direct_filter_actor_api.py``'s.
# ---------------------------------------------------------------------------


def _viewer_is_staff(info: object) -> bool:
    """Whether the request a hook's ``info`` carries belongs to staff."""
    request = read_attr(read_attr(info, "context"), "request")
    return read_attr(read_attr(request, "user"), "is_staff") is True


def _declare_hiding_types() -> tuple[type[DjangoType], type[DjangoType]]:
    """Register types hiding ``topic="secret"`` shelves and books in repair from non-staff."""

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Shelf],
            info: object,
        ) -> QuerySet[library_models.Shelf]:
            return queryset if _viewer_is_staff(info) else queryset.exclude(topic="secret")

    class BookType(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Book],
            info: object,
        ) -> QuerySet[library_models.Book]:
            if _viewer_is_staff(info):
                return queryset
            return queryset.exclude(
                circulation_status=library_models.Book.CirculationStatus.REPAIR,
            )

    return ShelfType, BookType


def _raw_head_answer(
    filterset_class: type[FilterSet],
    queryset: QuerySet[django_models.Model],
    query: dict[str, str],
    column: str,
    *,
    staff: bool,
) -> list[str] | dict[str, list[str]]:
    """Build ``filterset_class`` over ``query`` with a request, as a consumer view does.

    Answers the matched rows' ``column``, or each refused field's error codes.
    """
    request = HttpRequest()
    request.user = get_user_model()(username="staff", is_staff=True) if staff else AnonymousUser()
    data = QueryDict(mutable=True)
    data.update(query)
    filterset = filterset_class(data, queryset=queryset, request=request)
    if not filterset.is_valid():
        refused = require_instance(filterset.form.errors, ErrorDict).as_data()
        return {name: [str(error.code) for error in errors] for name, errors in refused.items()}
    return sorted(filterset.qs.values_list(column, flat=True))


def _raw_head_world() -> dict[str, int]:
    """Branches with an open shelf, only a secret shelf, a shelf holding only a book in repair, none."""
    home = library_models.Branch.objects.create(name="Home", city="Boston")
    secret_only = library_models.Branch.objects.create(name="SecretOnly", city="Boston")
    repair_only = library_models.Branch.objects.create(name="RepairOnly", city="Boston")
    _ = library_models.Branch.objects.create(name="NoShelves", city="Boston")
    open_shelf = library_models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    secret = library_models.Shelf.objects.create(code="S-secret", topic="secret", branch=home)
    _ = library_models.Shelf.objects.create(
        code="S-secret-only",
        topic="secret",
        branch=secret_only,
    )
    repairs = library_models.Shelf.objects.create(
        code="S-repairs",
        topic="general",
        branch=repair_only,
    )
    b_open = library_models.Book.objects.create(title="b-open", shelf=open_shelf)
    b_secret = library_models.Book.objects.create(title="b-secret", shelf=secret)
    b_repair = library_models.Book.objects.create(
        title="b-repair",
        shelf=repairs,
        circulation_status=library_models.Book.CirculationStatus.REPAIR,
    )
    return {
        "open": require_instance(open_shelf.pk, int),
        "secret": require_instance(secret.pk, int),
        "b_open": require_instance(b_open.pk, int),
        "b_secret": require_instance(b_secret.pk, int),
        "b_repair": require_instance(b_repair.pk, int),
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "anonymous", "staff"),
    [
        pytest.param("shelves", ["NoShelves", "SecretOnly"], ["NoShelves"], id="own-head"),
        pytest.param(
            "shelves__books",
            ["NoShelves", "RepairOnly", "SecretOnly"],
            ["NoShelves", "SecretOnly"],
            id="copied-head",
        ),
    ],
)
def test_a_raw_heads_null_sentinel_matches_a_parent_with_no_visible_related_row(
    key: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """``<head>=null`` under a ``null_label`` is the relation's null test over the visible rows.

    django-filter's ``ChoiceFilter`` answers its ``null_value`` with ``<relation>__exact=None``
    (Django's ``isnull``); walked, a parent whose related rows the request may not see matches
    as one with none does, as the ``isNull: true`` twin does.
    """
    _ = _declare_hiding_types()

    class NullBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class NullShelfFilter(FilterSet):
        books = RelatedFilter(NullBookFilter, field_name="books", null_label="NONE")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class NullBranchFilter(FilterSet):
        shelves = RelatedFilter(NullShelfFilter, field_name="shelves", null_label="NONE")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _ = NullBranchFilter.get_filters()
    _ = _raw_head_world()
    branches = library_models.Branch.objects.order_by("pk")
    query = {key: "null"}

    assert _raw_head_answer(NullBranchFilter, branches, query, "name", staff=False) == anonymous
    assert _raw_head_answer(NullBranchFilter, branches, query, "name", staff=True) == staff


@pytest.mark.django_db
def test_a_raw_head_over_a_hidden_intermediate_shelf_matches_nothing() -> None:
    """An own head spanning several relations walks each intermediate model's visible rows.

    ``back`` spans ``branch__shelves__books``: a book on a shelf the viewer cannot see links
    no shelf of the same branch, while one on a visible shelf links every shelf of it.
    """
    _ = _declare_hiding_types()

    class BackBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class LoneShelfFilter(FilterSet):
        back = RelatedFilter(BackBookFilter, field_name="branch__shelves__books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    pks = _raw_head_world()
    shelves = library_models.Shelf.objects.order_by("pk")
    through_hidden = {"back": str(pks["b_secret"])}
    through_visible = {"back": str(pks["b_open"])}
    both = ["S-open", "S-secret"]

    assert _raw_head_answer(LoneShelfFilter, shelves, through_hidden, "code", staff=False) == []
    assert _raw_head_answer(LoneShelfFilter, shelves, through_hidden, "code", staff=True) == both
    assert _raw_head_answer(LoneShelfFilter, shelves, through_visible, "code", staff=False) == both


class _PkRelatedFilter(RelatedFilter):
    """A ``RelatedFilter`` whose form field reads the related row's key as an integer."""

    @property
    @override
    def field(self) -> forms.Field:
        return forms.IntegerField(label=self.label, required=False)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "head",
        "value",
        "anonymous",
        "staff",
    ),
    [
        pytest.param("shelf", "open", ["b-open"], ["b-open"], id="forward-visible"),
        pytest.param("shelf", "secret", [], ["b-secret"], id="forward-hidden"),
        pytest.param("books", "b_repair", [], ["S-repairs"], id="reverse-hidden"),
    ],
)
def test_a_raw_head_whose_field_is_no_model_choice_walks_unscoped_choices(
    head: str,
    value: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A head whose form field reads no queryset is walked, its key never refused for a hidden row."""
    _ = _declare_hiding_types()

    class PkBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class PkShelfFilter(FilterSet):
        books = _PkRelatedFilter(PkBookFilter, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class PkShelvedBookFilter(FilterSet):
        shelf = _PkRelatedFilter(PkShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    pks = _raw_head_world()
    rows: dict[str, tuple[type[FilterSet], QuerySet[django_models.Model], str]] = {
        "shelf": (PkShelvedBookFilter, library_models.Book.objects.order_by("pk"), "title"),
        "books": (PkShelfFilter, library_models.Shelf.objects.order_by("pk"), "code"),
    }
    filterset_class, queryset, column = rows[head]
    query = {head: str(pks[value])}

    assert _raw_head_answer(filterset_class, queryset, query, column, staff=False) == anonymous
    assert _raw_head_answer(filterset_class, queryset, query, column, staff=True) == staff


@pytest.mark.django_db
@pytest.mark.parametrize("multiple", [False, True], ids=["single", "multiple"])
def test_a_declared_model_choice_filter_keeps_its_own_choices(*, multiple: bool) -> None:
    """A declared ``ModelChoiceFilter`` over a head's relation validates against its own queryset.

    Its walk matches nothing through a hidden row; only a ``RelatedFilter`` head's choices are
    narrowed to the visible rows.
    """
    _ = _declare_hiding_types()

    class AnyShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    every_shelf = library_models.Shelf.objects.all()

    class AnyBookFilter(FilterSet):
        shelf = RelatedFilter(AnyShelfFilter, field_name="shelf")
        any_shelf = (
            ModelMultipleChoiceFilter(field_name="shelf", queryset=every_shelf)
            if multiple
            else ModelChoiceFilter(field_name="shelf", queryset=every_shelf)
        )

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    pks = _raw_head_world()
    books = library_models.Book.objects.order_by("pk")
    query = {"any_shelf": str(pks["secret"])}

    assert _raw_head_answer(AnyBookFilter, books, query, "title", staff=False) == []
    assert _raw_head_answer(AnyBookFilter, books, query, "title", staff=True) == ["b-secret"]


@pytest.mark.django_db
def test_a_raw_method_head_receives_its_choice_unscoped() -> None:
    """A ``method=`` head owns its scoping: its value is the choice django-filter validated."""
    _ = _declare_hiding_types()
    received: list[object] = []

    class MethodShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class MethodBookFilter(FilterSet):
        shelf = RelatedFilter(MethodShelfFilter, field_name="shelf", method="on_shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        def on_shelf(
            self,
            queryset: QuerySet[library_models.Book],
            name: str,
            value: object,
        ) -> QuerySet[library_models.Book]:
            received.append(value)
            return queryset.filter(**{name: value})

    pks = _raw_head_world()
    books = library_models.Book.objects.order_by("pk")
    query = {"shelf": str(pks["secret"])}

    assert _raw_head_answer(MethodBookFilter, books, query, "title", staff=False) == ["b-secret"]
    assert received == [library_models.Shelf.objects.get(pk=pks["secret"])]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "head",
    [
        "own",
        "copied",
        "copied-through-an-unregistered-hop",
        "copied-through-two-unregistered-hops",
    ],
)
def test_a_raw_head_crossing_an_unregistered_target_runs_as_declared(head: str) -> None:
    """A head whose walk crosses a model no ``DjangoType`` is registered for is not walked.

    No visibility rule exists there, so the head runs over its declaration's queryset; the
    walked key through the same hop raises, as an active branch over an unregistered target
    does.
    """

    class DeskType(DjangoType):
        class Meta:
            model = library_models.CirculationDesk
            fields = ("id", "name")

    assert registry.get(library_models.CirculationDesk) is DeskType

    class DeskFilter(FilterSet):
        class Meta:
            model = library_models.CirculationDesk
            fields = {"name": ["exact"]}

    class ContentTypeFilter(FilterSet):
        desks = RelatedFilter(DeskFilter, field_name="library_circulation_desks")

        class Meta:
            model = ContentType
            fields = {"app_label": ["exact"]}

    class TagFilter(FilterSet):
        content_type = RelatedFilter(ContentTypeFilter, field_name="content_type")

        class Meta:
            model = library_models.TaggedItem
            fields = {"tag": ["exact"]}

    class TaggedBranchFilter(FilterSet):
        tags = RelatedFilter(TagFilter, field_name="tags")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _ = TaggedBranchFilter.get_filters()
    branch_type = ContentType.objects.get_for_model(library_models.Branch)
    home = library_models.Branch.objects.create(name="Home", city="Boston")
    shelf = library_models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    desk = library_models.CirculationDesk.objects.create(
        name="Front",
        branch=home,
        shelf=shelf,
        content_type=branch_type,
    )
    _ = library_models.TaggedItem.objects.create(
        tag="flagship",
        content_type=branch_type,
        object_id=require_instance(home.pk, int),
    )
    tags = library_models.TaggedItem.objects.order_by("pk")
    cases: dict[
        str,
        tuple[type[FilterSet], QuerySet[django_models.Model], str, str, int, list[str]],
    ] = {
        "own": (
            TagFilter,
            tags,
            "tag",
            "content_type",
            require_instance(read_attr(branch_type, "pk"), int),
            ["flagship"],
        ),
        "copied": (
            TaggedBranchFilter,
            library_models.Branch.objects.order_by("pk"),
            "name",
            "tags__content_type",
            require_instance(read_attr(branch_type, "pk"), int),
            ["Home"],
        ),
        "copied-through-an-unregistered-hop": (
            TagFilter,
            tags,
            "tag",
            "content_type__desks",
            require_instance(desk.pk, int),
            ["flagship"],
        ),
        "copied-through-two-unregistered-hops": (
            TaggedBranchFilter,
            library_models.Branch.objects.order_by("pk"),
            "name",
            "tags__content_type__desks",
            require_instance(desk.pk, int),
            ["Home"],
        ),
    }
    filterset_class, queryset, column, key, pk, expected = cases[head]

    assert _raw_head_answer(filterset_class, queryset, {key: str(pk)}, column, staff=False) == (
        expected
    )
    with pytest.raises(ConfigurationError, match="no DjangoType is registered"):
        _ = _raw_head_answer(
            TagFilter,
            tags,
            {"content_type__app_label": "library"},
            "tag",
            staff=False,
        )


class _SameTitleRelatedFilter(RelatedFilter):
    """A to-many head whose ``filter`` matches shelves holding any book titled as the chosen one."""

    @override
    def filter(
        self,
        qs: QuerySet[django_models.Model],
        value: object,
    ) -> QuerySet[django_models.Model]:
        if value in (None, ""):
            return qs
        return qs.filter(books__title=read_attr(value, "title")).distinct()


class _BranchMatesRelatedFilter(RelatedFilter):
    """A forward head whose ``filter`` matches books on any shelf of the chosen shelf's branch."""

    @override
    def filter(
        self,
        qs: QuerySet[django_models.Model],
        value: object,
    ) -> QuerySet[django_models.Model]:
        if value in (None, ""):
            return qs
        return qs.filter(shelf__branch=read_attr(value, "branch"))


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "head",
        "value",
        "anonymous",
        "staff",
    ),
    [
        pytest.param("books", "b_open", ["S-open"], ["S-open"], id="to-many-names-its-row"),
        pytest.param("books", "b_annex", ["S-annex"], ["S-annex"], id="to-many-other-row"),
        pytest.param("shelf", "open", ["dup"], ["b-secret", "dup"], id="forward"),
    ],
)
def test_a_raw_head_overriding_filter_follows_the_overridden_relation_key_rule(
    head: str,
    value: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A head overriding ``filter`` runs once as declared and keeps parents reaching its visible row.

    The overridden relation key's rule: its value names the rows it keeps, so a to-many head
    keeps only the shelves holding the book it names, not every shelf its Python's own path
    (``books__title``) reaches, and a forward head keeps only books reaching a visible shelf.
    """
    _ = _declare_hiding_types()

    class SameBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class SameShelfFilter(FilterSet):
        books = _SameTitleRelatedFilter(SameBookFilter, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class MatesBookFilter(FilterSet):
        shelf = _BranchMatesRelatedFilter(SameShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    home = library_models.Branch.objects.create(name="Home", city="Boston")
    annex = library_models.Branch.objects.create(name="Annex", city="Boston")
    open_shelf = library_models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    secret = library_models.Shelf.objects.create(code="S-secret", topic="secret", branch=home)
    annex_shelf = library_models.Shelf.objects.create(
        code="S-annex",
        topic="general",
        branch=annex,
    )
    b_open = library_models.Book.objects.create(title="dup", shelf=open_shelf)
    _ = library_models.Book.objects.create(title="b-secret", shelf=secret)
    b_annex = library_models.Book.objects.create(title="dup", shelf=annex_shelf)
    pks = {
        "open": require_instance(open_shelf.pk, int),
        "b_open": require_instance(b_open.pk, int),
        "b_annex": require_instance(b_annex.pk, int),
    }
    rows: dict[str, tuple[type[FilterSet], QuerySet[django_models.Model], str]] = {
        "books": (SameShelfFilter, library_models.Shelf.objects.order_by("pk"), "code"),
        "shelf": (MatesBookFilter, library_models.Book.objects.order_by("pk"), "title"),
    }
    filterset_class, queryset, column = rows[head]
    query = {head: str(pks[value])}

    assert _raw_head_answer(filterset_class, queryset, query, column, staff=False) == anonymous
    assert _raw_head_answer(filterset_class, queryset, query, column, staff=True) == staff


@pytest.mark.django_db
@pytest.mark.parametrize("head", ["shelf", "books"])
def test_a_raw_head_over_a_sliced_queryset_refuses_every_key(head: str) -> None:
    """A head whose ``queryset=`` is sliced keeps it unnarrowed: Django refuses every key there."""
    _ = _declare_hiding_types()

    class SlicedBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class SlicedShelfFilter(FilterSet):
        books = RelatedFilter(
            SlicedBookFilter,
            field_name="books",
            queryset=library_models.Book.objects.order_by("pk")[:10],
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class SlicedShelvedBookFilter(FilterSet):
        shelf = RelatedFilter(
            SlicedShelfFilter,
            field_name="shelf",
            queryset=library_models.Shelf.objects.order_by("pk")[:10],
        )

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    pks = _raw_head_world()
    rows: dict[str, tuple[type[FilterSet], QuerySet[django_models.Model], str, int]] = {
        "shelf": (
            SlicedShelvedBookFilter,
            library_models.Book.objects.order_by("pk"),
            "title",
            pks["open"],
        ),
        "books": (
            SlicedShelfFilter,
            library_models.Shelf.objects.order_by("pk"),
            "code",
            pks["b_open"],
        ),
    }
    filterset_class, queryset, column, pk = rows[head]

    assert _raw_head_answer(filterset_class, queryset, {head: str(pk)}, column, staff=True) == {
        head: ["invalid_choice"],
    }


class _NullAwareRelatedFilter(RelatedFilter):
    """A head whose ``filter`` answers its own null value with its relation's null test."""

    @override
    def filter(
        self,
        qs: QuerySet[django_models.Model],
        value: object,
    ) -> QuerySet[django_models.Model]:
        if value in (None, ""):
            return qs
        field_name = str(self.field_name)
        if value == read_attr(self, "null_value"):
            return qs.filter(**{f"{field_name}__isnull": True})
        return qs.filter(**{field_name: value})


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "viewer", "expected"),
    [
        pytest.param("shelves", "anonymous", ["NoShelves", "SecretOnly"], id="own-anonymous"),
        pytest.param("shelves", "staff", ["NoShelves"], id="own-staff"),
        pytest.param(
            "shelves__books",
            "anonymous",
            ["NoShelves", "RepairOnly", "SecretOnly"],
            id="copied-anonymous",
        ),
        pytest.param("shelves__books", "staff", ["NoShelves", "SecretOnly"], id="copied-staff"),
    ],
)
def test_a_raw_head_overriding_filter_receives_its_null_value_over_the_visible_join(
    key: str,
    viewer: str,
    expected: list[str],
) -> None:
    """An overriding head's null value names no row: its ``filter`` runs as declared on it.

    It receives its own ``null_value`` unchanged, over its relation joined only to the rows
    the request may see, so a parent whose related rows are all hidden reads as one with none.
    """
    _ = _declare_hiding_types()

    class NullAwareBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class NullAwareShelfFilter(FilterSet):
        books = _NullAwareRelatedFilter(NullAwareBookFilter, field_name="books", null_label="NONE")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class NullAwareBranchFilter(FilterSet):
        shelves = _NullAwareRelatedFilter(
            NullAwareShelfFilter,
            field_name="shelves",
            null_label="NONE",
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _ = NullAwareBranchFilter.get_filters()
    _ = _raw_head_world()
    branches = library_models.Branch.objects.order_by("pk")

    assert (
        _raw_head_answer(
            NullAwareBranchFilter,
            branches,
            {key: "null"},
            "name",
            staff=viewer == "staff",
        )
        == expected
    )


def _declare_publisher_types() -> None:
    """Register types hiding publishers named ``Secret...`` from non-staff, and editions."""

    class PublisherType(DjangoType):
        class Meta:
            model = library_models.Publisher
            fields = ("id", "name")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Publisher],
            info: object,
        ) -> QuerySet[library_models.Publisher]:
            if _viewer_is_staff(info):
                return queryset
            return queryset.exclude(name__startswith="Secret")

    class EditionType(DjangoType):
        class Meta:
            model = library_models.Edition
            fields = ("isbn_13",)

    del PublisherType, EditionType


def _forward_head_world() -> dict[str, int]:
    """Editions with no second publisher (``E-none``), a visible one and a hidden one.

    Each has one printing; the two with a second publisher carry the ``Open`` imprint.
    """
    open_house = library_models.Publisher.objects.create(name="Open", house_code="OPN")
    secret_house = library_models.Publisher.objects.create(name="SecretHouse", house_code="SEC")
    editions = (
        library_models.Edition.objects.create(isbn_13="E-none", publisher=open_house),
        library_models.Edition.objects.create(
            isbn_13="E-open",
            imprint="Open",
            publisher=open_house,
            publisher_2=open_house,
        ),
        library_models.Edition.objects.create(
            isbn_13="E-secret",
            imprint="Open",
            publisher=open_house,
            publisher_2=secret_house,
        ),
    )
    for run_size, edition in enumerate(editions, start=1):
        _ = library_models.Printing.objects.create(edition=edition, run_size=run_size)
    return {
        "open": require_instance(open_house.pk, int),
        "secret": require_instance(secret_house.pk, int),
    }


def _forward_head_sets(
    head: Callable[[type[FilterSet]], RelatedFilter],
) -> tuple[type[FilterSet], type[FilterSet]]:
    """Return an ``Edition`` set declaring ``head`` and a ``Printing`` set copying it."""

    class HeadPublisherFilter(FilterSet):
        class Meta:
            model = library_models.Publisher
            fields = {"name": ["exact"]}

    class HeadEditionFilter(FilterSet):
        publisher_2 = head(HeadPublisherFilter)

        class Meta:
            model = library_models.Edition
            fields = {"imprint": ["exact"]}

    class HeadPrintingFilter(FilterSet):
        edition = RelatedFilter(HeadEditionFilter, field_name="edition")

        class Meta:
            model = library_models.Printing
            fields = {"run_size": ["exact"]}

    _ = HeadPrintingFilter.get_filters()
    return HeadEditionFilter, HeadPrintingFilter


def _forward_head_answer(
    sets: tuple[type[FilterSet], type[FilterSet]],
    key: str,
    value: str,
    *,
    staff: bool,
) -> list[str] | dict[str, list[str]]:
    """Answer ``key=value`` on the ``Edition`` set (own head) or the ``Printing`` set (copied)."""
    if key == "publisher_2":
        queryset = library_models.Edition.objects.order_by("pk")
        return _raw_head_answer(sets[0], queryset, {key: value}, "isbn_13", staff=staff)
    printings = library_models.Printing.objects.order_by("pk")
    return _raw_head_answer(sets[1], printings, {key: value}, "edition__isbn_13", staff=staff)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "viewer", "expected"),
    [
        pytest.param("publisher_2", "anonymous", ["E-none", "E-secret"], id="own-anonymous"),
        pytest.param("publisher_2", "staff", ["E-none"], id="own-staff"),
        pytest.param(
            "edition__publisher_2",
            "anonymous",
            ["E-none", "E-secret"],
            id="copied-anonymous",
        ),
        pytest.param("edition__publisher_2", "staff", ["E-none"], id="copied-staff"),
    ],
)
def test_a_forward_raw_head_overriding_filter_receives_its_null_value_over_the_visible_join(
    key: str,
    viewer: str,
    expected: list[str],
) -> None:
    """A forward overriding head's null value names no row, one relation away or two.

    Its ``filter`` receives its own ``null_value`` unchanged, over its relation joined only to
    the rows the request may see, so an edition whose second publisher is hidden reads as one
    with none, as a to-many head's null value does.
    """
    _declare_publisher_types()
    sets = _forward_head_sets(
        lambda target: _NullAwareRelatedFilter(
            target,
            field_name="publisher_2",
            null_label="NONE",
        ),
    )
    _ = _forward_head_world()

    assert _forward_head_answer(sets, key, "null", staff=viewer == "staff") == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "head",
        "key",
        "viewer",
        "expected",
    ),
    [
        pytest.param("shipped", "publisher_2", "anonymous", ["E-none", "E-secret"], id="own"),
        pytest.param("shipped", "edition__publisher_2", "staff", ["E-none"], id="copied"),
        pytest.param(
            "overriding",
            "publisher_2",
            "anonymous",
            ["E-none", "E-secret"],
            id="overriding-own",
        ),
        pytest.param(
            "overriding",
            "edition__publisher_2",
            "staff",
            ["E-none"],
            id="overriding-copied",
        ),
    ],
)
def test_a_raw_heads_null_value_over_a_sliced_queryset_runs_over_the_visible_join(
    head: str,
    key: str,
    viewer: str,
    expected: list[str],
) -> None:
    """A sliced ``queryset=`` head walks its null value within the rows the slice holds."""
    _declare_publisher_types()
    head_class = RelatedFilter if head == "shipped" else _NullAwareRelatedFilter
    sets = _forward_head_sets(
        lambda target: head_class(
            target,
            field_name="publisher_2",
            null_label="NONE",
            queryset=library_models.Publisher.objects.order_by("pk")[:10],
        ),
    )
    _ = _forward_head_world()

    assert _forward_head_answer(sets, key, "null", staff=viewer == "staff") == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "key",
        "value",
        "anonymous",
        "staff",
    ),
    [
        pytest.param("shelves__books", "b_open", ["Home"], ["Home"], id="copied-head"),
        pytest.param("shelves__books__title", "b-open", ["Home"], ["Home"], id="walked-book"),
        pytest.param("shelves__code", "S-open", ["Home"], ["Home"], id="walked-shelf"),
        pytest.param("shelves__code", "S-secret", [], [], id="walked-outside-slice"),
    ],
)
def test_a_walk_through_a_sliced_declared_hop_keeps_the_rows_the_slice_holds(
    key: str,
    value: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A hop whose declaration's ``queryset=`` is sliced admits its visible rows the slice holds.

    The slice holds the first shelf alone (``S-open``), so a key through the hidden
    ``S-secret`` matches nothing, staff included.
    """
    _ = _declare_hiding_types()

    class SlicedHopBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class SlicedHopShelfFilter(FilterSet):
        books = RelatedFilter(SlicedHopBookFilter, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class SlicedHopBranchFilter(FilterSet):
        shelves = RelatedFilter(
            SlicedHopShelfFilter,
            field_name="shelves",
            queryset=library_models.Shelf.objects.order_by("pk")[:1],
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _ = SlicedHopBranchFilter.get_filters()
    pks = _raw_head_world()
    sent = str(pks[value]) if value in pks else value
    branches = library_models.Branch.objects.order_by("pk")

    answers = {
        viewer: _raw_head_answer(
            SlicedHopBranchFilter,
            branches,
            {key: sent},
            "name",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


class _NullAwareModelChoiceFilter(ModelChoiceFilter):
    """A declared model-choice filter whose ``filter`` answers its null value with a null test."""

    @override
    def filter(
        self,
        qs: QuerySet[django_models.Model],
        value: object,
    ) -> QuerySet[django_models.Model]:
        if value in (None, ""):
            return qs
        field_name = str(self.field_name)
        if value == read_attr(self, "null_value"):
            return qs.filter(**{f"{field_name}__isnull": True})
        return qs.filter(**{field_name: value}).distinct()


@pytest.mark.django_db
@pytest.mark.parametrize("null_value", ["null", "0"], ids=["default-null-value", "null-value-0"])
def test_a_declared_model_choice_override_receives_its_null_value_over_the_visible_join(
    null_value: str,
) -> None:
    """A declared to-many ``ModelChoiceFilter`` overriding ``filter`` is sent its null value.

    The null value names no row of the relation's target, so the override runs once, as
    declared, over its relation joined only to the visible books (``_LeafChain.view``): a
    shelf whose only book is hidden matches as one with none.
    """
    _ = _declare_hiding_types()

    class ChoiceShelfFilter(FilterSet):
        books_choice = _NullAwareModelChoiceFilter(
            field_name="books",
            queryset=library_models.Book.objects.all(),
            null_label="NONE",
            null_value=null_value,
        )

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    home = library_models.Branch.objects.create(name="Home", city="Boston")
    _ = library_models.Shelf.objects.create(code="S-empty", topic="general", branch=home)
    repairs = library_models.Shelf.objects.create(code="S-repairs", topic="general", branch=home)
    open_shelf = library_models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    _ = library_models.Book.objects.create(
        title="b-repair",
        shelf=repairs,
        circulation_status=library_models.Book.CirculationStatus.REPAIR,
    )
    _ = library_models.Book.objects.create(title="b-open", shelf=open_shelf)
    shelves = library_models.Shelf.objects.order_by("pk")
    query = {"books_choice": null_value}

    assert _raw_head_answer(ChoiceShelfFilter, shelves, query, "code", staff=False) == [
        "S-empty",
        "S-repairs",
    ]
    assert _raw_head_answer(ChoiceShelfFilter, shelves, query, "code", staff=True) == ["S-empty"]


def _null_sentinel_world() -> dict[str, str]:
    """Branches whose shelves hold a visible, a hidden and no book; ``B-none`` holds no shelf.

    ``B-empty``'s shelf holds no book, ``B-open``'s ``b-open``, ``B-mixed``'s one shelf
    ``b-mixed`` and another none, ``B-repairs``'s only ``b-repair``, which non-staff cannot
    see. ``b-open`` and ``b-repair`` carry the subtitle ``sub``, ``b-mixed`` none.
    """
    repair = library_models.Book.CirculationStatus.REPAIR
    shelves: dict[str, library_models.Shelf] = {}
    for branch_name, codes in (
        ("B-empty", ("S-e",)),
        ("B-open", ("S-o",)),
        ("B-mixed", ("S-m1", "S-m2")),
        ("B-repairs", ("S-r",)),
        ("B-none", ()),
    ):
        branch = library_models.Branch.objects.create(name=branch_name, city="Boston")
        for code in codes:
            shelves[code] = library_models.Shelf.objects.create(
                code=code,
                topic="general",
                branch=branch,
            )
    b_open = library_models.Book.objects.create(
        title="b-open",
        subtitle="sub",
        shelf=shelves["S-o"],
    )
    b_mixed = library_models.Book.objects.create(title="b-mixed", shelf=shelves["S-m1"])
    b_repair = library_models.Book.objects.create(
        title="b-repair",
        subtitle="sub",
        shelf=shelves["S-r"],
        circulation_status=repair,
    )
    return {"b_open": str(b_open.pk), "b_mixed": str(b_mixed.pk), "b_repair": str(b_repair.pk)}


def _null_sentinel_answer(
    filterset_class: type[FilterSet],
    queryset: QuerySet[django_models.Model],
    key: str,
    values: list[str],
    column: str,
    *,
    staff: bool,
) -> list[str]:
    """Build ``filterset_class`` over ``key`` sent ``values`` with a request; answer the rows' ``column``."""
    request = HttpRequest()
    request.user = get_user_model()(username="staff", is_staff=True) if staff else AnonymousUser()
    data = QueryDict(mutable=True)
    data.setlist(key, values)
    filterset = filterset_class(data, queryset=queryset, request=request)
    assert filterset.is_valid(), filterset.form.errors
    return sorted(filterset.qs.values_list(column, flat=True))


# (values sent, conjoined, exclude, anonymous answer, staff answer): the null test over
# ``shelves__books`` keeps a branch with no visible shelf or a visible shelf holding no
# visible book, beside or (conjoined) with the parents the key keeps.
# shape: (values, conjoined, exclude, anonymous rows, staff rows, statements per table).
_INT_KEY_NULL_ROWS: dict[
    str,
    tuple[list[str], bool, bool, list[str], list[str], dict[str, int]],
] = {
    "sentinel": (
        ["null"],
        False,
        False,
        [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-repairs",
        ],
        ["B-empty", "B-mixed", "B-none"],
        {"library_branch": 1},
    ),
    "sentinel-and-key": (
        ["null", "{b_mixed}"],
        False,
        False,
        [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-repairs",
        ],
        ["B-empty", "B-mixed", "B-none"],
        {"library_book": 1, "library_branch": 1},
    ),
    "sentinel-and-other-key": (
        ["null", "{b_open}"],
        False,
        False,
        [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-open",
            "B-repairs",
        ],
        [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-open",
        ],
        {"library_book": 1, "library_branch": 1},
    ),
    "conjoined-sentinel-and-key": (
        ["null", "{b_mixed}"],
        True,
        False,
        ["B-mixed"],
        ["B-mixed"],
        {"library_book": 1, "library_branch": 1},
    ),
    "conjoined-sentinel-and-other-key": (
        ["null", "{b_open}"],
        True,
        False,
        [],
        [],
        {"library_book": 1, "library_branch": 1},
    ),
    "excluded-sentinel": (
        ["null"],
        False,
        True,
        ["B-open"],
        ["B-open", "B-repairs"],
        {"library_branch": 1},
    ),
    "excluded-sentinel-and-key": (
        ["null", "{b_open}"],
        False,
        True,
        [],
        ["B-repairs"],
        {"library_book": 1, "library_branch": 1},
    ),
    "excluded-conjoined-sentinel-and-two-keys": (
        ["null", "{b_mixed}", "{b_open}"],
        True,
        True,
        [],
        ["B-repairs"],
        {"library_book": 1, "library_branch": 1},
    ),
    "excluded-conjoined-sentinel-and-key": (
        ["null", "{b_mixed}"],
        True,
        True,
        ["B-open"],
        ["B-open", "B-repairs"],
        {"library_book": 1, "library_branch": 1},
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_INT_KEY_NULL_ROWS))
def test_a_walked_model_multiple_choice_null_sentinel_is_the_null_test_over_visible_rows(
    shape: str,
) -> None:
    """A walked ``ModelMultipleChoiceFilter`` keyed by pk reads its sentinel as Django does.

    django-filter ORs ``<path>=None`` (Django's ``<path>__isnull=True``) with the keys it is
    sent (``conjoined``: chains them); walked two to-many hops, the null test reads only the
    rows the request sees, and ``exclude=True`` drops the parents the unconjoined positive
    twin keeps.
    """
    _ = _declare_hiding_types()
    values, conjoined, exclude, anonymous, staff, statements = _INT_KEY_NULL_ROWS[shape]

    class NullKeyBranchFilter(FilterSet):
        books_or_none = ModelMultipleChoiceFilter(
            field_name="shelves__books",
            queryset=library_models.Book.objects.all(),
            null_label="NONE",
            conjoined=conjoined,
            exclude=exclude,
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    pks = _null_sentinel_world()
    sent = [value.format(**pks) for value in values]
    branches = library_models.Branch.objects.order_by("pk")

    answers: dict[str, list[str]] = {}
    tables: dict[str, dict[str, int]] = {}
    for viewer in ("anonymous", "staff"):
        with CaptureQueriesContext(connection) as queries:
            answers[viewer] = _null_sentinel_answer(
                NullKeyBranchFilter,
                branches,
                "books_or_none",
                sent,
                "name",
                staff=viewer == "staff",
            )
        tables[viewer] = statement_counts(captured_sql(queries))
    assert answers == {"anonymous": anonymous, "staff": staff}
    # The keys' validation, then the rows: no statement for the sentinel itself.
    assert tables == dict.fromkeys(("anonymous", "staff"), statements)


@pytest.mark.django_db
def test_a_walked_model_choice_null_sentinel_keyed_by_pk_is_the_null_test() -> None:
    """A raw form's ``null`` for a walked ``ModelChoiceFilter`` keyed by pk is its null test."""
    _ = _declare_hiding_types()

    class SingleKeyBranchFilter(FilterSet):
        book_or_none = ModelChoiceFilter(
            field_name="shelves__books",
            queryset=library_models.Book.objects.all(),
            null_label="NONE",
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    _ = _null_sentinel_world()
    branches = library_models.Branch.objects.order_by("pk")

    answers = {
        viewer: _null_sentinel_answer(
            SingleKeyBranchFilter,
            branches,
            "book_or_none",
            ["null"],
            "name",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {
        "anonymous": [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-repairs",
        ],
        "staff": ["B-empty", "B-mixed", "B-none"],
    }


@pytest.mark.django_db
def test_a_walked_null_sentinel_over_a_filtering_default_manager_is_the_null_test() -> None:
    """A set over a model whose default manager filters reads its sentinel as the null test.

    ``VisibleBranch``'s manager excludes city-less branches; that filter is no part of the
    leaf's comparison, so the sentinel still reads as ``shelves__books__isnull=True``.
    """
    _ = _declare_hiding_types()

    class VisibleBranchType(DjangoType):
        class Meta:
            model = library_models.VisibleBranch
            fields = ("id", "name")

    class ManagedBranchFilter(FilterSet):
        book_or_none = ModelChoiceFilter(
            field_name="shelves__books",
            queryset=library_models.Book.objects.all(),
            null_label="NONE",
        )

        class Meta:
            model = library_models.VisibleBranch
            fields = {"name": ["exact"]}

    _ = VisibleBranchType
    _ = _null_sentinel_world()
    branches = library_models.VisibleBranch.objects.order_by("pk")

    answers = {
        viewer: _null_sentinel_answer(
            ManagedBranchFilter,
            branches,
            "book_or_none",
            ["null"],
            "name",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {
        "anonymous": [
            "B-empty",
            "B-mixed",
            "B-none",
            "B-repairs",
        ],
        "staff": ["B-empty", "B-mixed", "B-none"],
    }


@pytest.mark.django_db
@override_settings(FILTERS_NULL_CHOICE_LABEL="None")
def test_a_walked_generated_enum_choice_leaf_reads_a_raw_null_as_the_columns_null_test() -> None:
    """A generated ``EnumChoiceFilter`` past a hop reads a raw form's ``null`` as Django does.

    Under django-filter's ``FILTERS_NULL_CHOICE_LABEL`` its choice field cleans ``null`` to the
    sentinel, which its mixin hands to ``ChoiceFilter.filter``: ``books__circulation_status``
    is the column's null test over the visible books, a shelf reaching none matching.
    """
    _ = _declare_hiding_types()

    class StatusBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"circulation_status": ["exact"]}

    class StatusShelfFilter(FilterSet):
        books = RelatedFilter(StatusBookFilter, field_name="books")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    assert isinstance(
        StatusShelfFilter.get_filters()["books__circulation_status"],
        EnumChoiceFilter,
    )
    _ = _null_sentinel_world()
    shelves = library_models.Shelf.objects.order_by("pk")

    answers = {
        viewer: _null_sentinel_answer(
            StatusShelfFilter,
            shelves,
            "books__circulation_status",
            ["null"],
            "code",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": ["S-e", "S-m2", "S-r"], "staff": ["S-e", "S-m2"]}


@pytest.mark.django_db
def test_a_walked_choice_subclass_replacing_the_comparison_answers_its_sentinel_as_unwalked() -> (
    None
):
    """A shipped subclass of ``ChoiceFilter`` replacing its ``filter`` reads no null sentinel.

    django-filter's ``DateRangeFilter`` keys its own ranges by value and asserts the value is
    one of them, so its ``null_value`` under a ``null_label`` is refused there, walked as
    unwalked, never read as the column's null test.
    """

    class SpecimenType(DjangoType):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = ("id", "label")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[scalar_models.ScalarSpecimen],
            info: object,
        ) -> QuerySet[scalar_models.ScalarSpecimen]:
            return queryset if _viewer_is_staff(info) else queryset.exclude(label="hidden")

    _ = SpecimenType
    meta = {"model": scalar_models.NullableScalarSpecimen, "fields": {"label": ["exact"]}}
    walked = type(
        "RangedPartnerFilter",
        (FilterSet,),
        {
            "leaf": DateRangeFilter(field_name="partner__occurred_on", null_label="NONE"),
            "Meta": type("Meta", (), meta),
        },
    )
    stock = type(
        "StockRangedPartnerFilter",
        (django_filters.FilterSet,),
        {
            "leaf": DateRangeFilter(field_name="partner__occurred_on", null_label="NONE"),
            "Meta": type("Meta", (), meta),
        },
    )
    _ = scalar_models.NullableScalarSpecimen.objects.create(
        label="partnered",
        partner=_make_scalar_specimen("hidden"),
    )
    partners = scalar_models.NullableScalarSpecimen.objects.order_by("pk")

    with pytest.raises(AssertionError):
        _ = list(stock(QueryDict("leaf=null"), queryset=partners).qs)
    with pytest.raises(AssertionError):
        _ = _null_sentinel_answer(walked, partners, "leaf", ["null"], "label", staff=False)


# (parent model, path, filter class, values, exclude, anonymous, staff): past the last
# relation the column's null test also keeps a parent no visible row links.
_COLUMN_NULL_ROWS = {
    "to-many-choice": (
        "shelves",
        "books__subtitle",
        ChoiceFilter,
        ["null"],
        False,
        [
            "S-e",
            "S-m1",
            "S-m2",
            "S-r",
        ],
        ["S-e", "S-m1", "S-m2"],
    ),
    "to-many-choice-excluded": (
        "shelves",
        "books__subtitle",
        ChoiceFilter,
        ["null"],
        True,
        ["S-o"],
        ["S-o", "S-r"],
    ),
    "to-many-multiple-sentinel-and-value": (
        "shelves",
        "books__subtitle",
        MultipleChoiceFilter,
        ["null", "sub"],
        False,
        [
            "S-e",
            "S-m1",
            "S-m2",
            "S-o",
            "S-r",
        ],
        [
            "S-e",
            "S-m1",
            "S-m2",
            "S-o",
            "S-r",
        ],
    ),
    "to-many-multiple-value": (
        "shelves",
        "books__subtitle",
        MultipleChoiceFilter,
        ["sub"],
        False,
        ["S-o"],
        ["S-o", "S-r"],
    ),
    "forward-choice": (
        "loans",
        "book__subtitle",
        ChoiceFilter,
        ["null"],
        False,
        ["b-mixed", "b-repair"],
        ["b-mixed"],
    ),
    "forward-multiple-sentinel-and-value": (
        "loans",
        "book__subtitle",
        MultipleChoiceFilter,
        ["null", "sub"],
        False,
        ["b-mixed", "b-open", "b-repair"],
        ["b-mixed", "b-open", "b-repair"],
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_COLUMN_NULL_ROWS))
def test_a_walked_choice_leaf_ending_on_a_column_reads_its_null_value_as_the_columns_null_test(
    shape: str,
) -> None:
    """A shipped ``ChoiceFilter`` / ``MultipleChoiceFilter`` on a related column reads its sentinel.

    Django builds ``<relation>__<column>=None`` as the column's null test, which over the
    visible rows also keeps a parent reaching no visible row, as unwalked it keeps one
    reaching none at all.
    """
    _ = _declare_hiding_types()
    route, path, filter_class, values, exclude, anonymous, staff = _COLUMN_NULL_ROWS[shape]
    _ = _null_sentinel_world()
    patron = library_models.Patron.objects.create(name="P")
    for book in library_models.Book.objects.all():
        _ = library_models.Loan.objects.create(book=book, patron=patron)
    leaf = filter_class(
        field_name=path,
        choices=[("sub", "sub")],
        null_label="NONE",
        exclude=exclude,
    )
    model, column = (
        (library_models.Shelf, "code")
        if route == "shelves"
        else (library_models.Loan, "book__title")
    )
    column_set = type(
        "ColumnNullFilter",
        (FilterSet,),
        {"leaf": leaf, "Meta": type("Meta", (), {"model": model, "fields": {"id": ["exact"]}})},
    )

    answers = {
        viewer: _null_sentinel_answer(
            column_set,
            model.objects.order_by("pk"),
            "leaf",
            values,
            column,
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


class _OptionalMultipleChoiceFilter(MultipleChoiceFilter):
    """A ``MultipleChoiceFilter`` skipping a value naming every choice (``is_noop``)."""

    always_filter = False


class _OptionalModelMultipleChoiceFilter(ModelMultipleChoiceFilter):
    """A ``ModelMultipleChoiceFilter`` skipping a value naming every choice (``is_noop``)."""

    always_filter = False


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["sentinel-as-every-choice", "sentinel-and-every-narrowed-key"])
def test_a_walked_choice_leaf_reading_its_value_as_no_null_test_runs_as_cleaned(
    shape: str,
) -> None:
    """A value the comparison skips, or builds as no null test, is the leaf's value, as unwalked.

    A required multiple-choice filter whose ``always_filter`` is off reads a value naming
    every choice as no constraint (django-filter's ``is_noop``): the sentinel as the only
    choice besides none, or the sentinel and every book a ``queryset=`` narrower than the
    relation admits. Either constrains nothing, so every shelf matches, a shelf holding only
    a book outside that ``queryset=`` included. Two guards of
    ``filters/sets.py::_null_sentinel_reading`` hold the sentinel alone in series: the
    comparison returning its seed (``is_noop``) skips the leaf, and a comparison adding no
    lookup is no null test, so the leaf runs as cleaned and django-filter's own ``is_noop``
    skips it.
    """
    _ = _declare_hiding_types()
    pks = _null_sentinel_world()
    if shape == "sentinel-as-every-choice":
        leaf: Filter = _OptionalMultipleChoiceFilter(
            field_name="books__subtitle",
            choices=[],
            null_label="NONE",
            required=True,
        )
        values = ["null"]
    else:
        leaf = _OptionalModelMultipleChoiceFilter(
            field_name="books",
            queryset=library_models.Book.objects.exclude(title="b-repair"),
            null_label="NONE",
            required=True,
        )
        values = ["null", pks["b_open"], pks["b_mixed"]]
    noop_set = type(
        "NoopShelfFilter",
        (FilterSet,),
        {
            "leaf": leaf,
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": {"code": ["exact"]}},
            ),
        },
    )
    shelves = library_models.Shelf.objects.order_by("pk")

    answers = {
        viewer: _null_sentinel_answer(
            noop_set,
            shelves,
            "leaf",
            values,
            "code",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    every_shelf = [
        "S-e",
        "S-m1",
        "S-m2",
        "S-o",
        "S-r",
    ]
    assert answers == {"anonymous": every_shelf, "staff": every_shelf}


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "filter_class",
        "values",
        "anonymous",
        "staff",
    ),
    [
        pytest.param(
            ChoiceFilter,
            ["null"],
            ["json-null"],
            ["hidden-null", "json-null"],
            id="choice",
        ),
        pytest.param(
            MultipleChoiceFilter,
            ["null", "a"],
            ["json-null", "kind-a"],
            ["hidden-null", "json-null", "kind-a"],
            id="multiple-beside-a-value",
        ),
    ],
)
def test_a_walked_json_key_choice_leaf_reads_its_sentinel_as_a_json_null(
    filter_class: type[Filter],
    values: list[str],
    anonymous: list[str],
    staff: list[str],
) -> None:
    """Django builds a JSON key's ``exact=None`` as JSON ``null``, no null test: the walk keeps it.

    A specimen matches through a visible partner whose payload holds ``kind: null`` (beside a
    value, ORed with it, as unwalked), never through one whose payload lacks the key or one
    the request may not see.
    """

    class PartnerType(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("id", "label")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[scalar_models.NullableScalarSpecimen],
            info: object,
        ) -> QuerySet[scalar_models.NullableScalarSpecimen]:
            return queryset if _viewer_is_staff(info) else queryset.exclude(label="hidden")

    _ = PartnerType
    kind_set = type(
        "KindSpecimenFilter",
        (FilterSet,),
        {
            "kind": filter_class(
                field_name="nullable_partners__payload__kind",
                choices=[("a", "a")],
                null_label="NONE",
            ),
            "Meta": type(
                "Meta",
                (),
                {"model": scalar_models.ScalarSpecimen, "fields": {"label": ["exact"]}},
            ),
        },
    )
    for label, partner_label, payload in (
        ("json-null", "visible-null", {"kind": None}),
        ("no-key", "visible-empty", {}),
        ("hidden-null", "hidden", {"kind": None}),
        ("kind-a", "visible-a", {"kind": "a"}),
    ):
        _ = scalar_models.NullableScalarSpecimen.objects.create(
            label=partner_label,
            payload=payload,
            partner=_make_scalar_specimen(label),
        )
    _ = _make_scalar_specimen("no-partner")
    specimens = scalar_models.ScalarSpecimen.objects.order_by("pk")

    answers = {
        viewer: _null_sentinel_answer(
            kind_set,
            specimens,
            "kind",
            values,
            "label",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


class _InitEditedNullShelfFilter(FilterSet):
    """A shelf set customizing ``__init__``, so a parent set projects its leaves."""

    books_or_none = ModelMultipleChoiceFilter(
        field_name="books",
        queryset=library_models.Book.objects.all(),
        null_label="NONE",
    )

    class Meta:
        model = library_models.Shelf
        fields = {"code": ["exact"]}

    def __init__(
        self,
        data: QueryDict | dict[str, object] | None = None,
        queryset: QuerySet[django_models.Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)


class _ProjectingNullBranchFilter(FilterSet):
    """A branch set projecting ``_InitEditedNullShelfFilter``'s leaves through ``shelves``."""

    shelves = RelatedFilter(_InitEditedNullShelfFilter, field_name="shelves")

    class Meta:
        model = library_models.Branch
        fields = {"name": ["exact"]}


class _ReProjectingNullShelfFilter(FilterSet):
    """A shelf set re-projecting the branch set's projected leaves through ``branch``."""

    branch = RelatedFilter(_ProjectingNullBranchFilter, field_name="branch")

    class Meta:
        model = library_models.Shelf
        fields = {"code": ["exact"]}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("values", "anonymous", "staff"),
    [
        pytest.param(
            ["null"],
            [
                "B-empty",
                "B-mixed",
                "B-none",
                "B-repairs",
            ],
            ["B-empty", "B-mixed", "B-none"],
            id="sentinel",
        ),
        pytest.param(
            ["null", "{b_open}"],
            [
                "B-empty",
                "B-mixed",
                "B-none",
                "B-open",
                "B-repairs",
            ],
            [
                "B-empty",
                "B-mixed",
                "B-none",
                "B-open",
            ],
            id="sentinel-and-key",
        ),
    ],
)
def test_a_projected_null_sentinel_runs_its_null_test_in_the_child_set(
    values: list[str],
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A projected copy's sentinel is its child filter's null test, run inside the child set.

    The copy (``ProjectedChildFilter``) runs the null test, and the leaf for the other keys,
    in place of its child filter over the branch's visible shelves, a branch reaching none
    kept as the null test keeps it.
    """
    _ = _declare_hiding_types()
    pks = _null_sentinel_world()
    sent = [value.format(**pks) for value in values]
    branches = library_models.Branch.objects.order_by("pk")
    projected = _ProjectingNullBranchFilter.get_filters()["shelves__books_or_none"]
    assert isinstance(projected, ProjectedChildFilter)

    answers = {
        viewer: _null_sentinel_answer(
            _ProjectingNullBranchFilter,
            branches,
            "shelves__books_or_none",
            sent,
            "name",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("values", "anonymous", "staff"),
    [
        pytest.param(
            ["null"],
            [
                "S-e",
                "S-m1",
                "S-m2",
                "S-r",
            ],
            ["S-e", "S-m1", "S-m2"],
            id="sentinel",
        ),
        pytest.param(
            ["null", "{b_open}"],
            [
                "S-e",
                "S-m1",
                "S-m2",
                "S-o",
                "S-r",
            ],
            [
                "S-e",
                "S-m1",
                "S-m2",
                "S-o",
            ],
            id="sentinel-and-key",
        ),
    ],
)
def test_a_re_projected_null_sentinel_runs_its_null_test_in_the_innermost_child_set(
    values: list[str],
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A copy of a projected copy runs its null test where the child filter it runs is held.

    ``branch__shelves__books_or_none`` crosses two projections: the null test runs in the
    shelf set holding ``books_or_none``, reached through the branch set's own projection.
    """
    _ = _declare_hiding_types()

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")

    _ = BranchType
    pks = _null_sentinel_world()
    sent = [value.format(**pks) for value in values]
    shelves = library_models.Shelf.objects.order_by("pk")
    projected = _ReProjectingNullShelfFilter.get_filters()["branch__shelves__books_or_none"]
    assert isinstance(projected, ProjectedChildFilter)

    answers = {
        viewer: _null_sentinel_answer(
            _ReProjectingNullShelfFilter,
            shelves,
            "branch__shelves__books_or_none",
            sent,
            "code",
            staff=viewer == "staff",
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        pytest.param(
            ["null"],
            [
                "B-empty",
                "B-mixed",
                "B-none",
                "B-repairs",
            ],
            id="sentinel",
        ),
        pytest.param(
            ["null", "b_open"],
            [
                "B-empty",
                "B-mixed",
                "B-none",
                "B-open",
                "B-repairs",
            ],
            id="sentinel-and-key",
        ),
    ],
)
def test_a_projected_copies_own_filter_reads_its_null_sentinel(
    values: list[str],
    expected: list[str],
) -> None:
    """``ProjectedChildFilter.filter`` called directly reads its sentinel as the flat-leaf loop does.

    The value is the one the child set's form cleans: the sentinel, then the books it names.
    """
    _ = _declare_hiding_types()
    _ = _null_sentinel_world()
    books = {book.title.replace("-", "_"): book for book in library_models.Book.objects.all()}
    cleaned = [books.get(value, value) for value in values]
    request = HttpRequest()
    request.user = AnonymousUser()
    branches = library_models.Branch.objects.order_by("pk")
    filterset = _ProjectingNullBranchFilter(QueryDict(), queryset=branches, request=request)
    projected = filterset.filters["shelves__books_or_none"]

    assert sorted(projected.filter(branches, cleaned).values_list("name", flat=True)) == expected


class _ImprintRelatedFilter(RelatedFilter):
    """A forward head whose ``filter`` matches the editions carrying the chosen house's imprint."""

    @override
    def filter(
        self,
        qs: QuerySet[django_models.Model],
        value: object,
    ) -> QuerySet[django_models.Model]:
        if value in (None, ""):
            return qs
        return qs.filter(imprint=read_attr(value, "name"))


@pytest.mark.django_db
def test_a_forward_raw_head_overriding_filter_keeps_a_visible_stored_key() -> None:
    """A forward overriding head one relation away keeps parents whose key reaches a visible row.

    Its ``filter`` runs once as declared over the editions; a kept edition's own second
    publisher must be one the request may see.
    """
    _declare_publisher_types()
    sets = _forward_head_sets(
        lambda target: _ImprintRelatedFilter(target, field_name="publisher_2", null_label="NONE"),
    )
    pks = _forward_head_world()
    value = str(pks["open"])

    assert _forward_head_answer(sets, "publisher_2", value, staff=False) == ["E-open"]
    assert _forward_head_answer(sets, "publisher_2", value, staff=True) == ["E-open", "E-secret"]


def _viewer_request(viewer: str) -> HttpRequest:
    """A request whose user is staff for ``"staff"`` and anonymous otherwise."""
    request = HttpRequest()
    request.user = (
        get_user_model()(username="staff", is_staff=True) if viewer == "staff" else AnonymousUser()
    )
    return request


def _nested_sliced_branch_filter() -> type[FilterSet]:
    """A branch set whose ``shelves`` branch reads the first two shelves by ``queryset=``."""

    class NestedSlicedShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class NestedSlicedBranchFilter(FilterSet):
        shelves = RelatedFilter(
            NestedSlicedShelfFilter,
            field_name="shelves",
            queryset=library_models.Shelf.objects.order_by("pk")[:2],
        )

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    return NestedSlicedBranchFilter


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("code", "anonymous", "staff"),
    [
        pytest.param("S-open", ["Home"], ["Home"], id="inside-visible"),
        pytest.param("S-secret", [], ["Home"], id="inside-hidden"),
        pytest.param("S-secret-only", [], [], id="outside-slice"),
    ],
)
def test_a_nested_branch_through_a_sliced_queryset_keeps_the_rows_the_slice_holds(
    code: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A nested branch whose declaration's ``queryset=`` is sliced admits its visible rows there.

    The slice holds the first two shelves (``S-open`` and the hidden ``S-secret``): a shelf
    past it matches nothing for any viewer, and one in it only as the viewer sees it, on
    ``apply_sync``.
    """
    _ = _declare_hiding_types()
    branch_filter = _nested_sliced_branch_filter()
    _ = _raw_head_world()

    answers = {
        viewer: sorted(
            branch_filter.apply_sync(
                {"shelves": {"some": {"code": code}}},
                library_models.Branch.objects.order_by("pk"),
                _make_info(_viewer_request(viewer)),
            ).values_list("name", flat=True),
        )
        for viewer in ("anonymous", "staff")
    }
    assert answers == {"anonymous": anonymous, "staff": staff}


def _books() -> QuerySet[library_models.Book]:
    return library_models.Book.objects.all()


def _ordered_books() -> QuerySet[library_models.Book]:
    return library_models.Book.objects.order_by("shelf__code")


def _profiles() -> QuerySet[library_models.PatronProfile]:
    return library_models.PatronProfile.objects.all()


def _card_references() -> QuerySet[kanban_models.CardReference]:
    return kanban_models.CardReference.objects.all()


def _lending_desks() -> QuerySet[library_models.LendingDesk]:
    return library_models.LendingDesk.objects.all()


def _shelves_not_the(_rows: QuerySet[models.Model]) -> QuerySet[models.Model]:
    """The rows of another model, whatever the filter was given."""
    return library_models.Shelf.objects.all()


def _books_not_the(_rows: QuerySet[models.Model]) -> QuerySet[models.Model]:
    """Every book as a plain queryset, whatever the filter was given."""
    return library_models.Book.objects.all()


#: ``id -> (the rows a filter is given, what it returns, whether that keeps every row)``.
_CONSTRAINS_NOTHING_CASES: dict[
    str,
    tuple[
        Callable[[], QuerySet[models.Model]],
        Callable[[QuerySet[models.Model]], QuerySet[models.Model, object]],
        bool,
    ],
] = {
    "the-input": (_books, lambda rows: rows, True),
    "distinct": (_books, lambda rows: rows.distinct(), True),
    "a-trimmed-inner-join": (_books, lambda rows: rows.order_by("shelf"), True),
    "the-input-own-inner-join": (_ordered_books, lambda rows: rows.distinct(), True),
    "the-input-own-inner-join-dropped": (_ordered_books, lambda rows: rows.order_by(), True),
    "the-input-own-select-related-dropped": (
        lambda: _books().select_related("shelf"),
        lambda rows: rows.select_related(None),
        True,
    ),
    "a-predicate": (_books, lambda rows: rows.filter(title="x"), False),
    "another-model": (_books, _shelves_not_the, False),
    "another-database": (_books, lambda rows: rows.using("shard_b"), False),
    "a-set-operation": (_books, lambda rows: rows.union(rows), False),
    "a-set-operation-given": (lambda: _books().union(_books()), _books_not_the, False),
    "a-slice": (_books, lambda rows: rows[:1], False),
    "an-extra-table": (_books, lambda rows: rows.extra(tables=["library_shelf"]), False),
    "distinct-on": (_books, lambda rows: rows.distinct("title"), False),
    "distinct-on-reordered": (
        lambda: _books().distinct("title").order_by("title"),
        lambda rows: rows.order_by("title", "-pk"),
        False,
    ),
    "distinct-on-kept": (
        lambda: _books().distinct("title").order_by("title"),
        lambda rows: rows.all(),
        True,
    ),
    "a-new-outer-join": (_profiles, lambda rows: rows.select_related("favorite_genre"), True),
    "a-new-ordering-inner-join": (_books, lambda rows: rows.order_by("shelf__code"), True),
    "a-new-select-related-inner-join": (_books, lambda rows: rows.select_related("shelf"), True),
    "another-select-related-inner-join": (
        lambda: _ordered_books().select_related("shelf"),
        lambda rows: rows.select_related(None).select_related("shelf__branch"),
        True,
    ),
    "a-locked-ordering-across-a-relation": (
        _books,
        lambda rows: rows.select_for_update().order_by("shelf__code"),
        False,
    ),
    "a-lock": (_books, lambda rows: rows.select_for_update(), True),
    "a-locked-ordering-the-input-makes": (
        _ordered_books,
        lambda rows: rows.select_for_update(),
        True,
    ),
    "a-child-model-parent-column-alias": (
        _lending_desks,
        lambda rows: rows.alias(venue_name=models.F("name")),
        True,
    ),
    "a-child-model-count": (
        _lending_desks,
        lambda rows: rows.annotate(tickets=models.Count("repairticket")),
        True,
    ),
    "a-child-model-parent-column-values": (_lending_desks, lambda rows: rows.values("name"), True),
    "a-locked-ordering-across-another-key-onto-the-same-table": (
        lambda: _card_references().select_for_update().order_by("source_card__title"),
        lambda rows: rows.order_by("target_card__title"),
        False,
    ),
    "an-annotation-across-another-key-onto-the-same-table": (
        lambda: _card_references().annotate(title=models.F("source_card__title")),
        lambda _rows: _card_references().annotate(title=models.F("target_card__title")),
        False,
    ),
    "a-join-the-compiler-refuses-on-the-input": (
        lambda: _books().select_related("bogus"),
        lambda rows: rows.all(),
        False,
    ),
    "a-select-related-the-pk-projection-drops": (
        _books,
        lambda rows: rows.select_related("bogus"),
        True,
    ),
    "a-new-annotation-inner-join": (
        _books,
        lambda rows: rows.alias(branch_name=models.F("shelf__branch__name")),
        False,
    ),
    "a-new-filtered-relation-inner-join": (
        _books,
        lambda rows: rows.annotate(
            open_shelf=models.FilteredRelation("shelf", condition=models.Q(shelf__topic="open")),
        ).annotate(open_code=models.F("open_shelf__code")),
        False,
    ),
    "the-input-own-annotation-inner-join": (
        lambda: _books().alias(branch_name=models.F("shelf__branch__name")),
        lambda rows: rows.distinct(),
        True,
    ),
}


@pytest.mark.parametrize("case", list(_CONSTRAINS_NOTHING_CASES))
def test_constrains_nothing_reads_only_a_statement_keeping_every_row(case: str) -> None:
    """A result keeps every row when ``pk__in=<result>.values("pk")`` holds every input row.

    Read off the statement Django would build, without running it: anything that may drop a
    row from that membership (a predicate, another model or database, a set operation on
    either side, a slice, an extra table, ``DISTINCT ON`` or a reordering under it, an inner
    join of an annotation, an ``alias()`` or a ``FilteredRelation`` the input does not make)
    reads as constraining, and so does an ordering across a relation the subquery keeps
    (under ``select_for_update()``) and a join the compiler refuses; a ``select_related``
    or an unsliced, unlocked ordering across a relation, added or dropped, does not,
    whatever join it makes and whatever alias Django gives that join, nor does the parent
    join a multi-table-inheritance child's statement makes. Joins compare by the relations
    they follow, so another key onto a table the input joins under that alias constrains.
    """
    given, returned, keeps_every_row = _CONSTRAINS_NOTHING_CASES[case]
    rows = given()
    assert _constrains_nothing(returned(rows), rows) is keeps_every_row


def test_inert_comparison_accepts_an_inner_filtered_relation() -> None:
    """An inner ``FilteredRelation`` join the input already makes constrains nothing."""
    rows = library_models.ShelfLabel.objects.alias(
        selected=models.FilteredRelation("shelf"),
    ).filter(selected__topic="reference")
    assert _constrains_nothing(rows.all(), rows)

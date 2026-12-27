"""OptimizationPlan tests for lifecycle, ORM reconciliation, paths, ordering, and window pagination.

The plan dataclass, ``apply``, path helpers, and window-pagination functions are
not GraphQL fields. Consumer-visible SQL is
``examples/fakeshop/test_query/test_library_api.py`` and
``examples/fakeshop/test_query/test_single_parent_fastpath_api.py``.
"""

import copy
import pickle
import sys
from collections.abc import Callable
from dataclasses import fields
from types import SimpleNamespace

import pytest
from apps.kanban.models import Card, Status
from apps.library.models import Book, Genre, Issue, ReadingList, ReadingListEntry, Shelf
from apps.products.models import Category, Entry, Item, Property
from apps.scalars.models import NullableScalarSpecimen
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import F, FilteredRelation, Model, OrderBy, Prefetch, Q, QuerySet
from django.db.models.functions import Lower, Random
from django.db.models.sql import Query
from django.db.models.sql.compiler import SQLCompiler
from django.test.utils import isolate_apps
from typing_extensions import override

from django_strawberry_framework.exceptions import OptimizerError
from django_strawberry_framework.keyset import (
    CursorState,
    declared_cursor_state_for_definition,
)
from django_strawberry_framework.optimizer.plans import (
    WINDOW_ROW_NUMBER,
    WINDOW_ROW_NUMBER_REVERSED,
    WINDOW_TOTAL_COUNT,
    OptimizationPlan,
    PlannedWindow,
    PrefetchSeal,
    WindowFetch,
    _flatten_select_related,
    _IndexedList,
    _loads,
    _query_compiler,
    _reverse_order_by,
    _select_mask,
    _select_path_missing_connectors,
    append_prefetch_unique,
    append_unique,
    append_unique_many,
    apply_projection,
    apply_window_pagination,
    deterministic_order,
    diff_plan_for_queryset,
    effective_connection_order,
    effective_cursor_state,
    ends_in_unique_column,
    has_random_term,
    local_cursor_attnames,
    normalize_order_direction,
    order_entry_has_explicit_nulls,
    row_loads,
    runtime_path_from_info,
    seals_consumer_prefetch,
)
from django_strawberry_framework.utils._queryset_private import (
    queryset_prefetch_lookups,
)
from django_strawberry_framework.utils.connections import (
    ConnectionWindowBounds,
    FetchMode,
)
from tests._definition import make_definition
from tests._info import response_path
from tests._windows import make_window
from tests.optimizer._spelling_models import SpBadge, SpCard, SpParent


class TestOptimizationPlanIsEmpty:
    """``is_empty`` returns ``True`` only when all plan directives are empty."""

    def test_empty_plan(self) -> None:
        plan = OptimizationPlan()
        assert plan.is_empty is True

    def test_non_empty_select_related(self) -> None:
        plan = OptimizationPlan(select_related=["category"])
        assert plan.is_empty is False

    def test_non_empty_prefetch_related(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"])
        assert plan.is_empty is False

    def test_non_empty_only_fields(self) -> None:
        plan = OptimizationPlan(only_fields=["name"])
        assert plan.is_empty is False

    def test_non_empty_fk_id_elisions(self) -> None:
        plan = OptimizationPlan(fk_id_elisions=["ItemType.category@allItems.category"])
        assert plan.is_empty is False

    def test_non_empty_planned_resolver_keys(self) -> None:
        plan = OptimizationPlan(planned_resolver_keys=["ItemType.category@allItems.category"])
        assert plan.is_empty is False

    def test_cacheable_flag_does_not_affect_empty_state(self) -> None:
        plan = OptimizationPlan(cacheable=False)
        assert plan.is_empty is True


class TestFinalizedLookupPaths:
    """``finalize()`` flattens Django lookup paths for the strictness stash."""

    def test_flatten_select_related_paths(self) -> None:
        plan = OptimizationPlan(select_related=["item", "item__category"]).finalize()
        assert plan.finalized_lookup_paths == {"item", "item__category"}

    def test_flatten_plain_prefetch_string(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"]).finalize()
        assert plan.finalized_lookup_paths == {"items"}

    def test_flatten_nested_prefetch_objects_recursively(self) -> None:
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(prefetch_related=[outer]).finalize()
        assert plan.finalized_lookup_paths == {"items", "items__entries"}

    def test_does_not_include_resolver_keys(self) -> None:
        plan = OptimizationPlan(
            select_related=["category"],
            planned_resolver_keys=["ItemType.category@allItems.category"],
            fk_id_elisions=["ItemType.owner@allItems.owner"],
        ).finalize()
        assert plan.finalized_lookup_paths == {"category"}


class TestOptimizationPlanApply:
    """``apply`` returns a queryset with the collected directives."""

    def test_apply_empty_plan_returns_queryset_unchanged(self) -> None:
        plan = OptimizationPlan()
        qs = Category.objects.all()
        result = plan.apply(qs)
        # An empty plan should not add select_related or prefetch_related.
        assert result.query.select_related is False
        assert queryset_prefetch_lookups(result) == ()

    def test_apply_select_related(self) -> None:
        plan = OptimizationPlan(select_related=["category"])
        # Use a model that has a FK - Item.category.

        qs = Item.objects.all()
        result = plan.apply(qs)
        assert isinstance(result.query.select_related, dict)
        assert "category" in result.query.select_related

    def test_apply_prefetch_related(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"])
        qs = Category.objects.all()
        result = plan.apply(qs)
        assert "items" in queryset_prefetch_lookups(result)

    def test_apply_only_fields(self) -> None:
        plan = OptimizationPlan(only_fields=["name"])
        qs = Category.objects.all()
        result = plan.apply(qs)
        fields, is_deferred = result.query.deferred_loading
        assert fields == {"name"}
        assert is_deferred is False

    def test_apply_releases_the_query_name_join_of_a_relation_it_prefetches(self) -> None:
        """A consumer ``select_related("cards")`` yields to the planned ``Prefetch("card")``.

        ``SpParent.card`` is queried as ``cards``: the JOIN would cache the
        relation and Django would skip the prefetch, so it is released; the
        consumer's ``badge`` JOIN is on another relation and stays.
        """
        plan = OptimizationPlan(prefetch_related=[Prefetch("card", queryset=SpCard.objects.all())])
        qs = SpParent.objects.select_related("cards", "badge")

        result = plan.apply(qs)

        assert result.query.select_related == {"badge": {}}
        (lookup,) = queryset_prefetch_lookups(result)
        assert isinstance(lookup, Prefetch)
        assert lookup.prefetch_to == "card"


class TestOptimizationPlanMerge:
    """Construction-time merge operations commit complete accepted plans."""

    def test_full_merge_covers_every_directive_and_metadata_field_once(self) -> None:
        existing_seal = PrefetchSeal(own_keys=("existing-key",), model=Item, seal=_seal_as_is)
        new_seal = PrefetchSeal(own_keys=("new-key",), model=Item, seal=_seal_as_is)
        target = OptimizationPlan(
            select_related=["category"],
            prefetch_related=["items"],
            only_fields=["name"],
            fk_id_elisions=["existing-elision"],
            planned_resolver_keys=["existing-key"],
            select_path_resolver_keys={"category": ("existing-key",)},
            prefetch_path_resolver_keys={"items": ("existing-key",)},
            prefetch_path_seals={"items": existing_seal},
            hinted_below=["items__entries"],
        )
        source = OptimizationPlan(
            select_related=["category", "owner", "owner"],
            prefetch_related=["items", "properties", "properties"],
            only_fields=["name", "description", "description"],
            fk_id_elisions=["existing-elision", "new-elision", "new-elision"],
            planned_resolver_keys=["existing-key", "new-key", "new-key"],
            select_path_resolver_keys={"category": ("existing-key", "new-key", "new-key")},
            prefetch_path_resolver_keys={"items": ("existing-key", "new-key", "new-key")},
            prefetch_path_seals={"items": new_seal, "properties": new_seal},
            hinted_below=["items__entries", "owner__items"],
            cacheable=False,
        )

        target.merge_from(source)

        assert target.select_related == ["category", "owner"]
        assert target.prefetch_related == ["items", "properties"]
        assert target.only_fields == ["name", "description"]
        assert target.fk_id_elisions == ["existing-elision", "new-elision"]
        assert target.planned_resolver_keys == ["existing-key", "new-key"]
        assert target.select_path_resolver_keys == {"category": ("existing-key", "new-key")}
        assert target.prefetch_path_resolver_keys == {
            "items": ("existing-key", "new-key"),
        }
        # The first seal recorded for a path is the one the plan keeps.
        assert target.prefetch_path_seals == {"items": existing_seal, "properties": new_seal}
        assert target.hinted_below == ["items__entries", "owner__items"]
        assert target.cacheable is False

    def test_metadata_merge_excludes_child_queryset_directives(self) -> None:
        target = OptimizationPlan()
        child = OptimizationPlan(
            select_related=["category"],
            prefetch_related=["entries"],
            only_fields=["name"],
            fk_id_elisions=["child-elision"],
            planned_resolver_keys=["child-key"],
            cacheable=False,
        )

        target.merge_metadata_from(child)

        assert target.select_related == []
        assert target.prefetch_related == []
        assert target.only_fields == []
        assert target.fk_id_elisions == ["child-elision"]
        assert target.planned_resolver_keys == ["child-key"]
        assert target.cacheable is False

    def test_every_field_has_explicit_merge_ownership(self) -> None:
        """Each dataclass field is merged in full, merged as metadata, derived, or construction-only.

        ``merge_from`` carries the full set, ``merge_metadata_from`` the metadata
        set, ``finalize`` derives the ``finalized_*`` fields, and the operation
        flag, the window fetches and the supplied rows are set when a plan is built: a child
        plan's answer is its own level's, so a merge has nothing to reconcile. A new field
        fails here until it is given an owner.
        """
        full = {
            "select_related",
            "prefetch_related",
            "only_fields",
            "select_path_resolver_keys",
            "prefetch_path_resolver_keys",
            "prefetch_path_seals",
            "hinted_below",
        }
        metadata = {
            "fk_id_elisions",
            "planned_resolver_keys",
            "cacheable",
            "planned_windows",
        }
        derived = {
            "finalized_fk_id_elisions",
            "finalized_planned_resolver_keys",
            "finalized_lookup_paths",
        }
        construction = {
            "introduce_projection",
            "rows_apart",
            "window_fetches",
            "supplied",
        }
        assert {item.name for item in fields(OptimizationPlan)} == (
            full | metadata | derived | construction
        )
        target = OptimizationPlan(introduce_projection=False)
        target.merge_from(OptimizationPlan(only_fields=["name"]))
        target.merge_metadata_from(OptimizationPlan())
        assert target.introduce_projection is False


class TestOptimizationPlanFinalize:
    """``finalize`` returns a copy with tuple directives and membership frozensets."""

    def test_finalize_returns_tuples_for_list_fields(self) -> None:
        plan = OptimizationPlan(
            select_related=["category"],
            prefetch_related=["items"],
            only_fields=["name"],
            fk_id_elisions=["ItemType.category@x"],
            planned_resolver_keys=["ItemType.entries@x"],
        )
        finalized = plan.finalize()
        assert isinstance(finalized.select_related, tuple)
        assert isinstance(finalized.prefetch_related, tuple)
        assert isinstance(finalized.only_fields, tuple)
        assert isinstance(finalized.fk_id_elisions, tuple)
        assert isinstance(finalized.planned_resolver_keys, tuple)

    def test_finalize_precomputes_context_metadata_frozensets(self) -> None:
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(
            select_related=["category"],
            prefetch_related=[outer],
            fk_id_elisions=["ItemType.category@allItems.category"],
            planned_resolver_keys=["ItemType.items@allItems.items"],
        )

        finalized = plan.finalize()

        assert finalized.finalized_fk_id_elisions == frozenset(
            {"ItemType.category@allItems.category"},
        )
        assert finalized.finalized_planned_resolver_keys == frozenset(
            {"ItemType.items@allItems.items"},
        )
        assert finalized.finalized_lookup_paths == frozenset(
            {"category", "items", "items__entries"},
        )

    def test_finalize_preserves_values_and_cacheable_flag(self) -> None:
        plan = OptimizationPlan(select_related=["a", "b"], cacheable=False)
        finalized = plan.finalize()
        assert finalized.select_related == ("a", "b")
        assert finalized.cacheable is False

    def test_finalize_blocks_post_handoff_append_on_cache_isolation(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"]).finalize()
        # Tuple has no ``append``; mutation attempts raise AttributeError
        # rather than silently poisoning the plan-cache entry for the
        # next request.
        assert isinstance(plan.prefetch_related, tuple)
        assert not hasattr(plan.prefetch_related, "append")

    def test_finalize_is_idempotent(self) -> None:
        plan = OptimizationPlan(select_related=["a"]).finalize()
        again = plan.finalize()
        assert again.select_related == ("a",)
        assert isinstance(again.select_related, tuple)

    def test_apply_works_on_finalized_plan(self) -> None:
        plan = OptimizationPlan(select_related=["category"]).finalize()
        qs = Item.objects.all()
        result = plan.apply(qs)
        assert isinstance(result.query.select_related, dict)
        assert "category" in result.query.select_related


class TestPlanHelperRelocations:
    """Plan directive deduplication in indexed and ordinary sequences."""

    def test_append_unique_skips_existing_value(self) -> None:
        values: list[str] = ["a"]
        append_unique(values, "a")
        append_unique(values, "b")
        assert values == ["a", "b"]

    def test_append_unique_many_iterates_tuple(self) -> None:
        values: list[str] = []
        append_unique_many(
            values,
            ("a", "b", "a"),
        )
        assert values == ["a", "b"]

    def test_append_unique_on_finalized_tuple_raises_for_a_missing_value(self) -> None:
        plan = OptimizationPlan(only_fields=["a"]).finalize()
        assert isinstance(plan.only_fields, tuple)
        append_unique(plan.only_fields, "a")
        assert plan.only_fields == ("a",)
        with pytest.raises(AttributeError, match="'tuple' object has no attribute 'append'"):
            append_unique(plan.only_fields, "b")
        assert plan.only_fields == ("a",)

    def test_append_prefetch_unique_on_finalized_tuple_raises_for_a_missing_path(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"]).finalize()
        assert isinstance(plan.prefetch_related, tuple)
        append_prefetch_unique(plan.prefetch_related, Prefetch("items"))
        assert plan.prefetch_related == ("items",)
        with pytest.raises(AttributeError, match="'tuple' object has no attribute 'append'"):
            append_prefetch_unique(plan.prefetch_related, Prefetch("other"))
        assert plan.prefetch_related == ("items",)

    def test_append_prefetch_unique_dedupes_by_lookup_path(self) -> None:
        first = Prefetch("items", queryset=Item.objects.all())
        second = Prefetch("items", queryset=Item.objects.filter(pk__gt=0))
        values: list[str | Prefetch[str]] = []
        append_prefetch_unique(values, first)
        append_prefetch_unique(values, second)
        assert values == [first]

    def test_append_prefetch_unique_keeps_distinct_to_attrs_on_one_lookup(self) -> None:
        """Two windows on ONE relation coexist when their ``to_attr``s differ.

        The divergent-alias per-key scheme attaches one ``Prefetch``
        per response key to the SAME lookup; Django's ``prefetch_to`` replaces
        the last path segment with ``to_attr``, so the ``_lookup_path`` dedupe
        keys them apart - both survive (and a true duplicate still dedupes).
        """
        first = Prefetch("items", queryset=Item.objects.all(), to_attr="_dst_items$a_connection")
        second = Prefetch("items", queryset=Item.objects.all(), to_attr="_dst_items$b_connection")
        duplicate = Prefetch(
            "items",
            queryset=Item.objects.filter(pk__gt=0),
            to_attr="_dst_items$a_connection",
        )
        values: list[str | Prefetch[str]] = []
        append_prefetch_unique(values, first)
        append_prefetch_unique(values, second)
        append_prefetch_unique(values, duplicate)
        assert values == [first, second]

    def test_plan_default_lists_use_indexed_append_unique(self) -> None:
        plan = OptimizationPlan()
        assert isinstance(plan.only_fields, _IndexedList)

        append_unique(plan.only_fields, "name")
        append_unique(plan.only_fields, "name")
        append_unique(plan.only_fields, "id")

        assert plan.only_fields == ["name", "id"]

    def test_plan_default_prefetch_list_indexes_by_lookup_path(self) -> None:
        first = Prefetch("items", queryset=Item.objects.all())
        second = Prefetch("items", queryset=Item.objects.filter(pk__gt=0))
        plan = OptimizationPlan()
        assert isinstance(plan.prefetch_related, _IndexedList)

        append_prefetch_unique(plan.prefetch_related, first)
        append_prefetch_unique(plan.prefetch_related, second)

        assert plan.prefetch_related == [first]


class TestFlattenSelectRelated:
    """``_flatten_select_related`` normalizes Django's three select_related shapes."""

    def test_false_returns_empty_set(self) -> None:
        assert _flatten_select_related(False) == set()  # noqa: FBT003 - the bool is the value under test

    def test_true_returns_empty_set_for_wildcard(self) -> None:
        # A wildcard ``select_related()`` cannot safely justify
        # dropping explicit optimizer entries because the wildcard only
        # follows non-null FKs.  Treat as no overlap.
        assert _flatten_select_related(True) == set()  # noqa: FBT003 - the bool is the value under test

    def test_dict_flattens_to_top_level_paths(self) -> None:
        assert _flatten_select_related({"category": {}}) == {"category"}

    def test_dict_flattens_nested_chains(self) -> None:
        assert _flatten_select_related({"category": {"parent": {}}}) == {
            "category",
            "category__parent",
        }

    def test_none_or_non_dict_returns_empty_set(self) -> None:
        assert _flatten_select_related(None) == set()
        assert _flatten_select_related("invalid") == set()
        assert _flatten_select_related(123) == set()
        assert _flatten_select_related([1, 2]) == set()


class TestDiffPlanForQueryset:
    """``diff_plan_for_queryset`` reconciles plan vs. queryset without mutating the plan."""

    def test_returns_same_instances_when_nothing_to_drop(self) -> None:
        plan = OptimizationPlan(select_related=["category"], prefetch_related=["items"])
        qs = Category.objects.all()
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan is plan
        assert delta_qs is qs

    def test_drops_select_related_already_on_queryset(self) -> None:
        plan = OptimizationPlan(select_related=["category"])
        qs = Item.objects.select_related("category")
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan is not plan
        assert delta_plan.select_related == ()
        assert delta_qs is qs
        # Original plan is untouched - the plan cache reuses it across requests.
        assert plan.select_related == ["category"]

    def test_drops_chained_select_related(self) -> None:
        plan = OptimizationPlan(select_related=["item__category"])
        qs = Entry.objects.select_related("item__category")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan.select_related == ()

    def test_wildcard_select_related_does_not_drop_explicit_entries(self) -> None:
        # A wildcard ``select_related()`` follows only non-null FKs; the
        # optimizer may name nullable FKs explicitly.  Treat the
        # wildcard as no overlap and pass entries through unchanged.  The
        # wildcard query state is set directly because that state, not the
        # call spelling that produces it, is the contract under test.
        plan = OptimizationPlan(select_related=["item", "property"])
        qs = Entry.objects.all()
        qs.query.select_related = True
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan is plan
        assert delta_plan.select_related == ["item", "property"]

    def test_drops_string_prefetch_already_on_queryset(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"])
        qs = Category.objects.prefetch_related("items")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()
        assert plan.prefetch_related == ["items"]

    def test_consumer_prefetch_by_accessor_owns_the_query_name_join(self) -> None:
        """``Prefetch("card", queryset=...)`` owns the JOIN ``cards`` of the same relation.

        ``SpParent.card`` is queried as ``cards``. The JOIN, its key and the
        ``only()`` entries beneath it leave the plan; the JOIN planned through it
        becomes a prefetch lookup spelled in accessors (``card__parent``), and the
        JOIN of the unrelated ``badge`` stays.
        """
        plan = OptimizationPlan(
            select_related=["cards", "cards__parent", "badge"],
            only_fields=[
                "code",
                "cards__name",
                "cards__parent__code",
                "badge__name",
            ],
            planned_resolver_keys=["cards-key", "parent-key", "badge-key"],
            select_path_resolver_keys={
                "cards": ("cards-key",),
                "cards__parent": ("parent-key",),
                "badge": ("badge-key",),
            },
        )
        qs = SpParent.objects.prefetch_related(Prefetch("card", queryset=SpCard.objects.all()))

        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)

        assert delta_qs is qs
        assert delta_plan.select_related == ("badge",)
        assert delta_plan.prefetch_related == ("card__parent",)
        assert delta_plan.only_fields == ("code", "badge__name")
        assert delta_plan.planned_resolver_keys == ("parent-key", "badge-key")

    def test_consumer_prefetch_by_accessor_leaves_the_join_it_does_not_name(self) -> None:
        """The control: ``Prefetch("badge", queryset=...)`` owns ``badge`` and leaves ``cards``."""
        plan = OptimizationPlan(
            select_related=["cards", "badge"],
            only_fields=["cards__name", "badge__name"],
            planned_resolver_keys=["cards-key", "badge-key"],
            select_path_resolver_keys={"cards": ("cards-key",), "badge": ("badge-key",)},
        )
        qs = SpParent.objects.prefetch_related(Prefetch("badge", queryset=SpBadge.objects.all()))

        delta_plan, _ = diff_plan_for_queryset(plan, qs)

        assert delta_plan.select_related == ("cards",)
        assert delta_plan.only_fields == ("cards__name",)
        assert delta_plan.planned_resolver_keys == ("cards-key",)

    def test_consumer_join_by_query_name_keeps_its_prefetch_by_accessor(self) -> None:
        """The consumer's own JOIN ``cards`` caches ``card``, so its ``Prefetch("card")`` owns nothing."""
        plan = OptimizationPlan(
            select_related=["cards"],
            planned_resolver_keys=["cards-key"],
            select_path_resolver_keys={"cards": ("cards-key",)},
        )
        qs = SpParent.objects.select_related("cards").prefetch_related(
            Prefetch("card", queryset=SpCard.objects.all()),
        )

        delta_plan, _ = diff_plan_for_queryset(plan, qs)

        assert delta_plan.select_related == ()
        assert delta_plan.planned_resolver_keys == ("cards-key",)

    def test_consumer_prefetch_object_suppresses_plan_string(self) -> None:
        plan = OptimizationPlan(prefetch_related=["items"])
        qs = Category.objects.prefetch_related(Prefetch("items", queryset=Item.objects.all()))
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()

    def test_partial_overlap_keeps_remaining_entries(self) -> None:
        plan = OptimizationPlan(select_related=["item", "property"])
        qs = Entry.objects.select_related("item")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan.select_related == ("property",)
        assert plan.select_related == ["item", "property"]

    def test_carries_over_metadata_fields(self) -> None:
        plan = OptimizationPlan(
            select_related=["category"],
            only_fields=["name"],
            fk_id_elisions=["ItemType.category@allItems.category"],
            planned_resolver_keys=["ItemType.category@allItems.category"],
            cacheable=False,
        ).finalize()
        qs = Item.objects.select_related("category")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan.only_fields == ("name",)
        assert delta_plan.fk_id_elisions == ("ItemType.category@allItems.category",)
        assert delta_plan.planned_resolver_keys == ("ItemType.category@allItems.category",)
        assert delta_plan.finalized_lookup_paths == frozenset()
        assert delta_plan.cacheable is False

    @pytest.mark.parametrize(
        "consumer_lookups",
        [
            # The consumer's ``"items__entries"`` carries no info the optimizer's nested
            # ``Prefetch`` lacks; stripping it avoids the ``'items' lookup was already
            # seen with a different queryset`` ValueError without sacrificing projection.
            ("items__entries",),
            # Exact plus descendant: both plain strings are absorbed, so Django does not
            # see the implicit ``items`` from ``items__entries`` colliding with the
            # explicit ``Prefetch("items", ...)``.
            ("items", "items__entries"),
            # A bare ``"items"`` vs the optimizer's ``Prefetch("items", queryset=...)``
            # carrying nested chains: the optimizer wins.
            ("items",),
        ],
        ids=[
            "descendant_string_absorbed_by_optimizer_prefetch",
            "exact_plus_descendant_strings_both_absorbed",
            "plain_string_replaced_by_optimizer_nested_prefetch",
        ],
    )
    def test_consumer_plain_strings_absorbed_by_optimizer_nested_prefetch(
        self,
        consumer_lookups: tuple[str, ...],
    ) -> None:
        # Consumer plain strings on the optimizer's subtree carry no info its nested
        # ``Prefetch`` lacks: they are stripped from the queryset and the optimizer
        # entry is kept.
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(prefetch_related=[outer])
        qs = Category.objects.prefetch_related(*consumer_lookups)
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == (outer,)
        assert delta_qs is not qs
        assert queryset_prefetch_lookups(delta_qs) == ()

    def test_optimizer_does_not_strip_consumer_descendants_it_does_not_cover(self) -> None:
        # When the optimizer's own subtree does not cover
        # every consumer descendant on the same subtree, absorbing
        # would silently drop data. Drop the optimizer entry instead;
        # the consumer's deeper prefetch is preserved.
        outer = Prefetch("items", queryset=Item.objects.only("name"))  # no nested chain
        plan = OptimizationPlan(prefetch_related=[outer])
        qs = Category.objects.prefetch_related("items__entries")
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()
        assert delta_qs is qs
        assert {getattr(e, "prefetch_to", e) for e in queryset_prefetch_lookups(delta_qs)} == {
            "items__entries",
        }

    def test_optimizer_can_absorb_consumer_path_only_when_covered(self) -> None:
        # Variant: consumer has both a covered descendant and an
        # uncovered descendant. The uncovered one tips the decision -
        # we drop the optimizer to keep the consumer's full subtree.
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(prefetch_related=[outer])
        qs = Category.objects.prefetch_related("items__entries", "items__properties")
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()
        assert delta_qs is qs

    def test_consumer_descendant_with_custom_prefetch_drops_optimizer(self) -> None:
        # When any consumer entry on the subtree is a custom
        # ``Prefetch`` (not just a bare string), we cannot losslessly
        # absorb it; drop the optimizer entry to preserve the
        # consumer's explicit subtree.
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(prefetch_related=[outer])
        consumer_descendant = Prefetch("items__entries", queryset=Entry.objects.all())
        qs = Category.objects.prefetch_related(consumer_descendant)
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()
        assert delta_qs is qs
        assert queryset_prefetch_lookups(delta_qs) == (consumer_descendant,)

    def test_upgrade_preserves_other_consumer_prefetches(self) -> None:
        # When upgrading a single consumer plain string to the
        # optimizer's ``Prefetch``, any unrelated consumer prefetches
        # must survive the queryset rewrite.
        inner = Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))
        outer = Prefetch("items", queryset=Item.objects.prefetch_related(inner))
        plan = OptimizationPlan(prefetch_related=[outer])
        unrelated = Prefetch("properties", queryset=Property.objects.all())
        qs = Category.objects.prefetch_related("items", unrelated)
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == (outer,)
        assert delta_qs is not qs
        assert queryset_prefetch_lookups(delta_qs) == (unrelated,)

    def test_keeps_only_fields_when_consumer_applied_only_and_apply_unions(self) -> None:
        # Django's ``QuerySet.only(...).only(...)`` replaces (not merges) the
        # deferred-field set, so the diff leaves ``only_fields`` alone and the
        # projection writer spells out the union: the consumer's columns and
        # the selection's both load, neither side lazy-loads per row.
        plan = OptimizationPlan(select_related=["category"], only_fields=["id", "category_id"])
        qs = Item.objects.only("name")
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan is plan
        assert delta_qs is qs
        fields, is_deferred = delta_plan.apply(delta_qs).query.deferred_loading
        assert fields == {"id", "category_id", "name"}
        assert is_deferred is False

    def test_keeps_only_fields_when_consumer_did_not_apply_only(self) -> None:
        # Counterpart to the drop case: without a consumer ``.only()``,
        # the optimizer's ``only_fields`` passes through unchanged and
        # ``apply()`` applies it.
        plan = OptimizationPlan(only_fields=["id"])
        qs = Item.objects.all()
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan is plan
        assert delta_plan.only_fields == ["id"]
        applied = delta_plan.apply(delta_qs)
        fields, is_deferred = applied.query.deferred_loading
        assert fields == {"id"}
        assert is_deferred is False

    def test_keeps_only_fields_when_consumer_used_defer(self) -> None:
        # Django's ``defer(a).only(a, b)`` silently keeps ``a`` deferred, so the
        # projection writer un-defers what the plan reads and keeps the rest of
        # the consumer's ``defer()``: the loaded set is the union of both sides.
        plan = OptimizationPlan(only_fields=["id", "name"])
        qs = Item.objects.defer("name", "description")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        assert delta_plan is plan
        fields, is_deferred = delta_plan.apply(qs).query.deferred_loading
        assert fields == {"description"}
        assert is_deferred is True

    def test_unions_with_the_consumer_effective_only_when_chained(self) -> None:
        # Django's chained ``.only().only()`` collapses to the most recent
        # argument; the union reads that effective set.
        plan = OptimizationPlan(only_fields=["id"])
        qs = Item.objects.only("name").only("category_id")
        delta_plan, _ = diff_plan_for_queryset(plan, qs)
        fields, _ = delta_plan.apply(qs).query.deferred_loading
        assert fields == {"id", "category_id"}

    def test_consumer_prefetch_with_queryset_keeps_consumer_drops_optimizer(self) -> None:
        # When the consumer passes their own ``Prefetch`` with a custom
        # queryset, we cannot losslessly replace it.  Consumer wins,
        # optimizer is dropped (any nested optimizer work is sacrificed
        # - the consumer chose to manage this branch explicitly).
        consumer_pf = Prefetch("items", queryset=Item.objects.all())
        opt_pf = Prefetch("items", queryset=Item.objects.prefetch_related("entries"))
        plan = OptimizationPlan(prefetch_related=[opt_pf])
        qs = Category.objects.prefetch_related(consumer_pf)
        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)
        assert delta_plan.prefetch_related == ()
        assert delta_qs is qs
        assert queryset_prefetch_lookups(delta_qs) == (consumer_pf,)

    def test_consumer_custom_prefetch_survives_redundant_trailing_string(self) -> None:
        """A duplicate bare lookup never hides the consumer's custom queryset.

        Django accepts ``Prefetch("items", queryset=...)`` followed by the
        redundant ``"items"`` string and keeps the first custom queryset. The
        optimizer must inspect both same-path entries rather than collapsing
        them to the trailing string and replacing a permission filter.
        """
        consumer_pf = Prefetch(
            "items",
            queryset=Item.objects.filter(is_private=False),
        )
        opt_pf = Prefetch(
            "items",
            queryset=Item.objects.only("id", "category_id"),
        )
        plan = OptimizationPlan(prefetch_related=[opt_pf])
        qs = Category.objects.prefetch_related(consumer_pf, "items")

        delta_plan, delta_qs = diff_plan_for_queryset(plan, qs)

        assert delta_plan.prefetch_related == ()
        assert delta_qs is qs
        assert queryset_prefetch_lookups(delta_qs) == (consumer_pf, "items")


def _seal_as_is(seed: QuerySet[Model] | None, _info: object) -> QuerySet[Model]:
    """A target hook that admits every row of the seed (the default manager without one)."""
    return seed if seed is not None else Item.objects.all()


def _sealed_items_plan(seal: PrefetchSeal) -> OptimizationPlan:
    """A category plan prefetching ``items`` through a hooked target, its child planning ``nested``."""
    return OptimizationPlan(
        prefetch_related=[Prefetch("items", queryset=Item.objects.all())],
        planned_resolver_keys=["items-key", "nested-key"],
        prefetch_path_resolver_keys={"items": ("items-key", "nested-key")},
        prefetch_path_seals={"items": seal},
    ).finalize()


class TestConsumerPrefetchSeal:
    """A consumer ``Prefetch`` onto a sealed path that the hook cannot narrow wins unsealed."""

    def test_sliced_seed_is_not_sealed(self) -> None:
        seeds: list[QuerySet[Model] | None] = []

        def _recording_seal(seed: QuerySet[Model] | None, info: object) -> QuerySet[Model]:
            seeds.append(seed)
            return _seal_as_is(seed, info)

        plan = _sealed_items_plan(
            PrefetchSeal(own_keys=("items-key",), model=Item, seal=_recording_seal),
        )
        consumer = Prefetch("items", queryset=Item.objects.order_by("pk")[:2])
        queryset = Category.objects.prefetch_related(consumer)

        delta_plan, delta_qs = diff_plan_for_queryset(plan, queryset)

        assert seeds == []
        assert delta_plan.prefetch_related == ()
        assert delta_plan.planned_resolver_keys == ()
        assert queryset_prefetch_lookups(delta_qs) == (consumer,)

    @pytest.mark.parametrize(
        ("seals", "lookups", "expected"),
        [
            pytest.param(False, ("items__entries",), False, id="no-seals"),
            pytest.param(True, ("items__entries",), True, id="beneath-sealed-path"),
            pytest.param(True, ("items",), True, id="on-sealed-path"),
            pytest.param(True, ("properties",), False, id="elsewhere"),
        ],
    )
    def test_seals_consumer_prefetch_reads_the_consumer_lookups(
        self,
        lookups: tuple[str, ...],
        *,
        seals: bool,
        expected: bool,
    ) -> None:
        plan = (
            _sealed_items_plan(PrefetchSeal(own_keys=("items-key",), model=Item, seal=_seal_as_is))
            if seals
            else OptimizationPlan(prefetch_related=["items"]).finalize()
        )

        assert (
            seals_consumer_prefetch(plan, Category.objects.prefetch_related(*lookups)) is expected
        )

    @pytest.mark.parametrize(
        ("queryset", "expected"),
        [
            pytest.param(Item.objects.order_by("pk"), True, id="supplies-the-window"),
            pytest.param(None, False, id="no-queryset"),
        ],
    )
    def test_seals_consumer_prefetch_for_a_window_to_walk_again(
        self,
        queryset: QuerySet[Item] | None,
        *,
        expected: bool,
    ) -> None:
        """A reused plan whose window a consumer supplies is walked again, hooks included.

        Pages read per parent row share one plan for the request, and which of them builds
        it depends on how the event loop schedules them, so no request pins this.
        """
        window = (Category._meta.get_field("items"), None)
        plan = OptimizationPlan(window_fetches={window: []}).finalize()
        source = Category.objects.prefetch_related(Prefetch("items", queryset=queryset))

        assert seals_consumer_prefetch(plan, source) is expected

    @staticmethod
    def _items_beneath_category(*lookups: Prefetch[str] | str) -> QuerySet[Item]:
        """Items whose category a consumer ``Prefetch`` loads, its queryset running ``lookups``."""
        categories = Category.objects.prefetch_related(*lookups)
        return Item.objects.prefetch_related(Prefetch("category", queryset=categories))

    @pytest.mark.parametrize(
        ("lookup", "expected"),
        [
            pytest.param("items", True, id="on-sealed-path"),
            pytest.param("properties", False, id="elsewhere"),
        ],
    )
    def test_seals_consumer_prefetch_reads_the_lookups_nested_in_a_consumer_queryset(
        self,
        lookup: str,
        *,
        expected: bool,
    ) -> None:
        """A lookup on a consumer ``Prefetch``'s queryset meets the seal at its full path."""
        seal = PrefetchSeal(own_keys=("items-key",), model=Item, seal=_seal_as_is)
        plan = OptimizationPlan(prefetch_path_seals={"category__items": seal}).finalize()

        assert seals_consumer_prefetch(plan, self._items_beneath_category(lookup)) is expected

    @pytest.mark.parametrize(
        ("nested", "keys"),
        [
            pytest.param("items", ("items-key",), id="covered-string"),
            pytest.param(
                Prefetch("items", queryset=Item.objects.order_by("pk")[:2]),
                (),
                id="sliced-rows",
            ),
        ],
    )
    def test_path_sealed_for_a_lookup_beneath_it_is_decided_again_among_the_nested_lookups(
        self,
        nested: Prefetch[str] | str,
        keys: tuple[str, ...],
    ) -> None:
        """A plain nested lookup leaves the path sealed; rows the hook cannot narrow win it."""
        path = "category__items"
        plan = OptimizationPlan(
            prefetch_related=[Prefetch(path, queryset=Item.objects.all())],
            planned_resolver_keys=["items-key", "nested-key"],
            prefetch_path_resolver_keys={path: ("items-key", "nested-key")},
            prefetch_path_seals={
                path: PrefetchSeal(own_keys=("items-key",), model=Item, seal=_seal_as_is),
            },
        ).finalize()
        queryset = self._items_beneath_category(nested).prefetch_related(f"{path}__entries")

        delta_plan, _delta_qs = diff_plan_for_queryset(plan, queryset)

        assert delta_plan.prefetch_related == (f"{path}__entries",)
        assert delta_plan.planned_resolver_keys == keys


class TestRuntimePathFromInfo:
    """``runtime_path_from_info`` reads graphql-core's ``Path.as_list``."""

    def test_strips_list_indexes(self) -> None:
        """Integer (list-index) keys are skipped; string keys/aliases kept."""
        info = SimpleNamespace(path=response_path("allItems", 0, "cat"))
        assert runtime_path_from_info(info) == ("allItems", "cat")

    def test_absent_path_is_empty(self) -> None:
        """No path (an ``info`` carrying none) is the empty runtime path."""
        assert runtime_path_from_info(SimpleNamespace(path=None)) == ()


class TestApplyWindowPagination:
    """``apply_window_pagination`` annotation + range-filter mechanism (spec-033 Decision 4)."""

    def _windowed(
        self,
        *,
        offset: int = 0,
        limit: int | None = None,
        reverse: bool = False,
        with_total_count: bool = True,
        next_page_probe: bool = False,
    ) -> QuerySet[Item]:
        return apply_window_pagination(
            Item.objects.all(),
            partition_by="category_id",
            order_by=["name", "pk"],
            offset=offset,
            limit=limit,
            reverse=reverse,
            with_total_count=with_total_count,
            next_page_probe=next_page_probe,
        )

    def test_annotates_row_number_and_total_count(self) -> None:
        """Both window annotations land under the ``_dst_*`` reserved names."""
        qs = self._windowed(offset=0, limit=3)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT in annotations
        sql = str(qs.query).upper()
        assert "ROW_NUMBER()" in sql
        assert "COUNT(" in sql

    def test_ambiguous_shapes_keep_partition_marker_row(self) -> None:
        """``offset > 0`` / ``limit == 0`` windows keep each partition's row 1.

        In the forward offset domain, row 1 identifies a nonempty partition
        even when the page is empty (spec-033 Decision 5). With count enabled,
        the marker carries the partition count. The SQL includes both the
        range bound and the ``row_number == 1`` alternative.
        """
        overshot = self._windowed(offset=5, limit=2)
        sql = str(overshot.query).upper()
        assert "> 5" in sql
        assert "<= 7" in sql
        assert "= 1" in sql  # the marker alternative
        assert " OR " in sql

        first_zero = self._windowed(offset=0, limit=0)
        sql = str(first_zero.query).upper()
        assert "= 1" in sql

        # Unbounded overshoot (offset without a finite limit) still markers.
        unbounded = self._windowed(offset=3, limit=None)
        sql = str(unbounded.query).upper()
        assert "> 3" in sql
        assert "= 1" in sql

    def test_unambiguous_shapes_plan_no_marker(self) -> None:
        """Plain ``first: N`` (offset 0, positive bound) and reverse windows add no marker."""
        plain = self._windowed(offset=0, limit=3)
        sql = str(plain.query).upper()
        assert "<= 3" in sql
        assert " OR " not in sql

        # The reversed (last-only) window never markers, even at ``limit == 0``.
        reverse_zero = self._windowed(offset=0, limit=0, reverse=True)
        sql = str(reverse_zero.query).upper()
        assert WINDOW_ROW_NUMBER_REVERSED.upper() in sql
        assert " OR " not in sql

    def test_with_total_count_false_omits_count_annotation(self) -> None:
        """``with_total_count=False`` drops the count window, keeping the row filters.

        The conditional-count contract (spec-033 Decision 4):
        the walker passes ``False`` when nothing in the selection observes the
        count; the row-number annotation and its range filters are untouched.
        """
        qs = self._windowed(offset=2, limit=3, with_total_count=False)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT not in annotations
        sql = str(qs.query).upper()
        assert "ROW_NUMBER()" in sql
        assert WINDOW_TOTAL_COUNT.upper() not in sql
        # The range filters still apply without the count annotation.
        assert ">" in sql
        assert "<=" in sql

    def test_next_page_probe_overfetches_one_row_without_the_count(self) -> None:
        """``next_page_probe=True`` bounds to ``limit + 1`` and drops the count.

        The count-free ``hasNextPage`` render: the plain first page fetches ONE
        sentinel row past the page (``<= 4`` for ``first: 3``, not ``<= 3``) and
        omits ``_dst_total_count`` entirely - the resolver derives ``hasNextPage``
        from the sentinel's presence. The renderer reads ``fetch_upper_bound``
        and never mentions the probe itself.
        """
        qs = self._windowed(offset=0, limit=3, with_total_count=False, next_page_probe=True)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT not in annotations
        sql = str(qs.query).upper()
        assert "<= 4" in sql  # the n+1 sentinel bound
        assert "<= 3" not in sql  # NOT the plain page bound
        assert " OR " not in sql  # a probe is not a marker shape

    def test_next_page_probe_composes_with_marker_on_the_offset_page(self) -> None:
        """The bounded forward offset page overfetches the sentinel AND markers.

        ``next_page_probe`` engages on the offset page too, composing with the
        marker: the range bound becomes ``<= offset + limit + 1`` (the n+1 sentinel
        via ``fetch_upper_bound``) OR'd with the ``= 1`` marker alternative, and no
        count is annotated. This is load-bearing - the offset page
        stops paying ``Count(1) OVER`` for a ``hasNextPage``-only selection.
        """
        qs = self._windowed(offset=2, limit=3, with_total_count=False, next_page_probe=True)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT not in annotations
        sql = str(qs.query).upper()
        assert "> 2" in sql
        assert "<= 6" in sql  # offset 2 + limit 3 + 1 sentinel
        assert "<= 5" not in sql  # NOT the plain page bound
        assert "= 1" in sql  # the marker alternative
        assert " OR " in sql  # marker composes with the probe bound

    def test_next_page_probe_inert_on_the_unbounded_offset_shape(self) -> None:
        """The probe flag stays inert on the unbounded offset page (no finite bound).

        An ``after``-offset window with no ``first`` has no upper bound for the
        sentinel to sit past, so ``window_range_plan`` drops the probe and the
        window keeps its marker-only shape (``> offset`` OR ``= 1``).
        """
        qs = self._windowed(offset=3, limit=None, next_page_probe=True)
        sql = str(qs.query).upper()
        assert "> 3" in sql
        assert "= 1" in sql  # marker only
        assert "<= " not in sql  # no finite fetch ceiling

    @pytest.mark.parametrize("offset", [0, 2], ids=["first-page", "offset-page"])
    def test_engaged_probe_with_count_is_rejected(self, offset: int) -> None:
        """An engaged-probe window that also annotates the count fails loudly.

        The probe/count mutual-exclusion contract at the ORM window entry point
        (``utils/connections.py::assert_window_fetch_mode``): a probe-eligible
        window (the plain first page OR the bounded forward offset page) with
        ``next_page_probe=True`` engages the overfetch, so ``with_total_count=True``
        is a planner bug - the sentinel would leak as a real edge. The unbounded
        offset case is inert and stays allowed
        (``test_next_page_probe_inert_on_the_unbounded_offset_shape`` above).
        """
        with pytest.raises(OptimizerError, match="mutually exclusive"):
            self._windowed(offset=offset, limit=3, with_total_count=True, next_page_probe=True)

    def test_with_total_count_false_reverse_branch_still_bounds(self) -> None:
        """The reverse (last-only) branch honors ``with_total_count=False`` too."""
        qs = self._windowed(offset=0, limit=2, reverse=True, with_total_count=False)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER_REVERSED in annotations
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT not in annotations
        assert "<= 2" in str(qs.query).upper()

    def test_applies_order_by_to_queryset_not_just_the_window(self) -> None:
        """The deterministic order is applied to the queryset's own ``ORDER BY``.

        The SQL window orders the ROW-NUMBER values, but Django hands prefetched
        instances to ``to_attr`` in the queryset's own return order; the fast path
        consumes ``rows`` as forward-ordered. So the same ``order_by`` tuple must
        drive ``queryset.order_by`` too, or the fast path can diverge from the
        fallback pipeline when DB return order != connection order
        (spec-033 Decision 4, cursor-parity). Forward order applies in BOTH
        branches.
        """
        forward = self._windowed(offset=0, limit=3)
        assert tuple(forward.query.order_by) == ("name", "pk")
        reverse = self._windowed(offset=0, limit=2, reverse=True)
        assert tuple(reverse.query.order_by) == ("name", "pk")

    def test_forward_window_filters_offset_and_upper_bound(self) -> None:
        """A forward window with offset+limit filters ``__gt`` offset and ``__lte`` offset+limit."""
        qs = self._windowed(offset=2, limit=3)
        where = str(qs.query).upper()
        # Window-function filters wrap the queryset in a subquery with the
        # row-number predicates; both bounds must appear.
        assert WINDOW_ROW_NUMBER.upper() in where
        # offset filter (> 2) and upper-bound filter (<= 5) both present.
        assert "> 2" in where
        assert "<= 5" in where

    def test_no_offset_skips_lower_filter(self) -> None:
        """``offset == 0`` applies only the upper-bound filter."""
        qs = self._windowed(offset=0, limit=3)
        # The annotations are present; only the upper-bound filter applies.
        assert WINDOW_ROW_NUMBER in qs.query.annotations
        sql = str(qs.query).upper()
        assert "<= 3" in sql
        assert " > " not in sql

    def test_reverse_branch_uses_reversed_row_number(self) -> None:
        """The reverse (last-only) branch annotates ``_dst_row_number_reversed`` and bounds it."""
        qs = self._windowed(offset=0, limit=2, reverse=True)
        annotations = qs.query.annotations
        assert WINDOW_ROW_NUMBER_REVERSED in annotations
        # The reversed window still annotates the forward row number + total count.
        assert WINDOW_ROW_NUMBER in annotations
        assert WINDOW_TOTAL_COUNT in annotations
        # The reversed window MUST be bounded to ``limit`` rows (annotation alone
        # over-fetches every child row).
        sql = str(qs.query).upper()
        assert WINDOW_ROW_NUMBER_REVERSED.upper() in sql
        assert "<= 2" in sql

    def test_reverse_branch_applies_offset_filter_when_present(self) -> None:
        """``reverse=True`` with a non-zero ``offset`` still applies the forward gt-filter.

        The walker never plans this combination (``after`` + ``last`` raises
        ``UnwindowableConnection`` at bounds derivation), but the helper's
        contract is the full ``(offset, limit, reverse)`` surface for direct
        callers: the forward offset filter composes with the reversed bound
        rather than being silently dropped.
        """
        qs = self._windowed(offset=2, limit=3, reverse=True)
        sql = str(qs.query).upper()
        assert "> 2" in sql
        assert WINDOW_ROW_NUMBER_REVERSED.upper() in sql
        assert "<= 3" in sql

    def test_reverse_branch_with_none_limit_adds_no_upper_filter(self) -> None:
        """``reverse=True, limit=None`` annotates the reversed window but adds no bound.

        Guards that the limit-vs-``None`` decision lives in the caller
        (``_connection_window_slice_from_arguments`` passes the literal
        ``last`` for the reverse branch); ``apply_window_pagination`` itself
        still no-ops on ``None``.
        """
        qs = self._windowed(offset=0, limit=None, reverse=True)
        assert WINDOW_ROW_NUMBER_REVERSED in qs.query.annotations
        assert "<=" not in str(qs.query).upper()

    def test_unbounded_limit_skips_upper_filter(self) -> None:
        """``limit is None`` (no upper bound) annotates but adds no ``__lte`` row filter."""
        qs = self._windowed(offset=1, limit=None)
        # Annotation present; offset filter applies, but no finite upper bound.
        assert WINDOW_ROW_NUMBER in qs.query.annotations
        sql = str(qs.query).upper()
        assert "> 1" in sql
        assert "<=" not in sql

    def test_maxsize_limit_skips_upper_filter(self) -> None:
        """``sys.maxsize`` (relay's no-limit sentinel) adds no upper-bound filter."""
        qs = self._windowed(offset=0, limit=sys.maxsize)
        assert WINDOW_ROW_NUMBER in qs.query.annotations
        sql = str(qs.query).upper()
        assert "<=" not in sql
        assert " > " not in sql

    def test_annotations_compose_with_only(self) -> None:
        """Window annotations survive a ``.only()`` projection (annotations, not columns)."""
        qs = apply_window_pagination(
            Item.objects.only("name", "category_id"),
            partition_by="category_id",
            order_by=["name", "pk"],
            offset=0,
            limit=3,
        )
        assert WINDOW_ROW_NUMBER in qs.query.annotations
        assert WINDOW_TOTAL_COUNT in qs.query.annotations


class TestOrderEntryHasExplicitNulls:
    """``order_entry_has_explicit_nulls`` is the shared OrderBy NULLS vocabulary gate."""

    def test_string_refs_never_carry_nulls(self) -> None:
        assert order_entry_has_explicit_nulls("title") is False
        assert order_entry_has_explicit_nulls("-title") is False

    def test_plain_orderby_is_not_explicit(self) -> None:
        assert order_entry_has_explicit_nulls(F("title").asc()) is False
        assert order_entry_has_explicit_nulls(F("title").desc()) is False

    def test_nulls_first_or_last_is_explicit(self) -> None:
        assert order_entry_has_explicit_nulls(F("title").asc(nulls_first=True)) is True
        assert order_entry_has_explicit_nulls(F("title").desc(nulls_last=True)) is True


class TestDeterministicOrder:
    """The deterministic order rule has one source, which the planner and ``connection.py`` share."""

    def test_ends_in_unique_column_string_refs(self) -> None:
        """String order refs: pk / attname / unique field are unique; non-unique are not."""
        assert ends_in_unique_column(("id",), Category) is True
        assert ends_in_unique_column(("pk",), Category) is True
        assert ends_in_unique_column(("name",), Category) is True  # Category.name unique=True
        assert ends_in_unique_column(("-name",), Category) is True  # leading '-' stripped
        assert ends_in_unique_column(("name",), Item) is False  # Item.name unique=False
        assert ends_in_unique_column(("category__name",), Item) is False  # relation path
        assert ends_in_unique_column(("item_count",), Category) is False  # annotation alias
        assert ends_in_unique_column((), Category) is False  # unordered

    def test_ends_in_unique_column_expression_refs(self) -> None:
        """``F`` expression terminals read the wrapped column name."""
        assert ends_in_unique_column((F("name").asc(),), Category) is True  # unique
        assert ends_in_unique_column((F("name").asc(),), Item) is False  # non-unique

    def test_ends_in_unique_column_bare_f_expression(self) -> None:
        """Bare ``F`` expression terminals read the wrapped column name directly."""
        assert ends_in_unique_column((F("name"),), Category) is True  # unique
        assert ends_in_unique_column((F("name"),), Item) is False  # non-unique
        assert ends_in_unique_column((F("id"),), Item) is True  # unique pk
        assert deterministic_order((F("id"),), Item) == (F("id"),)

    def test_ends_in_unique_column_unnameable_terminal(self) -> None:
        """A transform terminal (no readable column name) is treated as non-unique."""
        assert ends_in_unique_column((Lower("name"),), Category) is False

    def test_ends_in_unique_column_nullable_unique_is_not_total_order(self) -> None:
        """A NULLABLE unique terminal is NOT a total order.

        SQL ``UNIQUE`` permits multiple NULLs, so terminal ties among NULL rows
        are nondeterministic - the pk must still be appended. ``NullableScalarSpecimen.label``
        is ``unique=True, null=True``: unique but not a total order.
        """
        assert ends_in_unique_column(("label",), NullableScalarSpecimen) is False
        # So the pk is appended as the terminal tiebreaker.
        assert deterministic_order(("label",), NullableScalarSpecimen) == ("label", "id")
        # Contrast: a NON-nullable unique terminal remains a total order.
        assert ends_in_unique_column(("name",), Category) is True
        assert deterministic_order(("name",), Category) == ("name",)

    def test_deterministic_order_appends_pk_when_not_unique(self) -> None:
        """A non-unique terminal gets the pk appended; a unique one is returned unchanged."""
        assert deterministic_order(("name",), Item) == ("name", "id")
        # Already ends in a unique column -> unchanged.
        assert deterministic_order(("name",), Category) == ("name",)
        assert deterministic_order(("id",), Item) == ("id",)


class TestEffectiveConnectionOrder:
    """The shared default-order precedence for BOTH connection order sites.

    ``effective_connection_order`` is the one spelling of "which ORDER BY does a
    connection paginate under by default" consumed by the plan-time window
    (``nested_planner.py::plan_connection_relation``) and the resolve-time
    pipeline (``connection.py::_finalize_queryset``) - the cursor-parity
    invariant's order leg (spec-033 Decision 4).
    """

    def test_keyset_cursor_field_is_the_default_order_when_no_explicit_won(self) -> None:
        """Use the declared keyset order when the queryset has no explicit ordering."""
        query = Item.objects.all().query
        assert effective_connection_order(("-number", "id"), query, Item) == ("-number", "id")

    def test_explicit_orderby_beats_the_declared_cursor_field(self) -> None:
        """Explicit queryset ordering takes precedence over the declared keyset order."""
        query = Item.objects.order_by("name").query
        assert effective_connection_order(("-number", "id"), query, Item) == ("name", "id")

    def test_falls_back_to_meta_ordering_through_deterministic_order(self) -> None:
        """No explicit order: model ``Meta.ordering`` is honored, made total if needed.

        ``Status`` orders by the non-unique ``order`` column implicitly, so the pk
        is appended; ``Card.number`` is unique-terminal, so it is returned
        unchanged.
        """
        assert effective_connection_order(None, Status.objects.all().query, Status) == (
            "order",
            "id",
        )
        assert effective_connection_order(None, Card.objects.all().query, Card) == ("number",)

    def test_no_order_source_anywhere_appends_the_pk(self) -> None:
        """An unordered model with no explicit order paginates by the pk alone."""
        assert effective_connection_order(None, Item.objects.all().query, Item) == ("id",)

    def test_ordering_none_is_no_default_order(self) -> None:
        """``Meta.ordering = None`` clears an abstract parent's order; the pk alone totals it.

        Django accepts ``None`` and reads the option by truthiness, so it is no
        default order rather than an iterable to unpack.
        """
        assert ReadingListEntry._meta.ordering is None
        query = ReadingListEntry.objects.all().query
        assert effective_connection_order(None, query, ReadingListEntry) == ("id",)
        assert effective_connection_order(None, ReadingList.objects.all().query, ReadingList) == (
            "title",
            "id",
        )

    def test_cleared_default_ordering_is_not_reapplied(self) -> None:
        """A bare ``.order_by()`` turns ``Meta.ordering`` off, so the pk alone totals the page.

        Django compiles no ``Meta.ordering`` once ``query.default_ordering`` is
        cleared, so a connection over that source pages under the pk tiebreaker,
        not the model order the consumer removed.
        """
        query = Status.objects.order_by().query
        assert query.default_ordering is False
        assert effective_connection_order(None, query, Status) == ("id",)


class TestNormalizeOrderDirection:
    """A reversed queryset becomes the reverse of its forward total order, flag reset.

    The connection order ladder's two entry points run it first; the live
    reversed-hook rows in ``examples/fakeshop/test_query/test_keyset_api.py``
    page through it. These rows pin each source of the forward order and that
    the materialized order compiles the SQL Django compiles for the reversed
    queryset once the connection's tiebreaker joins it.
    """

    def test_forward_queryset_is_returned_as_is(self) -> None:
        """A queryset under the forward flag is the same object back."""
        queryset = Item.objects.order_by("name")
        assert normalize_order_direction(queryset, None, Item) is queryset

    def test_explicit_order_is_reversed_whole_with_the_flag_reset(self) -> None:
        """``order_by("name").reverse()`` materializes ``-name, -id`` under the forward flag."""
        reversed_queryset = Item.objects.order_by("name").reverse()
        normalized = normalize_order_direction(reversed_queryset, None, Item)
        assert reversed_queryset.query.standard_ordering is False
        assert (normalized.query.standard_ordering, normalized.query.order_by) == (
            True,
            ("-name", "-id"),
        )
        compiled = Item.objects.order_by("name", "id").reverse()
        assert str(normalized.query) == str(compiled.query)
        assert effective_connection_order(None, normalized.query, Item) == ("-name", "-id")

    def test_meta_ordering_is_materialized_then_reversed(self) -> None:
        """A bare ``.reverse()`` reverses the model's ``Meta.ordering`` made total."""
        assert normalize_order_direction(
            Status.objects.reverse(),
            None,
            Status,
        ).query.order_by == ("-order", "-id")
        normalized = normalize_order_direction(ReadingList.objects.reverse(), None, ReadingList)
        assert normalized.query.order_by == ("-title", "-id")
        assert str(normalized.query) == str(
            ReadingList.objects.order_by("title", "id").reverse().query,
        )

    def test_orderby_expression_swaps_its_nulls_placement(self) -> None:
        """An ``OrderBy`` reverses through Django's own ``reverse_ordering``, NULLS included."""
        reversed_queryset = Item.objects.order_by(F("name").asc(nulls_first=True)).reverse()
        normalized = normalize_order_direction(reversed_queryset, None, Item)
        entry, tiebreaker = normalized.query.order_by
        assert isinstance(entry, OrderBy)
        assert (entry.descending, *_nulls_slots(entry), tiebreaker) == (
            True,
            None,
            True,
            "-id",
        )
        compiled = Item.objects.order_by(F("name").asc(nulls_first=True), "id").reverse()
        assert str(normalized.query) == str(compiled.query)

    def test_extra_ordering_expression_moves_into_order_by_as_is(self) -> None:
        """An expression in ``extra(order_by=...)`` becomes the explicit order unchanged.

        The compiler runs it through the same per-term loop from either
        collection, so the moved order compiles the SQL the ``extra`` ordering
        compiled. Only a queryset no visibility seal ran on carries one: the seal
        admits ``extra`` order terms that are strings.
        """
        term = Lower("name").desc()
        queryset = Item.objects.all().extra(order_by=[term])
        normalized = normalize_order_direction(queryset, None, Item)
        assert (normalized.query.extra_order_by, normalized.query.order_by) == ((), (term,))
        assert str(normalized.query) == str(queryset.query)

    def test_raw_extra_term_moves_as_the_sql_the_compiler_emits(self) -> None:
        """A dotted term naming no own column moves as the ``RawSQL`` Django compiles for it."""
        queryset = Item.objects.all().extra(order_by=['-"products_item".name'])
        normalized = normalize_order_direction(queryset, None, Item)
        (moved,) = normalized.query.order_by
        assert isinstance(moved, OrderBy)
        assert moved.descending is True
        assert normalized.query.extra_order_by == ()
        assert str(normalized.query) == str(queryset.query)

    def test_no_order_anywhere_reverses_the_cursor_field_else_the_pk(self) -> None:
        """With no order on the queryset or model, the declared cursor order (or pk) flips."""
        assert normalize_order_direction(
            Item.objects.reverse(),
            ("-name", "id"),
            Item,
        ).query.order_by == ("name", "-id")
        normalized = normalize_order_direction(Item.objects.reverse(), None, Item)
        assert (normalized.query.standard_ordering, normalized.query.order_by) == (True, ("-id",))


def _issue_cursor_state() -> CursorState:
    """The declared ``("-number", "id")`` vocabulary over the library ``Issue`` model."""
    state = declared_cursor_state_for_definition(
        make_definition(Issue, cursor_field=("-number", "id")),
    )
    assert state is not None
    return state


class TestEffectiveCursorState:
    """The one derivation of a keyset page's cursor vocabulary from its effective order."""

    @pytest.mark.parametrize("effective", [(), ("-number", "id")], ids=["unordered", "declared"])
    def test_the_declared_order_is_the_declared_state_itself(
        self,
        effective: tuple[str, ...],
    ) -> None:
        """The planner reads ``is`` as "decode under the declared vocabulary already done"."""
        state = _issue_cursor_state()
        assert effective_cursor_state(state, effective) == (state, {})
        assert effective_cursor_state(state, effective)[0] is state

    def test_another_order_derives_its_own_columns_fingerprint_and_annotations(self) -> None:
        state = _issue_cursor_state()
        derived, annotations = effective_cursor_state(state, ("periodical__name", "-id"))
        assert derived.definition is state.definition
        assert derived.cursor_field == ("periodical__name", "-id")
        assert derived.fingerprint == "periodical__name,-id"
        assert [(c.name, c.descending, c.value_source) for c in derived.columns] == [
            ("periodical__name", False, "_dst_cursor_value_0"),
            ("id", True, "id"),
        ]
        assert annotations == {"_dst_cursor_value_0": F("periodical__name")}
        # Only the local column is read off the row; the related one rides its annotation.
        assert local_cursor_attnames(derived) == ("id",)
        assert local_cursor_attnames(state) == ("number", "id")


def test_metadata_merge_merges_the_window_vocabularies_by_resolver_key() -> None:
    """Each window keeps its own bounds and vocabulary under its own resolver key."""
    state = _issue_cursor_state()
    derived, _annotations = effective_cursor_state(state, ("-id",))
    root = make_window(limit=2, cursor_state=state)
    nested = make_window(limit=2, cursor_state=derived)
    target = OptimizationPlan(planned_windows={"Root.kids@roots.kids": root})
    target.merge_metadata_from(
        OptimizationPlan(planned_windows={"Kid.kids@roots.kids.edges.node.kids": nested}),
    )
    assert target.planned_windows == {
        "Root.kids@roots.kids": root,
        "Kid.kids@roots.kids.edges.node.kids": nested,
    }


def _nulls_slots(entry: OrderBy) -> tuple[bool | None, bool | None]:
    """``(nulls_first, nulls_last)`` as ``OrderBy`` stores them: ``None`` is the backend default."""
    return entry.nulls_first, entry.nulls_last


class TestReverseOrderBy:
    """``_reverse_order_by`` mirrors Django's ``queryset.reverse()`` (spec-033 Decision 4)."""

    def test_flips_string_direction(self) -> None:
        """String refs toggle the leading ``-``; the pk terminal stays total."""
        assert _reverse_order_by(["name", "id"]) == ["-name", "-id"]
        assert _reverse_order_by(["-name", "id"]) == ["name", "-id"]

    def test_flips_orderby_descending(self) -> None:
        """``OrderBy`` expressions flip ``.descending`` without re-running the compiler."""
        reversed_order = _reverse_order_by([F("name").asc()])
        assert isinstance(reversed_order[0], OrderBy)
        assert reversed_order[0].descending is True

    def test_swaps_explicit_nulls_positioning(self) -> None:
        """Explicit ``nulls_first`` / ``nulls_last`` swap on reversal, like ``.reverse()``.

        Django inverts NULLS placement when reversing an ordering; mirror that so
        a hook's ``.reverse()`` over explicit NULLS positioning keeps Django's order.
        """
        nulls_first = _reverse_order_by([F("name").asc(nulls_first=True)])[0]
        assert isinstance(nulls_first, OrderBy)
        assert nulls_first.descending is True
        first_slot, last_slot = _nulls_slots(nulls_first)
        assert first_slot is None
        assert last_slot is True

        nulls_last = _reverse_order_by([F("name").desc(nulls_last=True)])[0]
        assert isinstance(nulls_last, OrderBy)
        assert nulls_last.descending is False
        first_slot, last_slot = _nulls_slots(nulls_last)
        assert first_slot is True
        assert last_slot is None

    def test_random_order_passes_through(self) -> None:
        """``"?"`` carries no direction: it stays ``"?"`` (``order_by("-?")`` is a FieldError)."""
        assert _reverse_order_by(["?", "id"]) == ["?", "-id"]

    def test_bare_expression_reverses_through_desc(self) -> None:
        """A term with no ``.descending`` is IMPLICITLY ascending; its reverse is ``desc()``.

        ``deterministic_order`` carries whatever the child queryset or
        ``Meta.ordering`` ordered by, and Django's ``order_by`` accepts bare
        expressions (``Lower("title")``, ``Coalesce(...)``, a plain ``F``) with no
        direction of their own. SQL reads those as ascending, and
        ``queryset.reverse()`` inverts them, so a hook's ``.reverse()`` materialized
        with the term UNCHANGED would run forward on that column.
        """
        reversed_f = _reverse_order_by([F("name")])[0]
        assert isinstance(reversed_f, OrderBy)
        assert reversed_f.descending is True
        assert reversed_f.expression == F("name")

        reversed_expression = _reverse_order_by([Lower("title")])[0]
        assert isinstance(reversed_expression, OrderBy)
        assert reversed_expression.descending is True
        assert reversed_expression.expression == Lower("title")


class TestApplyOverAConsumerProjection:
    """``OptimizationPlan.apply`` over a queryset that already carries ``.only()`` / ``.defer()``.

    Django refuses ``select_related`` through a deferred relation field
    ("cannot be both deferred and traversed"); the plan's projection is written as
    the union with the consumer's, every join connector loaded, so the JOIN
    compiles. Each case compiles the applied queryset (``str(qs.query)``): the
    runtime behavior Django enforces, not just the plan shape.
    """

    @staticmethod
    def _apply(plan: OptimizationPlan, queryset: QuerySet[Model]) -> QuerySet[Model]:
        """The extension's reconcile-then-apply pipeline."""
        delta, queryset = diff_plan_for_queryset(plan, queryset)
        return delta.apply(queryset)

    @pytest.mark.parametrize("introduce", [True, False], ids=["introduces", "widens-only"])
    def test_projected_plan_keeps_the_path_and_loads_its_connector(
        self,
        *,
        introduce: bool,
    ) -> None:
        plan = OptimizationPlan(
            select_related=["category"],
            only_fields=["name", "category_id", "category__name"],
            introduce_projection=introduce,
        ).finalize()
        applied = self._apply(plan, Item.objects.only("description"))
        assert applied.query.deferred_loading == (
            frozenset(
                {
                    "name",
                    "category_id",
                    "category__name",
                    "description",
                },
            ),
            False,
        )
        assert 'JOIN "products_category"' in str(applied.query)

    @pytest.mark.parametrize("introduce", [True, False], ids=["introduces", "widens-only"])
    def test_projected_plan_undefers_the_connector_the_consumer_deferred(
        self,
        *,
        introduce: bool,
    ) -> None:
        plan = OptimizationPlan(
            select_related=["shelf", "shelf__branch"],
            only_fields=["title", "shelf_id", "shelf__code"],
            introduce_projection=introduce,
        ).finalize()
        applied = self._apply(plan, Book.objects.defer("shelf"))
        assert applied.query.deferred_loading == (frozenset(), True)
        compiled = str(applied.query)
        assert 'JOIN "library_shelf"' in compiled
        assert 'JOIN "library_branch"' in compiled


@pytest.mark.parametrize(
    ("queryset_factory", "introduce", "expected"),
    [
        pytest.param(
            Item.objects.all,
            True,
            (frozenset({"name", "category_id"}), False),
            id="unprojected-introduces",
        ),
        pytest.param(
            Item.objects.all,
            False,
            (frozenset[str](), True),
            id="unprojected-left-whole",
        ),
        pytest.param(
            lambda: Item.objects.only("description"),
            False,
            (frozenset({"name", "category_id", "description"}), False),
            id="only-widened",
        ),
        pytest.param(
            lambda: Item.objects.defer("name", "description"),
            False,
            (frozenset({"description"}), True),
            id="defer-narrowed",
        ),
    ],
)
def test_apply_projection_introduces_only_when_asked(
    queryset_factory: Callable[[], QuerySet[Item]],
    *,
    introduce: bool,
    expected: tuple[frozenset[str], bool],
) -> None:
    """``introduce=False`` leaves an unprojected queryset whole and widens a projected one.

    A consumer ``.only()`` gains every name read; a consumer ``.defer()`` stops
    deferring them. With nothing to widen and ``introduce=False`` the queryset
    loads every column, Django's default ``(frozenset(), True)``.
    """
    applied = apply_projection(queryset_factory(), ["name", "category_id"], introduce=introduce)

    assert applied.query.deferred_loading == expected


@pytest.mark.parametrize(
    ("path", "names", "expected"),
    [
        pytest.param("item", {"value", "item_id"}, (), id="connector-loaded"),
        pytest.param("item", {"value"}, ("item_id",), id="connector-missing"),
        pytest.param("bogus", {"value"}, None, id="unknown-segment"),
        pytest.param("item__name__upper", {"value"}, None, id="through-a-column"),
    ],
)
def test_select_path_missing_connectors(
    path: str,
    names: set[str],
    expected: tuple[str, ...] | None,
) -> None:
    """The ``.only()`` entries a joined path still needs, or ``None`` when it does not resolve."""
    select_mask = _select_mask(Entry, names)
    assert _select_path_missing_connectors(path, select_mask, model=Entry) == expected


def test_apply_projection_leaves_a_filtered_relation_join_alone() -> None:
    """A ``FilteredRelation`` alias is no deferred field: the ``.only()`` applies as given."""
    queryset = Entry.objects.annotate(
        public_item=FilteredRelation("item", condition=Q(item__is_private=False)),
    ).select_related("public_item")

    applied = apply_projection(queryset, ["value"])

    assert applied.query.deferred_loading == (frozenset({"value"}), False)
    assert "public_item" in str(applied.query)


class _RenamedKeyFK(models.ForeignKey[ContentType, ContentType]):
    """A content-type key whose column attribute is ``<name>_ref``, not ``<name>_id``."""

    @override
    def get_attname(self) -> str:
        return f"{self.name}_ref"


@isolate_apps("apps.library")
def test_apply_projection_keeps_a_generic_foreign_key_carrier_by_its_key_attname() -> None:
    """A consumer prefetch of a ``GenericForeignKey`` keeps its key field's own attname.

    Django's generic prefetch reads the content type off each row by the key
    field's ``attname``; a ``ForeignKey`` subclass may spell that attribute
    other than ``<name>_id``, so the projection names the attname the field
    reports, beside the object-id column ``fk_field`` names.
    """

    class _RenamedTag(models.Model):
        ct: _RenamedKeyFK = _RenamedKeyFK(ContentType, on_delete=models.CASCADE, related_name="+")
        obj_id: models.IntegerField[float | int | str, int] = models.IntegerField()
        target: GenericForeignKey = GenericForeignKey("ct", "obj_id")

        class Meta:
            app_label = "library"

    applied = apply_projection(_RenamedTag.objects.prefetch_related("target"), ["id"])

    assert applied.query.deferred_loading == (frozenset({"id", "ct_ref", "obj_id"}), False)


@pytest.mark.parametrize(
    ("entry", "loaded"),
    [
        pytest.param("category", True, id="name"),
        pytest.param("category_id", True, id="attname"),
        pytest.param("category__description", False, id="dotted-unread"),
        pytest.param("missing", False, id="unknown-field"),
        pytest.param("name__a", False, id="through-a-column"),
    ],
)
def test_loads_reads_an_entry_through_djangos_select_mask(entry: str, *, loaded: bool) -> None:
    """An entry is loaded under any spelling Django resolves; one it cannot resolve loads nothing.

    The read mask is ``.only("name", "category__name")``: the dotted read loads the
    ``category`` key column, not the related ``description``.
    """
    assert _loads(_select_mask(Item, ["name", "category__name"]), entry, Item) is loaded


_TITLES = Book.objects.only("id", "title")
_SHELVED_TITLES = Book.objects.only("title", "shelf__code").select_related("shelf")


def test_row_loads_of_the_primary_key_alone_are_empty() -> None:
    """Every row carries its key, so reading nothing else loads nothing to compare."""
    assert row_loads(Book.objects.only("id")) == frozenset()


@pytest.mark.parametrize(
    ("fewer", "more"),
    [
        pytest.param(_TITLES, _SHELVED_TITLES, id="joined-column"),
        pytest.param(_TITLES, _TITLES.prefetch_related("genres"), id="prefetch"),
        pytest.param(
            _TITLES.prefetch_related("genres"),
            _TITLES.prefetch_related(Prefetch("genres", queryset=Genre.objects.only("name"))),
            id="prefetch-of-its-own-queryset",
        ),
    ],
)
def test_row_loads_hold_those_of_a_queryset_that_loads_less(
    fewer: QuerySet[Book],
    more: QuerySet[Book],
) -> None:
    """A queryset's loads strictly contain another's when its rows leave nothing more to load."""
    assert row_loads(fewer) < row_loads(more)


@pytest.mark.parametrize(
    "deferring",
    [
        pytest.param(_SHELVED_TITLES, id="only"),
        pytest.param(Book.objects.defer("title"), id="defer"),
    ],
)
def test_row_loads_of_a_deferring_queryset_never_hold_those_of_whole_rows(
    deferring: QuerySet[Book],
) -> None:
    """A deferred column is one the whole row carries and the deferring row does not."""
    assert not row_loads(Book.objects.all()) <= row_loads(deferring)


def _uncounted(queryset: QuerySet[Book]) -> WindowFetch:
    return WindowFetch("_dst_books_connection", FetchMode.NONE, row_loads(queryset), queryset)


@pytest.mark.parametrize(
    ("whole", "other", "expected"),
    [
        pytest.param(
            Book.objects.prefetch_related("genres"),
            Book.objects.only("title"),
            True,
            id="column",
        ),
        pytest.param(
            Book.objects.prefetch_related("genres"),
            Book.objects.only("title").select_related("shelf"),
            False,
            id="join-it-lacks",
        ),
        pytest.param(
            Book.objects.only("title").prefetch_related(Prefetch("genres", Genre.objects.all())),
            Book.objects.only("title").prefetch_related(
                Prefetch("genres", Genre.objects.only("name")),
            ),
            True,
            id="column-of-the-prefetched-level",
        ),
        pytest.param(
            Book.objects.only("title").prefetch_related(Prefetch("genres", Genre.objects.all())),
            Book.objects.only("subtitle"),
            False,
            id="column-of-the-deferring-level",
        ),
    ],
)
def test_whole_rows_cover_every_column_of_their_level(
    whole: QuerySet[Book],
    other: QuerySet[Book],
    *,
    expected: bool,
) -> None:
    """A level that defers nothing serves any column of its rows, and no JOIN it lacks."""
    assert _uncounted(whole).covers(_uncounted(other)) is expected


def test_a_planned_window_never_runs_the_queryset_its_fetch_holds() -> None:
    """Printing, comparing, hashing, copying and pickling a planned window read no row."""
    page = _uncounted(Book.objects.all())
    bounds = ConnectionWindowBounds(offset=0, limit=1, reverse=False)
    window = PlannedWindow(bounds, None, page, [page])

    assert "child_queryset" not in repr(window)
    assert copy.deepcopy(window) == window
    assert hash(copy.copy(window)) == hash(window)
    assert pickle.dumps(window)


@pytest.mark.parametrize(
    ("queryset", "compiles", "random"),
    [
        pytest.param(Genre.objects.order_by("-name", "pk"), 0, False, id="names"),
        pytest.param(
            Genre.objects.order_by(F("name").desc(nulls_last=True), F("id")),
            0,
            False,
            id="references",
        ),
        pytest.param(Book.objects.order_by("shelf_id"), 0, False, id="foreign-key-column"),
        pytest.param(Book.objects.order_by("shelf"), 1, True, id="relation-ordered-at-random"),
        pytest.param(
            Genre.objects.annotate(pk=Random()).order_by("pk"),
            1,
            True,
            id="annotation-called-pk",
        ),
        pytest.param(Genre.objects.order_by(Lower("name")), 1, False, id="function"),
        pytest.param(Genre.objects.order_by("name", "?"), 1, True, id="column-then-random"),
    ],
)
def test_an_order_of_the_models_own_columns_is_not_compiled(
    monkeypatch: pytest.MonkeyPatch,
    queryset: QuerySet[Genre] | QuerySet[Book],
    *,
    compiles: int,
    random: bool,
) -> None:
    """The random check compiles an order only when a term is not the model's own column."""
    monkeypatch.setattr(Shelf._meta, "ordering", (Random(),))
    compiled: list[Query] = []

    def counted(query: Query, using: str) -> SQLCompiler:
        compiled.append(query)
        return _query_compiler(query, using)

    monkeypatch.setattr("django_strawberry_framework.optimizer.plans._query_compiler", counted)

    assert has_random_term(None, queryset) is random
    assert len(compiled) == compiles


class _RandomReference(F):
    """A reference that holds a column's name and resolves into a random value."""

    @override
    def resolve_expression(self, *args: object, **kwargs: object) -> Random:
        return Random()


class _RandomOrder(OrderBy):
    """An order over a column reference that resolves into a random order."""

    @override
    def resolve_expression(self, *args: object, **kwargs: object) -> OrderBy:
        return OrderBy(Random())


@pytest.mark.parametrize(
    "term",
    [
        pytest.param(OrderBy(_RandomReference("name")), id="order-over-a-reference-subclass"),
        pytest.param(_RandomOrder(F("name")), id="order-subclass"),
    ],
)
def test_a_subclass_of_a_column_order_is_read_by_what_it_resolves_into(term: OrderBy) -> None:
    """A subclass resolves by its own method, so the column name it holds proves nothing."""
    assert has_random_term([term], Genre.objects.all()) is True

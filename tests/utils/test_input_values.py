"""Tests for the neutral set-input traversal substrate (``utils/input_values.py``).

Dict-vs-dataclass walks, UNSET identity, and base-slot container reads are not
a document. Filter and order input on the wire live in
``examples/fakeshop/test_query/test_library_api.py``.
"""

from collections.abc import Iterator
from typing import NoReturn

import pytest
import strawberry
from django.utils.functional import SimpleLazyObject
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters.base import RelatedFilter
from django_strawberry_framework.filters.sets import FilterSet
from django_strawberry_framework.utils.input_values import (
    DEFAULT_SET_INPUT_TRAVERSAL_DEPTH,
    LEAF,
    LOGIC,
    RELATED,
    UNSET,
    SetInputTraversal,
    assert_set_traversal_depth,
    is_inactive_value,
    iter_active_fields,
    iter_input_items,
)
from django_strawberry_framework.utils.inputs import GeneratedInputFieldSpec
from django_strawberry_framework.utils.permissions import extract_branch_value
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import ClaimsClass, ClassReadRaises

# ---------------------------------------------------------------------------
# iter_input_items -- dict / dataclass / non-walkable
# ---------------------------------------------------------------------------


@strawberry.input
class _OneFieldIn:
    a: int | None = None


@strawberry.input
class _TwoFieldIn:
    name: str = "x"
    count: int = 3


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param({"a": 1}, [("a", 1)], id="dict"),
        pytest.param({"name": "x", "id": 1}, [("name", "x"), ("id", 1)], id="dict-order"),
        pytest.param({}, [], id="empty-dict"),
        pytest.param(_OneFieldIn(a=3), [("a", 3)], id="dataclass"),
        pytest.param(
            _TwoFieldIn(name="y", count=7),
            [("name", "y"), ("count", 7)],
            id="dataclass-order",
        ),
        pytest.param(42, None, id="int"),
        pytest.param(object(), None, id="object"),
        pytest.param("scalar", None, id="str"),
        pytest.param([1, 2, 3], None, id="list"),
        pytest.param(None, None, id="none"),
    ],
)
def test_iter_input_items_handles_dict_dataclass_and_non_walkable(
    value: object,
    expected: list[tuple[str, object]] | None,
) -> None:
    """A dict or Strawberry-input dataclass walks to its pairs in order; any other shape is ``None``."""
    assert iter_input_items(value) == expected


# ---------------------------------------------------------------------------
# is_inactive_value -- the single active-input rule
# ---------------------------------------------------------------------------


def test_is_inactive_value_is_identity_based_not_truthiness() -> None:
    # ``None`` and ``UNSET`` are inactive.
    assert is_inactive_value(None) is True
    assert is_inactive_value(UNSET) is True
    # Falsy-but-supplied values stay ACTIVE (identity, not truthiness).
    assert is_inactive_value(0) is False
    assert is_inactive_value("") is False
    assert is_inactive_value(False) is False  # noqa: FBT003 - the bool is the value under test


# ---------------------------------------------------------------------------
# iter_active_fields -- classification + spec resolution + inactive skip
# ---------------------------------------------------------------------------


def test_iter_active_fields_classifies_and_skips_inactive() -> None:
    related_obj = RelatedFilter("ShelfFilter", field_name="shelf")

    class _Set(FilterSet):
        shelf = related_obj

    specs: dict[tuple[type[object], str], GeneratedInputFieldSpec] = {
        (_Set, "title"): GeneratedInputFieldSpec("title", "title", "title"),
        (_Set, "shelf"): GeneratedInputFieldSpec("shelf", "shelf", "shelf"),
    }
    config = SetInputTraversal(
        field_specs=specs,
        related_attr="related_filters",
        logic_keys=frozenset({"and_"}),
    )
    fields = (
        iter_active_fields(
            _Set,
            {
                "title": "x",
                "shelf": {"code": "y"},
                "and_": [{"title": "z"}],
                "skip_none": None,
                "skip_unset": UNSET,
            },
            config,
        )
        or []
    )
    by_attr = {f.python_attr: f for f in fields}
    # ``None`` / ``UNSET`` fields are dropped entirely.
    assert set(by_attr) == {"title", "shelf", "and_"}
    # Leaf: spec resolved, no related_obj.
    assert by_attr["title"].kind == LEAF
    assert by_attr["title"].spec is not None
    assert by_attr["title"].spec.django_source_path == "title"
    assert by_attr["title"].related_obj is None
    # Related: spec resolved AND the declared related object carried through.
    assert by_attr["shelf"].kind == RELATED
    assert by_attr["shelf"].spec is not None
    assert by_attr["shelf"].spec.django_source_path == "shelf"
    assert by_attr["shelf"].related_obj is related_obj
    assert by_attr["shelf"].raw_value == {"code": "y"}
    # Logic: marked LOGIC; spec is None (no field-spec entry for an operator key).
    assert by_attr["and_"].kind == LOGIC
    assert by_attr["and_"].spec is None


def test_iter_active_fields_dict_and_dataclass_classify_identically() -> None:
    """The dataclass and raw-dict shapes yield the same records."""

    class _Set:
        related_filters = {"shelf": object()}

    @strawberry.input
    class _In:
        title: str | None = None
        shelf: strawberry.scalars.JSON | None = None

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_filters",
    )
    dataclass_view = [
        (f.python_attr, f.kind)
        for f in iter_active_fields(
            _Set,
            _In(title="x", shelf=strawberry.scalars.JSON({"code": 1})),
            config,
        )
        or ()
    ]
    dict_view = [
        (f.python_attr, f.kind)
        for f in iter_active_fields(_Set, {"title": "x", "shelf": {"code": 1}}, config) or ()
    ]
    assert dataclass_view == dict_view == [("title", LEAF), ("shelf", RELATED)]


def test_iter_active_fields_flattens_top_level_list_only_when_configured() -> None:
    class _Set:
        related_orders = {}

    with_list = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )
    fields = iter_active_fields(_Set, [{"title": "a"}, {"subtitle": "b"}], with_list) or []
    assert [(f.python_attr, f.kind) for f in fields] == [("title", LEAF), ("subtitle", LEAF)]

    # Without the flag a bare list is non-walkable (no dict / dataclass shape)
    # so the answer is ``None`` -- the filter normalizer, whose input is never a
    # top-level list, refuses it.
    no_list = SetInputTraversal(field_specs={}, related_attr="related_orders")
    assert iter_active_fields(_Set, [{"title": "a"}], no_list) is None


def test_iter_active_fields_inactive_is_empty_and_non_walkable_top_level_is_none() -> None:
    class _Set:
        related_orders = {}

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
    )
    assert iter_active_fields(_Set, None, config) == []
    assert iter_active_fields(_Set, UNSET, config) == []
    assert iter_active_fields(_Set, 42, config) is None


def test_dict_subclass_overrides_cannot_replace_the_shared_walk() -> None:
    """The traversal uses the real dict operations, not consumer overrides."""

    class _HostileDict(dict[str, object]):
        @override
        def items(self) -> NoReturn:
            raise RuntimeError("hostile items")

        @override
        def get(self, key: str, default: object = None) -> NoReturn:
            raise RuntimeError("hostile get")

    value = _HostileDict(name="x")
    assert iter_input_items(value) == [("name", "x")]
    assert extract_branch_value(value, "name") == "x"


def test_non_string_input_keys_fail_closed_before_permission_dispatch() -> None:
    """Input field names must be strings; a non-string key is refused at the walk."""
    with pytest.raises(ConfigurationError, match="field names must be strings"):
        iter_input_items({1: "unexpected"})


def test_hostile_list_iteration_cannot_escape_the_order_walk() -> None:
    """The top-level-list walk reads real list elements, not a subclass iterator."""

    class _HostileList(list[object]):
        @override
        def __iter__(self) -> Iterator[object]:
            raise RuntimeError("hostile list iterator")

    class _Set:
        related_orders = {}

    value = _HostileList([{"title": "x"}])
    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )
    fields = iter_active_fields(_Set, value, config) or []
    assert [(field.python_attr, field.raw_value) for field in fields] == [("title", "x")]


def test_nested_order_lists_fail_closed_instead_of_recursing_or_no_oping() -> None:
    """A list element must be a dict or dataclass; a nested list is rejected."""

    class _Set:
        related_orders = {}

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )
    with pytest.raises(ConfigurationError, match="list elements must be dict or dataclass"):
        _ = iter_active_fields(_Set, [[{"title": "x"}]], config)


def test_dataclass_and_object_field_read_failures_propagate() -> None:
    """A field value read is consumer code; what it raises reaches the caller unchanged."""

    class _UnreadableDataclass:
        __dataclass_fields__ = {"name": object()}

        @property
        def name(self) -> NoReturn:
            raise RuntimeError("hostile dataclass field")

    class _UnreadableObject:
        @override
        def __getattribute__(self, name: str) -> object:
            if name == "name":
                raise RuntimeError("hostile object field")
            return object_result(super().__getattribute__, name)

    with pytest.raises(RuntimeError, match="hostile dataclass field"):
        iter_input_items(_UnreadableDataclass())
    with pytest.raises(RuntimeError, match="hostile object field"):
        extract_branch_value(_UnreadableObject(), "name")


def test_active_field_configuration_reads_propagate_and_related_reads_are_truthful() -> None:
    """A raising traversal config propagates; a metaclass hook never runs on the related read."""

    class _UnreadableConfig:
        @property
        def handle_top_level_list(self) -> NoReturn:
            raise RuntimeError("hostile traversal config")

    class _HostileSetMeta(type):
        @override
        def __getattribute__(cls, name: str) -> object:
            if name == "related_orders":
                raise RuntimeError("hostile related declarations")
            return object_result(super().__getattribute__, name)

    class _UnreadableSet(metaclass=_HostileSetMeta):
        pass

    with pytest.raises(RuntimeError, match="hostile traversal config"):
        # basedpyright: each unreadable traversal config is the hostile input under test;
        # iter_active_fields types the parameter as SetInputTraversal
        _ = iter_active_fields(object, {"name": "x"}, _UnreadableConfig())  # pyright: ignore[reportArgumentType]

    config = SetInputTraversal(field_specs={}, related_attr="related_orders")
    fields = iter_active_fields(_UnreadableSet, {"name": "x"}, config) or []
    assert [(field.python_attr, field.kind) for field in fields] == [("name", LEAF)]


@pytest.mark.parametrize("declared", [[], None], ids=["list", "none"])
def test_active_field_related_declarations_must_be_a_mapping(declared: object) -> None:
    """A related collection that is not a mapping aborts the walk."""

    class _InvalidSet:
        related_orders = declared

    config = SetInputTraversal(field_specs={}, related_attr="related_orders")
    with pytest.raises(TypeError):
        _ = iter_active_fields(_InvalidSet, {"name": "x"}, config) or []


def test_active_field_list_skips_inactive_elements_and_accepts_an_absent_related_mapping() -> None:
    """Inactive list elements are dropped; an absent related mapping leaves every field a leaf."""

    class _Set:
        pass

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )

    fields = iter_active_fields(_Set, [None, {"name": "x"}], config) or []

    assert [(field.python_attr, field.kind) for field in fields] == [("name", LEAF)]


def test_field_name_bypasses_hostile_str_subclass_str_override() -> None:
    """``_field_name`` safely normalizes string subclass keys without calling overridden __str__."""

    class _HostileStr(str):
        @override
        def __str__(self) -> str:
            raise RuntimeError("hostile __str__ override")

    key = _HostileStr("field_name")
    assert iter_input_items({key: "value"}) == [("field_name", "value")]


_FIELD_NAME_REFUSAL = (
    "Set input field names must be strings; received an invalid field name in an input of "
    "type dict."
)


@pytest.mark.parametrize(
    "key",
    [
        pytest.param(ClassReadRaises(RuntimeError), id="raising-class"),
        pytest.param(ClassReadRaises(KeyboardInterrupt), id="raising-class-interrupt"),
        pytest.param(ClaimsClass(str), id="claims-str"),
        pytest.param(SimpleLazyObject(lambda: "field_name"), id="lazy-proxy-of-str"),
    ],
)
def test_field_name_asks_the_real_type_and_refuses_a_key_that_is_not_one(key: object) -> None:
    """A key that only claims ``str`` (or whose class read raises) is the typed refusal.

    ``introspection.text`` copies only a real ``str`` through the base slot, so a
    ``__class__``-based answer would let the key through the check and render it through
    its own ``__str__`` / raise the key's own exception.
    """
    with pytest.raises(ConfigurationError) as walk:
        iter_input_items({key: "value"})
    assert str(walk.value) == _FIELD_NAME_REFUSAL


def test_order_list_elements_reject_primitive_values() -> None:
    """When handle_top_level_list is True, non-mapping list elements raise ConfigurationError."""

    class _Set:
        related_orders = {}

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )
    with pytest.raises(
        ConfigurationError,
        match="Order input list elements must be dict or dataclass values",
    ):
        _ = iter_active_fields(_Set, ["string_element"], config)

    with pytest.raises(
        ConfigurationError,
        match="Order input list elements must be dict or dataclass values",
    ):
        _ = iter_active_fields(_Set, [123], config)


@pytest.mark.parametrize(
    ("value", "kind"),
    [("title", "str"), (({"title": "x"},), "tuple"), (object(), "object")],
    ids=["str", "tuple", "object"],
)
def test_order_traversal_refuses_a_non_walkable_input(value: object, kind: str) -> None:
    """With handle_top_level_list set, a non-walkable input raises instead of yielding nothing."""

    class _Set:
        related_orders = {}

    config = SetInputTraversal(
        field_specs={},
        related_attr="related_orders",
        handle_top_level_list=True,
    )
    with pytest.raises(ConfigurationError) as refused:
        _ = iter_active_fields(_Set, value, config)
    assert str(refused.value) == (
        f"Order input must be a dict or dataclass value, or a list of them; received {kind}."
    )
    no_list = SetInputTraversal(field_specs={}, related_attr="related_orders")
    assert iter_active_fields(_Set, value, no_list) is None


def test_default_set_input_traversal_depth() -> None:
    """DEFAULT_SET_INPUT_TRAVERSAL_DEPTH provides a neutral recursion ceiling across set families."""
    assert DEFAULT_SET_INPUT_TRAVERSAL_DEPTH == 8
    assert FilterSet._MAX_LOGIC_DEPTH == DEFAULT_SET_INPUT_TRAVERSAL_DEPTH


def test_iter_active_fields_propagates_a_hostile_config_related_attr_read() -> None:
    """The traversal config's attribute NAME read is consumer code; what it raises propagates.

    The config is a public dataclass a test double may replace; its ``related_attr``
    property's exception reaches the caller unchanged, like any other consumer hook's.
    """

    class _HostileConfig:
        handle_top_level_list = False

        @property
        def related_attr(self) -> NoReturn:
            raise RuntimeError("hostile config related_attr")

    with pytest.raises(RuntimeError, match="hostile config related_attr"):
        # basedpyright: the config whose related_attr raises is the hostile input under test;
        # iter_active_fields types the parameter as SetInputTraversal
        _ = iter_active_fields(object, {"name": "x"}, _HostileConfig())  # pyright: ignore[reportArgumentType]


# ---------------------------------------------------------------------------
# assert_set_traversal_depth -- one budget, shared sentence, defensive label read
# ---------------------------------------------------------------------------


def test_assert_set_traversal_depth_enforces_the_declared_budget() -> None:
    """Depths within budget pass silently; past budget raises the shared typed sentence."""

    class _Set:
        _MAX_LOGIC_DEPTH = 4

    assert_set_traversal_depth(_Set, 4, branch="related-branch", input_noun="related")
    with pytest.raises(ConfigurationError) as excinfo:
        assert_set_traversal_depth(_Set, 5, branch="related-branch", input_noun="related")
    assert str(excinfo.value) == (
        "test_assert_set_traversal_depth_enforces_the_declared_budget.<locals>._Set: "
        "related-branch nesting exceeded _MAX_LOGIC_DEPTH=4. Flatten the related input or "
        "split into multiple queries."
    )


@pytest.mark.parametrize(
    "namespace",
    [
        pytest.param({}, id="absent"),
        pytest.param({"_MAX_LOGIC_DEPTH": None}, id="none"),
        pytest.param({"_MAX_LOGIC_DEPTH": "10"}, id="non-int"),
    ],
)
def test_assert_set_traversal_depth_words_a_non_int_knob_with_the_default_sentence(
    namespace: dict[str, object],
) -> None:
    """A set without an int ``_MAX_LOGIC_DEPTH`` is capped at the neutral default, unnamed."""
    set_cls = type("_Set", (), namespace)

    assert_set_traversal_depth(
        set_cls,
        DEFAULT_SET_INPUT_TRAVERSAL_DEPTH,
        branch="related-branch",
        input_noun="related",
    )
    with pytest.raises(ConfigurationError) as excinfo:
        assert_set_traversal_depth(
            set_cls,
            DEFAULT_SET_INPUT_TRAVERSAL_DEPTH + 1,
            branch="related-branch",
            input_noun="related",
        )
    assert str(excinfo.value) == (
        "_Set: related-branch nesting exceeded the maximum traversal depth (8). Flatten the "
        "related input or split into multiple queries."
    )

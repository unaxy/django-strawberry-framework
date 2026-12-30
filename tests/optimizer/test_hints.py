"""What an ``OptimizerHint`` holds and what it refuses.

The ``Meta.optimizer_hints`` map is tested in ``tests/types/test_base.py``, what a hint does
to a plan in ``tests/optimizer/test_walker.py`` and to queries in
``examples/fakeshop/test_query/``, and which strategy values are valid in
``tests/optimizer/test_nested_fetch.py``.
"""

import re
import typing
from collections.abc import Callable

import pytest
from django.db.models import Prefetch
from django.utils.functional import SimpleLazyObject

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.optimizer.hints import OptimizerHint, hint_is_skip
from django_strawberry_framework.optimizer.nested_fetch import (
    NestedConnectionStrategy,
    WindowedPrefetchStrategy,
    resolve_strategy,
)
from tests._idioms import ClassReadRaises


# ``Prefetch[str]`` subscripts at run time through the ``django_stubs_ext.monkeypatch()`` the
# fakeshop settings make, which hands back ``Prefetch`` itself
class _PrefetchSubclass(Prefetch[str]):
    """A consumer ``Prefetch`` subclass."""


_PREFETCH = Prefetch("items")
_SUBCLASS = _PrefetchSubclass("items")
_BACKEND = WindowedPrefetchStrategy()


def _prefetch_through_factory(obj: object) -> OptimizerHint:
    """Build a prefetch hint through ``OptimizerHint.prefetch``."""
    # basedpyright: the non-Prefetch value is the hostile input under test;
    # OptimizerHint.prefetch types the parameter as a Prefetch
    return OptimizerHint.prefetch(obj)  # pyright: ignore[reportArgumentType]


def _prefetch_through_constructor(obj: object) -> OptimizerHint:
    """Build a prefetch hint through ``OptimizerHint(prefetch_obj=...)``."""
    # basedpyright: as above; OptimizerHint types prefetch_obj as a Prefetch
    return OptimizerHint(prefetch_obj=obj)  # pyright: ignore[reportArgumentType]


_BOTH_ROUTES = pytest.mark.parametrize(
    "route",
    [_prefetch_through_factory, _prefetch_through_constructor],
    ids=["factory", "direct"],
)


@pytest.mark.parametrize(
    ("hint", "directives"),
    [
        pytest.param(OptimizerHint(), {}, id="empty"),
        pytest.param(OptimizerHint.SKIP, {"skip": True}, id="skip"),
        pytest.param(OptimizerHint.select_related(), {"force_select": True}, id="select"),
        pytest.param(OptimizerHint.prefetch_related(), {"force_prefetch": True}, id="prefetch"),
        pytest.param(OptimizerHint.prefetch(_PREFETCH), {"prefetch_obj": _PREFETCH}, id="object"),
        pytest.param(
            OptimizerHint.prefetch(_SUBCLASS),
            {"prefetch_obj": _SUBCLASS},
            id="subclass",
        ),
        pytest.param(OptimizerHint.strategy("lateral"), {"nested_strategy": "lateral"}, id="name"),
        pytest.param(
            OptimizerHint.strategy(_BACKEND),
            {"nested_strategy": _BACKEND},
            id="backend",
        ),
        pytest.param(
            OptimizerHint(force_prefetch=True, nested_strategy="windowed"),
            {"force_prefetch": True, "nested_strategy": "windowed"},
            id="prefetch-and-strategy",
        ),
    ],
)
def test_a_hint_holds_what_it_was_given_and_nothing_else(
    hint: OptimizerHint,
    directives: dict[str, object],
) -> None:
    """Each directive is the very value given, and every other one is unset."""
    given: dict[str, object] = {**vars(hint)}
    held = {name: value for name, value in given.items() if value not in (None, False)}
    assert held == directives
    assert all(held[name] is value for name, value in directives.items())


class TestStrategyFactory:
    """``OptimizerHint.strategy(name)`` refuses what is no strategy where the hint is written."""

    def test_none_rejected(self) -> None:
        """``None`` must not collapse into the empty hint."""
        with pytest.raises(ConfigurationError, match=r"strategy name .*; got NoneType"):
            # basedpyright: the None strategy is the hostile input under test; OptimizerHint.strategy
            # types the parameter as StrategySelection
            OptimizerHint.strategy(None)  # pyright: ignore[reportArgumentType]

    def test_bad_name_raises_at_construction(self) -> None:
        """A typo'd strategy name fails loud through ``resolve_strategy``."""
        with pytest.raises(ConfigurationError, match="Unknown nested_connection_strategy"):
            OptimizerHint.strategy("winowed")
        with pytest.raises(ConfigurationError, match="Unknown nested_connection_strategy"):
            OptimizerHint(nested_strategy="not-a-strategy")

    def test_strategy_rejects_class_with_clean_name(self) -> None:
        """Passing a strategy class instead of an instance names the class, not 'type'."""
        with pytest.raises(ConfigurationError, match="WindowedPrefetchStrategy"):
            # basedpyright: the strategy class is the hostile input under test; OptimizerHint.strategy
            # types the parameter as StrategySelection
            OptimizerHint.strategy(WindowedPrefetchStrategy)  # pyright: ignore[reportArgumentType]

    def test_strategy_rejects_a_lazy_proxy_of_a_class_and_takes_one_of_an_instance(self) -> None:
        """A proxy of a strategy class is refused as the class is; one of an instance is kept.

        The class's ``plan`` is unbound, so a request planning with it would fail; the proxy
        of an instance plans as the instance does. ``resolve_strategy`` is the check
        ``OptimizerHint.strategy`` and the extension's ``nested_connection_strategy`` share.
        """
        with pytest.raises(ConfigurationError, match="got SimpleLazyObject"):
            _ = resolve_strategy(SimpleLazyObject(lambda: WindowedPrefetchStrategy))
        instance = SimpleLazyObject(WindowedPrefetchStrategy)
        assert resolve_strategy(instance) is instance


def test_public_annotations_resolve_at_runtime() -> None:
    """Ordinary introspection resolves the public dataclass and factory annotations."""
    resolved = typing.get_type_hints(OptimizerHint)
    assert resolved["nested_strategy"] == (str | NestedConnectionStrategy | None)
    factory_hints = typing.get_type_hints(OptimizerHint.strategy)
    assert factory_hints["name"] == (str | NestedConnectionStrategy)


class TestFrozenImmutability:
    """Every request reads the one hint ``Meta`` declared."""

    def test_skip_sentinel_cannot_be_mutated(self) -> None:
        """Writing a directive of a hint raises."""
        with pytest.raises(AttributeError):
            # basedpyright: the write to the frozen dataclass field is the mutation under test; the
            # checker rejects assignment to a frozen field
            OptimizerHint.SKIP.skip = False  # pyright: ignore[reportAttributeAccessIssue]


class TestInvalidStatesRejected:
    """Non-boolean flags, incompatible directives and non-``Prefetch`` objects raise."""

    @pytest.mark.parametrize(
        "kwargs",
        [{"force_select": None}, {"force_prefetch": ""}, {"skip": "false"}],
        ids=["force-select", "force-prefetch", "skip"],
    )
    def test_non_bool_flags_raise(self, kwargs: dict[str, object]) -> None:
        """Truthy and falsy non-booleans must not control dispatch; the message names the flag."""
        with pytest.raises(ConfigurationError, match=re.escape(f"for: {list(kwargs)}")):
            # basedpyright: each non-bool flag is the hostile input under test; OptimizerHint types
            # the flags as bool
            OptimizerHint(**kwargs)  # pyright: ignore[reportArgumentType]

    @pytest.mark.parametrize(
        ("build", "message"),
        [
            (lambda: OptimizerHint(skip=True, force_select=True), "skip=True"),
            (lambda: OptimizerHint(skip=True, force_prefetch=True), "skip=True"),
            (lambda: OptimizerHint(skip=True, prefetch_obj=_PREFETCH), "skip=True"),
            (
                lambda: OptimizerHint(force_select=True, force_prefetch=True),
                "both force_select and force_prefetch",
            ),
            (lambda: OptimizerHint(prefetch_obj=_PREFETCH, force_select=True), "prefetch_obj="),
            (lambda: OptimizerHint(prefetch_obj=_PREFETCH, force_prefetch=True), "prefetch_obj="),
            (lambda: OptimizerHint(nested_strategy="auto", skip=True), "nested_strategy="),
            (
                lambda: OptimizerHint(nested_strategy="auto", prefetch_obj=_PREFETCH),
                "nested_strategy=",
            ),
            (lambda: OptimizerHint(nested_strategy="auto", force_select=True), "nested_strategy="),
        ],
        ids=[
            "skip-select",
            "skip-prefetch",
            "skip-object",
            "select-prefetch",
            "object-select",
            "object-prefetch",
            "strategy-skip",
            "strategy-object",
            "strategy-select",
        ],
    )
    def test_conflicting_directives_raise(
        self,
        build: Callable[[], OptimizerHint],
        message: str,
    ) -> None:
        """Two directives that contradict each other are refused as the hint is written."""
        with pytest.raises(ConfigurationError, match=message):
            _ = build()

    @_BOTH_ROUTES
    @pytest.mark.parametrize(
        ("value", "kind"),
        [("entries__items", "str"), (SimpleLazyObject(lambda: _PREFETCH), "SimpleLazyObject")],
        ids=["lookup-string", "lazy-proxy"],
    )
    def test_prefetch_obj_rejects_non_prefetch_value(
        self,
        route: Callable[[object], OptimizerHint],
        value: object,
        kind: str,
    ) -> None:
        """A lookup string is no ``Prefetch``, and neither is a lazy proxy of one."""
        with pytest.raises(ConfigurationError, match=f"Prefetch instance; got {kind}"):
            _ = route(value)

    def test_prefetch_factory_rejects_none(self) -> None:
        """``None`` must not collapse into the empty hint."""
        with pytest.raises(ConfigurationError, match="Prefetch instance; got NoneType"):
            _ = _prefetch_through_factory(None)

    @_BOTH_ROUTES
    def test_prefetch_obj_rejects_raising_class_read(
        self,
        route: Callable[[object], OptimizerHint],
    ) -> None:
        """A value whose ``__class__`` read raises is not a ``Prefetch``: the rejection stays typed."""
        with pytest.raises(ConfigurationError, match="Prefetch instance; got ClassReadRaises"):
            _ = route(ClassReadRaises())


def test_hint_is_skip_reads_the_skip_directive_alone() -> None:
    """``None`` and a hint without ``skip`` are not skips; ``SKIP`` is."""
    assert hint_is_skip(None) is False
    assert hint_is_skip(OptimizerHint.SKIP) is True
    assert hint_is_skip(OptimizerHint.select_related()) is False

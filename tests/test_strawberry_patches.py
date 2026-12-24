"""Tests for the Strawberry connection-page rebind.

System-under-test: :mod:`django_strawberry_framework._strawberry_patches`,
applied at app-load time by
:meth:`django_strawberry_framework.apps.DjangoStrawberryFrameworkConfig.ready`.

The rebind's outcome - a page whose ``edges`` / ``pageInfo`` a ``NameConverter``
respells still reads its rows - is earned over real HTTP in
``examples/fakeshop/test_query/test_library_api.py``
(``test_snake_case_page_info_only_page_reports_has_next_page``) and
``examples/fakeshop/test_query/test_connection_names_api.py``. The rows here pin
its install lifecycle, the upstream call shape it refuses to run without, the
``APPLY_UPSTREAM_PATCHES`` opt-out, the arguments the rebound check accepts, and, on a
plain Strawberry ``ListConnection`` a parent field's resolver builds, the depth it
searches and the directives it honors.
"""

from collections.abc import Iterator
from functools import partial

import pytest
import pytest_django
import strawberry
from strawberry import relay
from strawberry.relay import types as relay_types
from strawberry.relay import utils as relay_utils
from strawberry.schema.config import StrawberryConfig

from django_strawberry_framework import _strawberry_patches as patches
from django_strawberry_framework.utils._narrowing import read_attr


def _installed_check() -> object:
    return read_attr(relay_types, patches._EDGES_CHECK)


def test_ready_rebinds_the_types_global_and_leaves_utils_alone() -> None:
    """By collection, ``AppConfig.ready()`` has rebound ``strawberry.relay.types`` only."""
    assert _installed_check() is patches._edges_requested
    assert relay_utils.should_resolve_list_connection_edges is not _installed_check()


def test_apply_is_idempotent_and_rebinds_a_restored_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repeated ``apply()`` keeps the one rebind; one after a third-party restore rebinds it."""
    patches.apply()
    patches.apply()
    assert _installed_check() is patches._edges_requested

    monkeypatch.setattr(
        relay_types,
        patches._EDGES_CHECK,
        relay_utils.should_resolve_list_connection_edges,
    )
    patches.apply()

    assert _installed_check() is patches._edges_requested


class _InlinedCheckConnection:
    """A ``resolve_connection`` that no longer reads the module global."""

    @classmethod
    def resolve_connection(cls) -> bool:
        return False


def test_apply_fails_loudly_when_resolve_connection_stops_calling_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release that inlines the check would leave the rebind installed and inert."""
    monkeypatch.setattr(
        relay_types.ListConnection,
        "resolve_connection",
        _InlinedCheckConnection.resolve_connection,
    )
    with pytest.raises(RuntimeError, match="no longer calls") as excinfo:
        patches.apply()
    assert (
        'DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": {"strawberry": False}}'
        in str(excinfo.value)
    )


@pytest.mark.parametrize(
    "toggle",
    [False, {"strawberry": False}],
    ids=["global-off", "dependency-off"],
)
def test_apply_respects_the_upstream_patch_opt_out(
    settings: pytest_django.Settings,
    monkeypatch: pytest.MonkeyPatch,
    toggle: object,
) -> None:
    """Opting out leaves upstream's connection-page check in place."""
    monkeypatch.setattr(
        relay_types,
        patches._EDGES_CHECK,
        relay_utils.should_resolve_list_connection_edges,
    )
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": toggle}

    patches.apply()

    assert _installed_check() is relay_utils.should_resolve_list_connection_edges


@strawberry.type
class _Fruit(relay.Node):
    code: relay.NodeID[int]
    name: str


@strawberry.type
class _Basket:
    fruits: relay.ListConnection[_Fruit]


#: Every row ``_fruits`` hands out, appended as the connection pulls it.
_PULLED: list[int] = []


def _fruits() -> Iterator[_Fruit]:
    for code in range(3):
        _PULLED.append(code)
        yield _Fruit(code=code, name=f"fruit-{code}")


@strawberry.type
class _BasketQuery:
    @strawberry.field
    def basket(self, info: strawberry.Info) -> _Basket:
        page = relay.ListConnection[_Fruit].resolve_connection(_fruits(), info=info, first=2)
        # A sync-iterable source resolves synchronously, never to an awaitable.
        assert isinstance(page, relay.ListConnection)
        return _Basket(fruits=page)


@pytest.mark.parametrize(
    ("auto_camel_case", "document", "fruits"),
    [
        (
            True,
            "{ basket { fruits { edges { node { name } } } } }",
            {"edges": [{"node": {"name": "fruit-0"}}, {"node": {"name": "fruit-1"}}]},
        ),
        (
            True,
            "{ basket { fruits { pageInfo { hasNextPage } } } }",
            {"pageInfo": {"hasNextPage": True}},
        ),
        (
            False,
            "{ basket { fruits { page_info { has_next_page } } } }",
            {"page_info": {"has_next_page": True}},
        ),
    ],
    ids=["edges", "page-info", "snake-page-info"],
)
def test_a_page_selected_below_the_resolved_field_is_served(
    *,
    auto_camel_case: bool,
    document: str,
    fruits: dict[str, object],
) -> None:
    """A connection a parent's resolver builds reads the page selected a level down.

    The rebound check searches below the field the resolver's ``info`` names, as
    upstream's does, and matches the page fields by Python name at that depth.
    """
    _PULLED.clear()
    config = StrawberryConfig(auto_camel_case=auto_camel_case)
    schema = strawberry.Schema(query=_BasketQuery, config=config)

    result = schema.execute_sync(document)

    assert result.errors is None, result.errors
    assert _PULLED == [0, 1, 2]
    assert result.data == {"basket": {"fruits": fruits}}


def test_a_page_is_served_when_upstream_passes_the_field_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release passing the page's wire names beside ``info`` gets the same answer.

    The names passed here are not the ones this schema publishes, so a check that read
    them would serve the empty page.
    """
    monkeypatch.setattr(
        relay_types,
        patches._EDGES_CHECK,
        partial(patches._edges_requested, field_names=("edges", "pageInfo")),
    )
    config = StrawberryConfig(auto_camel_case=False)
    schema = strawberry.Schema(query=_BasketQuery, config=config)

    result = schema.execute_sync("{ basket { fruits { page_info { has_next_page } } } }")

    assert result.errors is None, result.errors
    assert result.data == {"basket": {"fruits": {"page_info": {"has_next_page": True}}}}


@pytest.mark.parametrize(
    "document",
    [
        "{ basket { fruits { __typename } } }",
        "{ basket { fruits { ...edges } } } fragment edges on FruitConnection { __typename }",
    ],
    ids=["typename", "spread-named-edges"],
)
def test_a_page_unselected_below_the_resolved_field_pulls_no_row(document: str) -> None:
    """Nothing under ``edges`` / ``pageInfo`` at any depth: the source is never pulled."""
    _PULLED.clear()
    schema = strawberry.Schema(query=_BasketQuery)

    result = schema.execute_sync(document)

    assert result.errors is None, result.errors
    assert result.data == {"basket": {"fruits": {"__typename": "FruitConnection"}}}
    assert _PULLED == []


@pytest.mark.parametrize(
    "document",
    [
        "{ basket { fruits { __typename edges @skip(if: true) { cursor } } } }",
        (
            "query($page: Boolean = false) {"
            " basket { fruits { __typename edges @include(if: $page) { cursor } } } }"
        ),
        (
            "{ basket { fruits { __typename ...Page @skip(if: true) } } }"
            " fragment Page on FruitConnection { edges { cursor } }"
        ),
        "{ basket { fruits { __typename ... @skip(if: true) { edges { cursor } } } } }",
    ],
    ids=[
        "field",
        "variable",
        "spread",
        "inline-fragment",
    ],
)
def test_a_page_left_out_by_a_directive_pulls_no_row(document: str) -> None:
    """A page ``@skip`` / ``@include`` leaves out is not selected: the source is never pulled."""
    _PULLED.clear()
    schema = strawberry.Schema(query=_BasketQuery)

    result = schema.execute_sync(document)

    assert result.errors is None, result.errors
    assert result.data == {"basket": {"fruits": {"__typename": "FruitConnection"}}}
    assert _PULLED == []

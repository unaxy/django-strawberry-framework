"""Script test for ``examples/fakeshop/test_query/conftest.py``: who finds the project schema."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LIVE = "examples/fakeshop/test_query"
#: Run in this order on one worker. Twice over, a live test, a skipped one, a package test that
#: clears the registry, and a live test that reads the project schema. The first live test leaves
#: that schema as it was, and the second replaces it with a registry of its own.
_ORDER = (
    f"{_LIVE}/test_glossary_api.py::test_order_glossary_terms_by_title_desc",
    f"{_LIVE}/test_glossary_api.py::test_filter_glossary_terms_by_status_key",
    "tests/test_registry.py::test_definition_for_graphql_name_returns_match",
    f"{_LIVE}/test_products_api.py::test_create_item_happy_path",
    f"{_LIVE}/test_auth_api.py::test_an_unplanned_relation_under_me_is_strictness_visible_over_http",
    f"{_LIVE}/test_glossary_api.py::test_filter_glossary_terms_by_spec_mention_and_select_edges",
    "tests/test_registry.py::test_definition_for_graphql_name_honors_meta_name",
    f"{_LIVE}/test_products_api.py::test_update_item_non_colliding_partial_update",
)

#: Sets the order last, because pytest-django moves the tests that use the database to the front.
_PLUGIN = f"""
import sys

import pytest

ORDER = {_ORDER!r}


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    items.sort(key=lambda item: ORDER.index(item.nodeid))
    for skipped in (items[1], items[5]):
        skipped.add_marker(pytest.mark.skip(reason="sets no fixture up"))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if item.nodeid in (ORDER[2], ORDER[6]):
        assert hasattr(sys.modules["config.schema"], "schema"), "left without a project schema"
"""


def test_a_skipped_test_at_the_edge_of_the_live_suites_leaves_no_stale_schema(
    tmp_path: Path,
) -> None:
    """The suite entered next finds the project schema, and so does the live test after it.

    A skipped test sets no fixture up, so a live suite's own fixtures cannot tell that the
    worker leaves with it.
    """
    _ = (tmp_path / "edge_plugin.py").write_text(_PLUGIN, encoding="utf-8")
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in {"FAKESHOP_PG_DSN", "FAKESHOP_SHARDED"}
        and not name.startswith(("PYTEST_", "COV_"))
    }
    environment["PYTHONPATH"] = str(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "edge_plugin",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-q",
            *_ORDER,
        ],
        cwd=_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "6 passed, 2 skipped" in completed.stdout, completed.stdout

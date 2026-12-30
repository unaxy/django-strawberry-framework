"""DB-free test-client tests for endpoints, multipart bodies, responses, mixin assertions, and exports.

Placement per spec-043 Decision 11 and the live-first split: the client cases that
post to fakeshop's own ``/graphql/`` live in ``examples/fakeshop/test_query/``, in
``test_client_api.py``, ``test_products_api.py`` and ``test_uploads_api.py``. This
file owns only what a live request cannot (or need not) pin:

- the endpoint-resolution precedence ladder (per-call > constructor > class attr
  > settings key > default);
- the owned builder's uniform path-keyed map rule;
- ``files={}`` staying a plain JSON post, and ``operation_name=""`` being sent;
- the assertion helpers' FAILURE directions against canned responses (their
  PASSING directions ride the live unittest tests);
- the mixin's ``self.client`` delegation and endpoint rungs;
- the wrapped client: an explicit falsy one kept, an ``AsyncClient`` by default for the async one;
- the ``__test__ = False`` collection guard and the export surface.

Every test here is DB-free: no schema reload, no ``seed_data``, no database row.
Each post is a real request through Django's own handler, routed by this module's
``urlpatterns`` (its own ``ROOT_URLCONF``, no middleware) to a local view that
answers with what it received.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Iterator

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpRequest, JsonResponse
from django.test import AsyncClient, Client, SimpleTestCase, override_settings
from django.urls import re_path
from graphql import GraphQLFormattedError

import django_strawberry_framework
from django_strawberry_framework import testing as testing_root
from django_strawberry_framework.testing import (
    AsyncTestClient,
    GraphQLTestMixin,
    Response,
    TestClient,
)
from tests._idioms import json_at, json_loads


def _echo_view(request: HttpRequest) -> JsonResponse:
    """Answer with the request's path, probe header, content type, body and file names."""
    multipart = request.content_type == "multipart/form-data"
    return JsonResponse(
        {
            "data": {
                "path": request.path,
                "probe": request.headers.get("X-Probe"),
                "content_type": request.content_type,
                "body": request.POST.dict() if multipart else json.loads(request.body),
                "files": {name: str(upload) for name, upload in request.FILES.items()},
            },
        },
    )


#: This module is its own ``ROOT_URLCONF``: every path reaches the echo view.
urlpatterns = [re_path(r"^.*$", _echo_view)]


@pytest.fixture(autouse=True)
def _echo_urlconf() -> Iterator[None]:
    """Route every request to ``_echo_view`` with no middleware in the way."""
    with override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=[]):
        yield


# ---------------------------------------------------------------------------
# Endpoint resolution - DB-free mechanics.
# ---------------------------------------------------------------------------


def test_settings_key_sets_the_endpoint_and_the_default_restores_after_override() -> None:
    """The ``TESTING_ENDPOINT`` key is read at construction, on both clients.

    The second half pins that the ``conf.py`` settings read is live: after the
    override exits, a fresh client is back on the ``"/graphql/"`` default (fakeshop's
    mount, slash kept) - nothing is baked in at import.
    """
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"TESTING_ENDPOINT": "/alt/"}):
        assert TestClient().path == "/alt/"
        assert AsyncTestClient().path == "/alt/"  # the async twin rides the same ladder
    assert TestClient().path == "/graphql/"


def test_constructor_path_outranks_the_settings_key() -> None:
    """Constructor rung: an explicit ``path=`` wins over the settings key.

    The resolved endpoint is also forwarded to the engine base, so the
    inherited ``url`` attribute mirrors ``path`` instead of reading the base's
    ``"/graphql/"`` default while ``path`` reads the real endpoint.
    """
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"TESTING_ENDPOINT": "/settings/"}):
        client = TestClient("/explicit/")
    assert client.path == "/explicit/"
    assert client.url == "/explicit/"  # the base's attribute, kept in sync


def test_per_call_url_outranks_the_constructor_and_never_persists() -> None:
    """Per-call rung: ``query(url=)`` wins for ONE request; ``self.path`` is untouched.

    The overridden call reaches ``/percall/`` with the caller's header, the
    ``Response`` carries that request's own raw response, and the next un-overridden
    call falls back to the constructor path.
    """
    client = TestClient("/constructor/")

    res = client.query("{ ok }", url="/percall/", headers={"X-Probe": "per-call"})
    assert isinstance(res, Response)
    assert json_at(res.data, "path") == "/percall/"
    assert json_at(res.data, "probe") == "per-call"
    assert res.response.wsgi_request.path == "/percall/"
    assert client.path == "/constructor/"

    assert json_at(client.query("{ ok }").data, "path") == "/constructor/"


# ---------------------------------------------------------------------------
# The owned builder: the JSON body and the uniform map rule.
# ---------------------------------------------------------------------------


def test_empty_files_dict_is_a_plain_json_post() -> None:
    """``files={}`` posts the plain JSON body, never a multipart or mixed envelope.

    The whole body is compared, so an ``operation_name`` left at ``None`` sends no
    ``operationName`` key either.
    """
    res = TestClient().query("{ ok }", variables={"a": 1}, files={})

    assert json_at(res.data, "content_type") == "application/json"
    assert json_at(res.data, "body") == {"query": "{ ok }", "variables": {"a": 1}}


def test_empty_operation_name_is_sent_instead_of_dropped() -> None:
    """An explicit ``operation_name=""`` reaches the endpoint as an empty ``operationName``."""
    res = TestClient().query("{ ok }", operation_name="")
    assert json_at(res.data, "body") == {"query": "{ ok }", "operationName": ""}


def test_map_rule_is_uniform_across_path_shapes() -> None:
    """One rule, ``map[path] = ["variables." + path]``, for a variable, a field and a list index.

    No fakeshop mutation takes a list of uploads, so the list-index path is pinned here,
    beside the other two; ``operationName`` lands INSIDE the JSON-encoded ``operations``
    field.
    """
    document = "mutation Up($file: Upload!, $data: SpecInput!, $tags: [Upload!]!) { up }"
    variables = {"file": None, "data": {"image": None}, "tags": [None, None]}
    res = TestClient().query(
        document,
        variables,
        files={
            "file": SimpleUploadedFile("top", b"1"),
            "data.image": SimpleUploadedFile("nested", b"2"),
            "tags.0": SimpleUploadedFile("listed", b"3"),
        },
        operation_name="Up",
    )

    operations = json_at(res.data, "body", "operations")
    assert isinstance(operations, str)
    assert json_loads(operations) == {
        "query": document,
        "operationName": "Up",
        "variables": variables,
    }
    file_map = json_at(res.data, "body", "map")
    assert isinstance(file_map, str)
    assert json_loads(file_map) == {
        "file": ["variables.file"],
        "data.image": ["variables.data.image"],
        "tags.0": ["variables.tags.0"],
    }
    assert json_at(res.data, "files") == {
        "file": "top",
        "data.image": "nested",
        "tags.0": "listed",
    }


# ---------------------------------------------------------------------------
# Surface guards - DB-free.
# ---------------------------------------------------------------------------


def test_clients_carry_the_pytest_collection_guard() -> None:
    """``__test__ is False`` on both clients.

    Without the guard, pytest collects the imported ``TestClient`` as a suite and warns -
    a hard failure under the repo's ``-W error`` posture the moment any test
    module imports the client.
    """
    assert TestClient.__test__ is False
    assert AsyncTestClient.__test__ is False


class _FalsyClient(Client):
    """A Django test client that is falsy."""

    def __bool__(self) -> bool:
        return False


class _FalsyAsyncClient(AsyncClient):
    """A Django async test client that is falsy."""

    def __bool__(self) -> bool:
        return False


def test_clients_preserve_an_explicit_falsy_transport() -> None:
    """An explicitly supplied client is selected by presence, not truthiness."""
    supplied = _FalsyClient()
    assert TestClient(client=supplied).client is supplied
    supplied_async = _FalsyAsyncClient()
    assert AsyncTestClient(client=supplied_async).client is supplied_async


def test_async_client_defaults_to_djangos_async_transport() -> None:
    """With no transport supplied, the async twin builds an ``AsyncClient``, not a sync one."""
    assert isinstance(AsyncTestClient().client, AsyncClient)


@pytest.mark.parametrize(
    "name",
    [
        "TestClient",
        "AsyncTestClient",
        "Response",
        "GraphQLTestMixin",
        "GraphQLTestCase",
        "GraphQLTransactionTestCase",
    ],
    ids=str,
)
def test_export_surface_is_the_testing_root_not_the_package_root(name: str) -> None:
    """The six names live on ``testing``'s ``__all__``; the package root has none.

    The no-root-export contract is pinned by its two accurate shapes (spec-043
    Decision 4): ``getattr`` on the root raises ``AttributeError`` (the PEP 562
    ``__getattr__`` seam), and the ``from ... import`` STATEMENT form surfaces
    that as ``ImportError`` - Python's import machinery converts the module
    ``__getattr__``'s ``AttributeError`` for ``from ... import ...``.
    """
    assert name in testing_root.__all__
    assert getattr(testing_root, name) is not None

    assert not hasattr(django_strawberry_framework, name)
    with pytest.raises(AttributeError):
        getattr(django_strawberry_framework, name)
    with pytest.raises(ImportError):
        # The import statement is the probe; it raises, so the name is never bound.
        # basedpyright: the package root's PEP 562 __getattr__ returns Any; the statement
        # under test raises before it binds anything
        from django_strawberry_framework import TestClient as _  # noqa: F401, PLC0415 - the import is the probe  # pyright: ignore[reportAny]


# ---------------------------------------------------------------------------
# Mixin mechanics: the ``self.client`` delegation and the endpoint rungs.
# ---------------------------------------------------------------------------


class MixinEndpointTests(GraphQLTestMixin, SimpleTestCase):
    """``GRAPHQL_URL`` unset: the default and the settings key, through the case's own client."""

    def test_mixin_query_delegates_to_the_test_cases_own_client(self) -> None:
        """The post is JSON, to the default endpoint, with the header ``self.client`` carries."""
        self.client = Client(headers={"X-Probe": "case"})
        res = self.query("{ ok }")
        assert isinstance(res, Response)
        assert json_at(res.data, "probe") == "case"
        assert json_at(res.data, "path") == "/graphql/"
        assert json_at(res.data, "content_type") == "application/json"

    def test_mixin_settings_rung_applies_when_the_class_attr_is_unset(self) -> None:
        """The settings key is read at call time, so an override inside a test applies."""
        with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"TESTING_ENDPOINT": "/settings/"}):
            res = self.query("{ ok }")
        assert json_at(res.data, "path") == "/settings/"


class MixinClassAttrEndpointTests(GraphQLTestMixin, SimpleTestCase):
    """``GRAPHQL_URL`` set: it outranks the settings key, and a per-call ``url=`` outranks it."""

    GRAPHQL_URL: str | None = "/classattr/"

    def test_mixin_class_attr_rung_beats_the_settings_key_and_the_default(self) -> None:
        with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"TESTING_ENDPOINT": "/settings/"}):
            res = self.query("{ ok }")
        assert json_at(res.data, "path") == "/classattr/"

    def test_mixin_per_call_url_rung_beats_the_class_attr(self) -> None:
        res = self.query("{ ok }", url="/percall/")
        assert json_at(res.data, "path") == "/percall/"


# ---------------------------------------------------------------------------
# The assertion helpers' FAILURE directions, against canned Responses (their
# PASSING directions are earned live in test_query/test_client_api.py).
# ---------------------------------------------------------------------------


class AssertionHelperFailureDirectionTests(GraphQLTestMixin, unittest.TestCase):
    """Both assertion helpers FAIL in the right direction, carrying the decoded content.

    Canned Responses, no live request: the helpers are pure functions over a
    typed :class:`Response`, so their FAILURE directions are pinned against
    constructed responses here (spec-043 Decision 11 + the live-first split).
    Composed over ``unittest.TestCase`` (not the DB-backed
    ``GraphQLTestCase``) so this file stays DB-free. The ``client`` slot is declared for the
    mixin's host type and never read: the helpers under test touch no transport.
    """

    client: Client

    @staticmethod
    def _canned(
        *,
        errors: list[GraphQLFormattedError] | None,
        data: dict[str, object] | None,
        status_code: int = 200,
    ) -> Response[JsonResponse]:
        raw = JsonResponse({"data": data}, status=status_code)
        return Response(errors=errors, data=data, extensions=None, response=raw)

    def test_assert_response_no_errors_fails_on_an_errors_response(self) -> None:
        res = self._canned(errors=[{"message": "nope"}], data=None)
        with pytest.raises(AssertionError) as ctx:
            self.assertResponseNoErrors(res)
        assert "nope" in str(ctx.value)  # the decoded errors ride the message

    def test_assert_response_no_errors_fails_readably_on_a_non_200_without_errors(self) -> None:
        # A transport failure whose JSON body has no ``errors`` key: the status
        # check fails and the message still carries the decoded content (both
        # fields), never a bare ``None``.
        res = self._canned(errors=None, data={"detail": "boom"}, status_code=500)
        with pytest.raises(AssertionError) as ctx:
            self.assertResponseNoErrors(res)
        assert "boom" in str(ctx.value)

    def test_assert_response_no_errors_fails_with_custom_msg(self) -> None:
        res = self._canned(errors=[{"message": "nope"}], data=None)
        with pytest.raises(AssertionError) as ctx:
            self.assertResponseNoErrors(res, msg="custom no-errors failure")
        assert "custom no-errors failure" in str(ctx.value)

    def test_assert_response_has_errors_fails_on_a_clean_response(self) -> None:
        res = self._canned(errors=None, data={"__typename": "Query"})
        with pytest.raises(AssertionError) as ctx:
            self.assertResponseHasErrors(res)
        assert "__typename" in str(ctx.value)

    def test_assert_response_has_errors_fails_with_custom_msg(self) -> None:
        res = self._canned(errors=None, data={"__typename": "Query"})
        with pytest.raises(AssertionError) as ctx:
            self.assertResponseHasErrors(res, msg="custom has-errors failure")
        assert "custom has-errors failure" in str(ctx.value)

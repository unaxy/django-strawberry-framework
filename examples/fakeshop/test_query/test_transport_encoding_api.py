"""Live HTTP tests for multipart codecs, form encodings and the GET query-string decode.

A form's encoding is judged when the view takes the request, so one a project middleware
assigns after the boundary middleware's own check is refused too.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Generator, Sequence

import pytest
import strawberry
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.middleware.csrf import get_token
from django.test import AsyncClient, Client, RequestFactory, override_settings
from django.test.client import encode_multipart
from django.urls import URLPattern, path
from django.utils.deprecation import MiddlewareMixin

from django_strawberry_framework import DjangoSchema
from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView

pytestmark = pytest.mark.usefixtures("private_registry")
_UNCHANGED = object()
_ENCODING: dict[str, object] = {"effective": _UNCHANGED}
_ENCODING_ATTRIBUTE = "encoding"
_BOUNDARY = "GraphQLCodecBoundary"
_FORM_TYPE = f"multipart/form-data; boundary={_BOUNDARY}"
_VALUE = "caf\u00e9_\u00fcber"
_REFUSAL = b"Unable to parse request body as JSON"
_BOUNDARY_ENTRY = (
    "django_strawberry_framework.middleware.request_body.GraphQLRequestBodyBoundaryMiddleware"
)


@strawberry.type
class _Query:
    @strawberry.field
    def echo(self, value: str) -> str:
        return value


urlpatterns: list[URLPattern] = []


class EncodingMiddleware:
    """Apply a consumer's public per-request encoding override before the view boundary."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        """Bind the following middleware without inspecting or coercing the encoding."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if _ENCODING["effective"] is not _UNCHANGED:
            setattr(request, _ENCODING_ATTRIBUTE, _ENCODING["effective"])
        return self.get_response(request)


class LateEncodingMiddleware(MiddlewareMixin):
    """A project middleware that assigns the encoding once the URL has resolved."""

    def process_view(
        self,
        request: HttpRequest,
        _callback: Callable[..., HttpResponseBase],
        _callback_args: tuple[object, ...],
        _callback_kwargs: dict[str, object],
    ) -> None:
        request.encoding = "iso-8859-1"


class BodyReadingMiddleware(MiddlewareMixin):
    """A project middleware that reads the body on the way in, as a signature check does."""

    def process_request(self, request: HttpRequest) -> None:
        _ = request.body


_CSRF_ENTRY = "django.middleware.csrf.CsrfViewMiddleware"
_LATE_ENTRY = f"{__name__}.LateEncodingMiddleware"
_READING_ENTRY = f"{__name__}.BodyReadingMiddleware"


@contextlib.contextmanager
def _mounted(
    effective: object = _UNCHANGED,
    *,
    default_charset: str = "utf-8",
    chain: Sequence[str] = (f"{__name__}.EncodingMiddleware", _BOUNDARY_ENTRY),
) -> Generator[None, None, None]:
    previous_patterns = list(urlpatterns)
    previous_encoding = _ENCODING["effective"]
    schema = DjangoSchema(query=_Query)
    urlpatterns[:] = [
        path(
            "graphql-codec/sync/",
            DjangoGraphQLView.as_view(schema=schema, multipart_uploads_enabled=True),
        ),
        path(
            "graphql-codec/async/",
            AsyncDjangoGraphQLView.as_view(schema=schema, multipart_uploads_enabled=True),
        ),
    ]
    _ENCODING["effective"] = effective
    try:
        with override_settings(
            ROOT_URLCONF=__name__,
            MIDDLEWARE=list(chain),
            DEFAULT_CHARSET=default_charset,
        ):
            yield
    finally:
        _ENCODING["effective"] = previous_encoding
        urlpatterns[:] = previous_patterns


def _declaring(content_type: str, declared: str | None) -> str:
    """``content_type`` with a ``charset`` parameter, or as it stands."""
    return content_type if declared is None else f"{content_type}; charset={declared}"


async def _response(
    *,
    is_async: bool,
    body: bytes,
    content_type: str,
    method: str = "POST",
    enforce_csrf: bool = False,
) -> HttpResponse:
    """Send one body with the CSRF cookie and its token, checked where ``enforce_csrf`` asks."""
    url = "/graphql-codec/async/" if is_async else "/graphql-codec/sync/"
    client = (AsyncClient if is_async else Client)(enforce_csrf_checks=enforce_csrf)
    client.cookies["csrftoken"] = csrf_token = get_token(RequestFactory().get(url))
    headers = {"X-CSRFToken": csrf_token}
    if isinstance(client, AsyncClient):
        # raw-envelope exemption: the body's bytes and declared codec are the subject.
        response = await client.generic(
            method,
            url,
            data=body,
            content_type=content_type,
            headers=headers,
        )
    else:
        # raw-envelope exemption: the body's bytes and declared codec are the subject.
        response = client.generic(
            method,
            url,
            data=body,
            content_type=content_type,
            headers=headers,
        )
    assert isinstance(response, HttpResponse)
    return response


async def _multipart_response(
    *,
    is_async: bool,
    declared: str | None,
    value: str = _VALUE,
    enforce_csrf: bool = False,
) -> HttpResponse:
    operations = json.dumps(
        {
            "query": "query Echo($value: String!) { echo(value: $value) }",
            "variables": {"value": value},
        },
        ensure_ascii=False,
    )
    return await _response(
        is_async=is_async,
        body=encode_multipart(_BOUNDARY, {"operations": operations, "map": "{}"}),
        content_type=_declaring(_FORM_TYPE, declared),
        enforce_csrf=enforce_csrf,
    )


def _assert_response(response: HttpResponse, *, accepted: bool, value: str = _VALUE) -> None:
    if accepted:
        assert response.status_code == 200
        assert json.loads(response.content) == {"data": {"echo": value}}
    else:
        assert response.status_code == 400
        assert response.content == _REFUSAL
        assert response.headers["Content-Type"].startswith("text/plain")


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("declared", "accepted"),
    [
        pytest.param("utf-8", True, id="utf-8"),
        pytest.param("UTF-8", True, id="uppercase"),
        pytest.param("utf8", True, id="unhyphenated"),
        pytest.param("u8", True, id="obscure-alias"),
        pytest.param("utf-8-sig", False, id="different-bom-codec"),
        pytest.param("iso-8859-1; charset=utf-8", True, id="repeated-utf-8-last"),
        pytest.param("utf-8; charset=iso-8859-1", False, id="repeated-latin1-last"),
    ],
)
async def test_declared_utf8_aliases_preserve_the_multibyte_operation(
    declared: str,
    *,
    accepted: bool,
    is_async: bool,
) -> None:
    """Python's UTF-8 aliases execute unchanged while the distinct BOM codec is refused.

    A repeated parameter counts as Django reads it, by its last value.
    """
    with _mounted():
        response = await _multipart_response(is_async=is_async, declared=declared)
        _assert_response(response, accepted=accepted)


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "effective",
    [
        pytest.param(b"utf-8", id="bytes"),
        pytest.param(42, id="integer"),
        pytest.param(object(), id="object"),
        pytest.param("utf-8\x00", id="embedded-nul"),
        pytest.param("\ud800", id="lone-surrogate"),
    ],
)
async def test_an_unusable_middleware_encoding_gets_the_controlled_form_refusal(
    effective: object,
    *,
    is_async: bool,
) -> None:
    """A public request-encoding assignment cannot replace the form refusal with a server error."""
    with _mounted(effective):
        response = await _multipart_response(is_async=is_async, declared="utf-8")
        _assert_response(response, accepted=False)


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("declared", "effective", "accepted"),
    [
        pytest.param("iso-8859-1", "utf-8", False, id="declared-latin1-effective-utf8"),
        pytest.param("no-such-codec", "utf-8", False, id="unknown-declaration-effective-utf8"),
        pytest.param(None, "iso-8859-1", False, id="undeclared-effective-latin1"),
        pytest.param(None, "utf-8", True, id="undeclared-effective-utf8"),
        pytest.param("utf-8", "utf-8", True, id="declared-and-effective-utf8"),
    ],
)
async def test_the_declaration_and_the_actual_form_decoder_must_each_be_utf8(
    declared: str | None,
    effective: str,
    *,
    accepted: bool,
    is_async: bool,
) -> None:
    """Neither a client declaration nor a middleware override can mask the other's codec."""
    with _mounted(effective):
        response = await _multipart_response(is_async=is_async, declared=declared)
        _assert_response(response, accepted=accepted)


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("declared", [None, "utf-8"], ids=["undeclared", "declared-utf8"])
@pytest.mark.parametrize(
    "chain",
    [
        pytest.param([_LATE_ENTRY], id="no-boundary-entry"),
        pytest.param([_BOUNDARY_ENTRY, _LATE_ENTRY], id="no-csrf-entry"),
        pytest.param([_BOUNDARY_ENTRY, _LATE_ENTRY, _CSRF_ENTRY], id="before-csrf"),
        pytest.param([_BOUNDARY_ENTRY, _CSRF_ENTRY, _LATE_ENTRY], id="after-csrf"),
        pytest.param(
            [
                _READING_ENTRY,
                _BOUNDARY_ENTRY,
                _CSRF_ENTRY,
                _LATE_ENTRY,
            ],
            id="after-csrf-body-read",
        ),
    ],
)
async def test_an_encoding_assigned_after_the_chains_check_is_refused(
    chain: list[str],
    declared: str | None,
    *,
    is_async: bool,
) -> None:
    """A form Django would decode as Latin-1 is ``400`` wherever the encoding was assigned.

    A ``process_view`` listed after the boundary entry runs once the chain has judged the
    form, so the view judges the encoding again before it reads the operation. The CSRF
    check is enforced, so a chain that lists it has already parsed the form by then.
    """
    with _mounted(chain=chain):
        response = await _multipart_response(
            is_async=is_async,
            declared=declared,
            enforce_csrf=True,
        )
        _assert_response(response, accepted=False)


#: Django's ``DEFAULT_CHARSET`` beside the encoding a project middleware assigned.
_PROJECT_ENCODINGS = pytest.mark.parametrize(
    ("default_charset", "effective"),
    [
        pytest.param("utf-8", _UNCHANGED, id="default-utf8"),
        pytest.param("iso-8859-1", _UNCHANGED, id="default-latin1"),
        pytest.param("utf-8", "iso-8859-1", id="assigned-latin1"),
        pytest.param("iso-8859-1", "iso-8859-1", id="default-and-assigned-latin1"),
    ],
)


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    (
        "declared",
        "effective",
        "default_charset",
        "accepted",
    ),
    [
        pytest.param(None, _UNCHANGED, "utf-8", True, id="nothing-else"),
        pytest.param(None, _UNCHANGED, "iso-8859-1", False, id="default-latin1"),
        pytest.param(None, "iso-8859-1", "utf-8", False, id="assigned-latin1"),
        pytest.param(None, "iso-8859-1", "iso-8859-1", False, id="both-latin1"),
        pytest.param("utf-8", _UNCHANGED, "utf-8", True, id="declared-utf8"),
        pytest.param("utf-8", _UNCHANGED, "iso-8859-1", True, id="declared-utf8-default-latin1"),
        pytest.param("utf-8", "iso-8859-1", "utf-8", False, id="declared-utf8-assigned-latin1"),
        pytest.param("utf-8", "iso-8859-1", "iso-8859-1", False, id="declared-utf8-both-latin1"),
        pytest.param("iso-8859-1", _UNCHANGED, "utf-8", False, id="declared-latin1"),
        pytest.param("iso-8859-1", "utf-8", "utf-8", False, id="declared-latin1-assigned-utf8"),
    ],
)
async def test_a_form_is_served_only_when_declared_and_decoded_as_utf8(
    declared: str | None,
    effective: object,
    default_charset: str,
    *,
    accepted: bool,
    is_async: bool,
) -> None:
    """A form meets both requirements: its declaration, and the codec Django decodes it with.

    A declared UTF-8 outranks a Latin-1 ``DEFAULT_CHARSET``, because Django decodes with it,
    and nothing outranks an assigned encoding. The document is ASCII: the test client
    transcodes its payload to ``DEFAULT_CHARSET``.
    """
    with _mounted(effective, default_charset=default_charset):
        response = await _multipart_response(is_async=is_async, declared=declared, value="plain")
        _assert_response(response, accepted=accepted, value="plain")


#: Every method and body type Django decodes no form field of for this endpoint, with the
#: status it gets once its declaration passes.
_OTHER_BODIES = {
    ("POST", "application/json"): 200,
    ("POST", "application/x-www-form-urlencoded"): 400,
    ("PUT", "application/json"): 405,
    ("PUT", "application/x-www-form-urlencoded"): 405,
    ("PUT", _FORM_TYPE): 405,
}
_ASCII_DOCUMENT = b'{"query": "{ echo(value: \\"plain\\") }"}'


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("declared", [None, "utf-8"], ids=["undeclared", "declared-utf8"])
@_PROJECT_ENCODINGS
@pytest.mark.parametrize(
    ("method", "content_type", "status"),
    [(*body, status) for body, status in _OTHER_BODIES.items()],
)
async def test_only_a_form_answers_for_the_projects_own_encoding(
    method: str,
    content_type: str,
    status: int,
    default_charset: str,
    effective: object,
    declared: str | None,
    *,
    is_async: bool,
) -> None:
    """Every other body is decoded as UTF-8 by the view, so the project's encoding is no matter.

    A multipart type on a method Django parses no form for is one of them. The bodies this
    endpoint does not serve get upstream's own refusal.
    """
    with _mounted(effective, default_charset=default_charset):
        response = await _response(
            is_async=is_async,
            body=_ASCII_DOCUMENT,
            content_type=_declaring(content_type, declared),
            method=method,
        )
    assert response.status_code == status
    assert response.content != _REFUSAL


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@_PROJECT_ENCODINGS
@pytest.mark.parametrize(("method", "content_type"), list(_OTHER_BODIES))
async def test_every_other_body_is_refused_for_a_latin1_declaration(
    method: str,
    content_type: str,
    default_charset: str,
    effective: object,
    *,
    is_async: bool,
) -> None:
    """A declared codec the endpoint does not use is ``400``, on a method it does not serve too."""
    with _mounted(effective, default_charset=default_charset):
        response = await _response(
            is_async=is_async,
            body=_ASCII_DOCUMENT,
            content_type=_declaring(content_type, "iso-8859-1"),
            method=method,
        )
    assert response.status_code == 400
    assert response.content == _REFUSAL


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("content_type", "escaped", "expected"),
    [
        pytest.param("", "%C3%A9", "\u00e9", id="undeclared-utf8"),
        pytest.param("text/plain; charset=iso-8859-1", "%C3%A9", "\u00c3\u00a9", id="latin1"),
        pytest.param("", "%FF", "\ufffd", id="undecodable-escape"),
    ],
)
def test_get_variables_reach_the_schema_as_django_decoded_the_query_string(
    content_type: str,
    escaped: str,
    expected: str,
    *,
    is_async: bool,
) -> None:
    """A WSGI GET's declared charset picks the codec and an undecodable escape becomes U+FFFD."""
    query = "query%20Echo(%24value%3A%20String!)%20%7B%20echo(value%3A%20%24value)%20%7D"
    variables = f"%7B%22value%22%3A%22{escaped}%22%7D"
    url = f"/graphql-codec/{'async' if is_async else 'sync'}/?query={query}&variables={variables}"
    with _mounted():
        response = Client().get(url, CONTENT_TYPE=content_type)
    assert response.status_code == 200
    assert json.loads(response.content) == {"data": {"echo": expected}}

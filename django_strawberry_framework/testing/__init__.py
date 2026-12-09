"""Consumer test utilities for GraphQL clients, connection wrapping, and Relay GlobalID helpers.

Public testing API
------------------

- :class:`TestClient` / :class:`AsyncTestClient` - live ``/graphql/`` HTTP
  test clients for consumer test suites: thin wrappers over
  ``django.test.Client`` / ``django.test.AsyncClient`` posting GraphQL
  operations (JSON, or multipart when ``files=`` is provided) and returning
  the typed :class:`Response`. Endpoint from
  ``DJANGO_STRAWBERRY_FRAMEWORK["TESTING_ENDPOINT"]`` (default
  ``"/graphql/"``), overridable per instance (``path=``) and per call
  (``url=``).
- :class:`Response` - the typed result (``errors`` / ``data`` /
  ``extensions``, subclassing ``strawberry.test.client.Response``) carrying
  the raw ``django.http.HttpResponse`` as ``response``.
- :class:`GraphQLTestMixin` / :class:`GraphQLTestCase` /
  :class:`GraphQLTransactionTestCase` - the graphene-django-shaped unittest
  family: ``self.query(...)`` through the test case's own ``self.client``,
  plus the ``assertResponseNoErrors`` / ``assertResponseHasErrors`` helpers.
- :func:`safe_wrap_connection_method` - installs a connection-method wrapper
  unless Django's ``_DatabaseFailure`` guard holds the slot (Django Trac
  #37064); the caller restores what it wrapped.
- :func:`global_id_for` / :func:`decode_global_id` - Relay GlobalID mint and
  decode helpers, imported from :mod:`django_strawberry_framework.testing.relay`
  (not re-exported here); that module states their contract.
"""

from django_strawberry_framework.testing._wrap import safe_wrap_connection_method
from django_strawberry_framework.testing.client import (
    AsyncTestClient,
    GraphQLTestCase,
    GraphQLTestMixin,
    GraphQLTransactionTestCase,
    Response,
    TestClient,
)

__all__ = [
    "AsyncTestClient",
    "GraphQLTestCase",
    "GraphQLTestMixin",
    "GraphQLTransactionTestCase",
    "Response",
    "TestClient",
    "safe_wrap_connection_method",
]

"""Tests for package Django middleware integrations.

Toolbar-present GraphQL / panel / pass-through rows live in
``examples/fakeshop/test_query/test_debug_toolbar_api.py`` (fakeshop ships the
``debug_toolbar`` app, the package middleware, ``INTERNAL_IPS``, and
``debug_toolbar_urls()``). The docstring of ``test_debug_toolbar.py`` lists
what this package tests. ``GraphQLRequestBodyBoundaryMiddleware`` is tested in
``tests/test_views.py`` and the live transport modules of
``examples/fakeshop/test_query/``.
"""

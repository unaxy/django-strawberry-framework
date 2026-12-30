"""Django HTTP middleware integrations for django-strawberry-framework.

``debug_toolbar.DebugToolbarMiddleware`` extends django-debug-toolbar so that the panels on
the GraphiQL page follow the operations run there.
``request_body.GraphQLRequestBodyBoundaryMiddleware`` runs the package view's request-body
checks in the middleware chain, before the CSRF entry. ``MIDDLEWARE`` names each by its full
path, and each module's docstring says where in the list.

Importing this package loads neither module, so only a project that uses the toolbar
middleware needs django-debug-toolbar (spec-042 Decision 5).
"""

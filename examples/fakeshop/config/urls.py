"""Fakeshop routes for index, admin, auth, multipart GraphQL/CSRF, and debug-toolbar endpoints."""

from debug_toolbar.toolbar import debug_toolbar_urls
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import get_token
from django.urls import path
from django.utils.html import format_html
from django.views.decorators.csrf import ensure_csrf_cookie

from config.schema import schema
from django_strawberry_framework.views import DjangoGraphQLView


def index(request: HttpRequest) -> HttpResponse:
    """Landing page with links to the dev pages and one POST button per admin dev action."""
    page = format_html(
        """
        <h2>Fakeshop Dev Links</h2>
        <h3>Pages</h3>
        <ul>
            <li><a href="/graphql/">GraphiQL</a></li>
            <li><a href="/admin/">Admin</a></li>
            <li><a href="/login/">Login</a></li>
        </ul>
        <p>
            The buttons below need an admin user who may add and delete these rows:
            <a href="/admin/login/?next=/">log in</a> first.
        </p>
        <form method="post">
        <input type="hidden" name="csrfmiddlewaretoken" value="{}">
        <h3>Seed Data</h3>
        <p>
            <button formaction="/admin/products/item/?seed_data=5">Seed 5 per provider</button>
            <button formaction="/admin/products/item/?seed_data=50">Seed 50 per provider</button>
        </p>
        <h3>Delete Data</h3>
        <p>
            <button formaction="/admin/products/item/?delete_data=10">Delete first 10 items</button>
            <button formaction="/admin/products/item/?delete_data=all">Delete all items &amp; entries</button>
            <button formaction="/admin/products/item/?delete_data=everything">Wipe all tables</button>
        </p>
        <h3>Create Users</h3>
        <p>
            <button formaction="/admin/auth/user/?create_users=1">Create 1 set of test users</button>
            <button formaction="/admin/auth/user/?create_users=3">Create 3 sets of test users</button>
        </p>
        <h3>Delete Users</h3>
        <p>
            <button formaction="/admin/auth/user/?delete_users=5">Delete first 5 users</button>
            <button formaction="/admin/auth/user/?delete_users=all">Delete all non-superusers</button>
        </p>
        </form>
        """,
        get_token(request),
    )
    return HttpResponse(page)


urlpatterns = [
    path("", index, name="index"),
    path("admin/", admin.site.urls),
    # ``multipart_uploads_enabled=True`` lets the view accept GraphQL multipart
    # requests (off by default for security) so the spec-037 ``Upload`` scalar
    # can carry a real file in a live ``createMediaSpecimen`` mutation.
    #
    # ``ensure_csrf_cookie`` keeps CSRF protection ON while making the in-browser
    # GraphiQL IDE work without a prior login. Strawberry's ``GraphQLView`` is a normal
    # CSRF-protected Django view, so a browser POST is rejected ("CSRF cookie not set")
    # unless a ``csrftoken`` cookie exists. This decorator forces the GET that serves
    # GraphiQL to set that cookie; Strawberry's GraphiQL then reads it and sends it back
    # as the ``x-csrftoken`` header on every POST (see its ``graphiql.html``), so the
    # CsrfViewMiddleware check passes. The test suite never hit this (``django.test.Client``
    # doesn't enforce CSRF). Unlike ``csrf_exempt``, the endpoint stays CSRF-protected.
    #
    # The mount is the package's own ``DjangoGraphQLView`` rather than Strawberry's
    # (spec-046 Decision 6): it is the package-owned Django view
    # ``docs/README.md`` documents, and mounting it here is what makes the transport-boundary regressions
    # earnable over fakeshop's real ``/graphql/``.
    path(
        "graphql/",
        ensure_csrf_cookie(
            DjangoGraphQLView.as_view(
                schema=schema,
                graphql_ide="graphiql",
                multipart_uploads_enabled=True,
            ),
        ),
    ),
    path("login/", auth_views.LoginView.as_view(template_name="admin/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="/login/"), name="logout"),
]

# spec-042: django-debug-toolbar's panel-content routes (the ``djdt:`` namespace).
# REQUIRED whenever the toolbar middleware is active -- the stock postprocess
# reverses these routes on every processed response, so omitting them raises
# ``NoReverseMatch`` rather than a quiet panel-click 404.
urlpatterns += debug_toolbar_urls()

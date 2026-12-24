"""Fakeshop project URL tests for the index view and URL configuration."""

import re

import pytest
from apps.products.services import create_users
from django.contrib.auth.models import User
from django.test import Client

pytestmark = pytest.mark.usefixtures("reload_project_schemas")


@pytest.mark.django_db
def test_index_view_renders_dev_links() -> None:
    client = Client()
    response = client.get("/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Fakeshop Dev Links" in body
    assert "/graphql/" in body
    assert "/admin/" in body
    assert "seed_data" in body
    assert "delete_data" in body
    assert "create_users" in body
    assert "delete_users" in body


@pytest.mark.django_db
def test_index_view_buttons_post_each_admin_action() -> None:
    """Every admin action is a button of the page's one form, which submits by POST."""
    body = Client().get("/").content.decode()
    assert re.findall(r"<form[^>]*>", body) == ['<form method="post">']
    assert re.findall(r"<button[^>]*>", body) == [
        f'<button formaction="{action}">'
        for action in (
            "/admin/products/item/?seed_data=5",
            "/admin/products/item/?seed_data=50",
            "/admin/products/item/?delete_data=10",
            "/admin/products/item/?delete_data=all",
            "/admin/products/item/?delete_data=everything",
            "/admin/auth/user/?create_users=1",
            "/admin/auth/user/?create_users=3",
            "/admin/auth/user/?delete_users=5",
            "/admin/auth/user/?delete_users=all",
        )
    ]


@pytest.mark.django_db
def test_index_view_token_admits_an_admin_action() -> None:
    """The token in the page's form passes the CSRF check of the action it posts to."""
    create_users(1)
    User.objects.filter(username="staff_1").update(is_superuser=True)
    client = Client(enforce_csrf_checks=True)
    client.force_login(User.objects.get(username="staff_1"))
    body = client.get("/").content.decode()
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', body)
    assert token is not None
    response = client.post(
        "/admin/auth/user/?delete_users=all",
        {"csrfmiddlewaretoken": token[1]},
    )
    assert response.status_code == 302
    assert [user.username for user in User.objects.all()] == ["staff_1"]

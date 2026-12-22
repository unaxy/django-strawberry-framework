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
def test_index_view_buttons_post_the_admin_actions() -> None:
    create_users(1)
    superuser = User.objects.create_superuser("root")
    client = Client(enforce_csrf_checks=True)
    client.force_login(superuser)
    body = client.get("/").content.decode()
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', body)
    assert token is not None
    assert 'formaction="/admin/auth/user/?delete_users=all"' in body
    response = client.post(
        "/admin/auth/user/?delete_users=all",
        {"csrfmiddlewaretoken": token[1]},
    )
    assert response.status_code == 302
    assert list(User.objects.all()) == [superuser]

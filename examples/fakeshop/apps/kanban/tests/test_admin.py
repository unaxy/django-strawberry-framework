"""Kanban admin tests: the card form shows a card's status and never writes it."""

import re

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from schema_reload import reload_all_project_schemas

from apps.kanban import factories as kf
from apps.kanban import models
from apps.products.services import create_users


@pytest.fixture(scope="module", autouse=True)
def _reload_project_schemas() -> None:
    """Rebuild the project schema: every admin request imports it through ``config.urls``."""
    reload_all_project_schemas()


@pytest.fixture
def admin_client() -> Client:
    """A client signed in as a seeded superuser."""
    create_users(1)
    admin = User.objects.get(username="staff_1")
    admin.is_superuser = True
    admin.save(update_fields=["is_superuser"])
    client = Client()
    client.force_login(admin)
    return client


@pytest.mark.django_db
def test_the_card_form_saves_a_card_without_moving_it(admin_client: Client) -> None:
    """A posted status is ignored, so no move skips ``services.set_card_status``."""
    card = kf.make_card(status=kf.make_status("todo"))
    wip = kf.make_status("wip")
    url = reverse("admin:kanban_card_change", args=[card.pk])
    page = admin_client.get(url)
    assert page.status_code == 200
    html = page.content.decode()
    assert 'name="status"' not in html
    # Every inline posts its management form, here with no row.
    data = dict.fromkeys(re.findall(r'name="([\w-]+-(?:TOTAL|INITIAL)_FORMS)"', html), "0")
    data |= {
        "title": "Renamed card",
        "number": str(card.number),
        "status": str(wip.pk),
        "target_version": str(card.target_version_id),
        "priority": str(card.priority.pk),
        "relative_size": str(card.relative_size.pk),
    }

    response = admin_client.post(url, data)

    assert response.status_code == 302, response.content
    card.refresh_from_db()
    assert (card.title, card.status.key) == ("Renamed card", "todo")
    assert not models.CardTransition.objects.filter(card=card).exists()


@pytest.mark.django_db
def test_the_add_form_still_picks_a_new_cards_status(admin_client: Client) -> None:
    """A card may be created in any status, so the add form keeps the field."""
    page = admin_client.get(reverse("admin:kanban_card_add"))
    assert 'name="status"' in page.content.decode()

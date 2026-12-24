"""Products admin tests for the seed and delete actions on the user and item changelists."""

from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import Permission, User
from django.contrib.messages import constants, get_messages
from django.test import Client
from schema_reload import reload_all_project_schemas

from apps.products.models import Category, Entry, Item, Property
from apps.products.services import (
    VIEW_PERMISSIONS,
    create_users,
    delete_data,
    seed_data,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def _reload_project_schemas() -> None:
    """Rebuild the project schema: every admin request imports it through ``config.urls``."""
    reload_all_project_schemas()


def _admin_client() -> Client:
    """Authenticate a service-seeded staff user for the example's admin actions."""
    create_users(1)
    admin = User.objects.get(username="staff_1")
    admin.is_superuser = True
    admin.save(update_fields=["is_superuser"])
    client = Client()
    client.force_login(admin)
    return client


def _rows() -> list[list[int]]:
    """Every stored user and catalog key, by model."""
    return [
        sorted(model.objects.values_list("pk", flat=True))
        for model in (
            User,
            Category,
            Property,
            Item,
            Entry,
        )
    ]


def _messages(response: "_MonkeyPatchedWSGIResponse") -> list[tuple[int, str]]:
    """The level and text of each message the action left for the user."""
    return [
        (message.level, str(message.message)) for message in get_messages(response.wsgi_request)
    ]


# ---------------------------------------------------------------------------
# UserAdmin: create_users / delete_users actions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_user_admin_changelist_no_query_params() -> None:
    create_users(1)
    admin_client = _admin_client()
    response = admin_client.get("/admin/auth/user/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_admin_create_users_success() -> None:
    create_users(1)
    admin_client = _admin_client()
    before = {user.username for user in User.objects.all()}
    response = admin_client.post("/admin/auth/user/?create_users=2")
    assert response.status_code == 302
    expected_new = {username.rsplit("_", 1)[0] + "_2" for username in before}
    assert set(User.objects.values_list("username", flat=True)) == before | expected_new


@pytest.mark.django_db
def test_user_admin_create_users_zero_does_not_create() -> None:
    create_users(1)
    admin_client = _admin_client()
    before = set(User.objects.values_list("pk", flat=True))
    response = admin_client.post("/admin/auth/user/?create_users=0")
    assert response.status_code == 302
    assert set(User.objects.values_list("pk", flat=True)) == before


@pytest.mark.django_db
def test_user_admin_delete_users_int_mode_success() -> None:
    create_users(1)  # 6 non-superusers
    admin_client = _admin_client()
    before = set(User.objects.order_by("pk").values_list("pk", flat=True))
    removed = set(
        User.objects.filter(is_superuser=False).order_by("pk").values_list("pk", flat=True)[:3],
    )
    response = admin_client.post("/admin/auth/user/?delete_users=3")
    assert response.status_code == 302
    assert set(User.objects.values_list("pk", flat=True)) == before - removed


@pytest.mark.django_db
def test_user_admin_delete_users_no_data_warns() -> None:
    """With only the superuser left, the action deletes nobody and says so as a warning."""
    create_users(1)
    admin_client = _admin_client()
    User.objects.filter(is_superuser=False).delete()
    before = _rows()
    response = admin_client.post("/admin/auth/user/?delete_users=5")
    assert response.status_code == 302
    assert _messages(response) == [(constants.WARNING, "Nothing to delete.")]
    assert _rows() == before


# ---------------------------------------------------------------------------
# ItemAdmin: seed_data / delete_data actions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_item_admin_changelist_no_query_params() -> None:
    create_users(1)
    admin_client = _admin_client()
    response = admin_client.get("/admin/products/item/")
    assert response.status_code == 200


def _catalog() -> list[list[object]]:
    """The stored catalog by the names seeding fixes: item names and entry values are random."""
    return [
        sorted(Category.objects.values_list("name", "is_private")),
        sorted(Property.objects.values_list("category__name", "name", "is_private")),
        sorted(Item.objects.values_list("category__name", "is_private")),
        sorted(Entry.objects.values_list("item__category__name", "property__name", "is_private")),
    ]


@pytest.mark.django_db
def test_item_admin_seed_data_success() -> None:
    """``seed_data=1`` fills an empty catalog as the service does; the message counts the rows."""
    counts = seed_data(1)
    seeded = _catalog()
    delete_data("everything")
    admin_client = _admin_client()
    response = admin_client.post("/admin/products/item/?seed_data=1")
    assert response.status_code == 302
    created = (
        f"Created {counts['categories']} categories, {counts['properties']} properties, "
        f"{counts['items']} items, {counts['entries']} entries."
    )
    assert _messages(response) == [(constants.SUCCESS, created)]
    assert _catalog() == seeded


@pytest.mark.django_db
def test_item_admin_seed_data_zero_does_not_create() -> None:
    create_users(1)
    admin_client = _admin_client()
    response = admin_client.post("/admin/products/item/?seed_data=0")
    assert response.status_code == 302
    assert Category.objects.count() == 0


@pytest.mark.django_db
def test_item_admin_delete_data_int_mode() -> None:
    seed_data(2)
    admin_client = _admin_client()
    before = set(Item.objects.values_list("pk", flat=True))
    removed = set(Item.objects.order_by("pk").values_list("pk", flat=True)[:3])
    response = admin_client.post("/admin/products/item/?delete_data=3")
    assert response.status_code == 302
    assert set(Item.objects.values_list("pk", flat=True)) == before - removed


@pytest.mark.django_db
def test_item_admin_delete_data_all_mode() -> None:
    """``all`` deletes every item and entry; users, categories and properties stay."""
    seed_data(1)
    admin_client = _admin_client()
    users, categories, properties, _items, _entries = _rows()
    response = admin_client.post("/admin/products/item/?delete_data=all")
    assert response.status_code == 302
    assert _rows() == [
        users,
        categories,
        properties,
        [],
        [],
    ]


@pytest.mark.django_db
def test_item_admin_delete_data_everything_mode() -> None:
    """``everything`` empties all four catalog tables; users stay."""
    seed_data(1)
    admin_client = _admin_client()
    users = _rows()[0]
    response = admin_client.post("/admin/products/item/?delete_data=everything")
    assert response.status_code == 302
    assert _rows() == [
        users,
        [],
        [],
        [],
        [],
    ]


@pytest.mark.django_db
def test_item_admin_delete_data_nothing_to_delete() -> None:
    create_users(1)
    admin_client = _admin_client()
    response = admin_client.post("/admin/products/item/?delete_data=5")
    assert response.status_code == 302
    assert Item.objects.count() == 0


# ---------------------------------------------------------------------------
# Both admins: an unparsable value is reported, not acted on
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "error"),
    [
        (
            "/admin/auth/user/?create_users=abc",
            "Invalid value for create_users. Must be an integer.",
        ),
        (
            "/admin/auth/user/?delete_users=garbage",
            'Invalid value for delete_users. Use an integer or "all".',
        ),
        (
            "/admin/products/item/?seed_data=abc",
            "Invalid value for seed_data. Must be an integer.",
        ),
        (
            "/admin/products/item/?delete_data=garbage",
            'Invalid value for delete_data. Use an integer, "all", or "everything".',
        ),
    ],
    ids=[
        "user_admin_create_users",
        "user_admin_delete_users",
        "item_admin_seed_data",
        "item_admin_delete_data",
    ],
)
def test_admin_invalid(url: str, error: str) -> None:
    """An unparsable value is answered with one error message and changes no row."""
    seed_data(1)
    admin_client = _admin_client()
    before = _rows()
    response = admin_client.post(url)
    assert response.status_code == 302
    assert _messages(response) == [(constants.ERROR, error)]
    assert _rows() == before


# ---------------------------------------------------------------------------
# Both admins: an action runs on POST alone, for a user holding its permissions
# ---------------------------------------------------------------------------

CATALOG = (
    "category",
    "property",
    "item",
    "entry",
)
ACTIONS = {
    "/admin/auth/user/?create_users=2": ["add_user"],
    "/admin/auth/user/?delete_users=all": ["delete_user"],
    "/admin/products/item/?seed_data=2": [f"add_{model}" for model in CATALOG],
    "/admin/products/item/?delete_data=everything": [f"delete_{model}" for model in CATALOG],
}


def _staff_client(codenames: list[str]) -> Client:
    """Log in the seeded non-superuser staff user holding exactly these permissions."""
    staff = User.objects.get(username="staff_1")
    staff.user_permissions.set(Permission.objects.filter(codename__in=codenames))
    client = Client()
    client.force_login(staff)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("url", ACTIONS)
def test_admin_action_get_changes_nothing(url: str) -> None:
    seed_data(1)
    admin_client = _admin_client()
    before = _rows()
    assert admin_client.get(url).status_code == 405
    assert _rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("url", ACTIONS)
def test_admin_action_refuses_staff_without_permission(url: str) -> None:
    seed_data(1)
    create_users(1)
    client = _staff_client([])
    before = _rows()
    assert client.post(url).status_code == 403
    assert _rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "missing"),
    [(url, codename) for url, needed in ACTIONS.items() for codename in needed],
)
def test_admin_action_needs_each_permission(url: str, missing: str) -> None:
    seed_data(1)
    create_users(1)
    held = Permission.objects.exclude(codename=missing).values_list("codename", flat=True)
    client = _staff_client(list(held))
    before = _rows()
    assert client.post(url).status_code == 403
    assert _rows() == before


def _run_as_permitted_staff(url: str) -> tuple[list[list[int]], list[list[int]]]:
    """Run ``url``'s action as staff holding just its permissions: ``_rows()`` before and after."""
    seed_data(1)
    create_users(1)
    client = _staff_client(ACTIONS[url])
    before = _rows()
    assert client.post(url).status_code == 302
    return before, _rows()


@pytest.mark.django_db
def test_create_users_runs_for_staff_who_may_add_users() -> None:
    before, after = _run_as_permitted_staff("/admin/auth/user/?create_users=2")
    assert sorted(User.objects.values_list("username", flat=True)) == sorted(
        f"{role}_{number}" for role in ("staff", "regular", *VIEW_PERMISSIONS) for number in (1, 2)
    )
    assert after[1:] == before[1:]


@pytest.mark.django_db
def test_delete_users_runs_for_staff_who_may_delete_users() -> None:
    before, after = _run_as_permitted_staff("/admin/auth/user/?delete_users=all")
    assert after == [[], *before[1:]]


@pytest.mark.django_db
def test_seed_data_runs_for_staff_who_may_add_the_catalog() -> None:
    before, after = _run_as_permitted_staff("/admin/products/item/?seed_data=2")
    users, categories, properties, items, _entries = before
    assert after[:3] == [users, categories, properties]
    assert after[3][: len(items)] == items
    assert sorted(Item.objects.values_list("category", flat=True)) == sorted(categories * 2)
    assert sorted(Entry.objects.values_list("item", "property")) == sorted(
        Item.objects.values_list("pk", "category__properties"),
    )


@pytest.mark.django_db
def test_delete_data_runs_for_staff_who_may_delete_the_catalog() -> None:
    before, after = _run_as_permitted_staff("/admin/products/item/?delete_data=everything")
    assert after == [
        before[0],
        [],
        [],
        [],
        [],
    ]

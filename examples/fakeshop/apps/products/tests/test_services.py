"""Products service tests for Faker discovery, catalog lifecycle, and user lifecycle."""

import importlib
import inspect
from collections.abc import Callable, Iterator
from types import ModuleType
from unittest.mock import patch

import faker.providers.bank as bank_module
import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from faker import Faker
from graphql_client import read_attr

from apps.products import services
from apps.products.models import Category, Entry, Item, Property


@pytest.fixture(autouse=True)
def _clear_seed_provider_cache() -> Iterator[None]:
    """Keep seed-provider cache tests independent while preserving within-test reuse."""
    services._seed_provider_methods.cache_clear()
    yield
    services._seed_provider_methods.cache_clear()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_is_safe_generator_returns_true_for_scalar() -> None:
    fake = Faker()
    # ``name`` returns a str - must be accepted.
    assert services._is_safe_generator(fake, "name") is True


def test_is_safe_generator_returns_false_when_method_raises() -> None:
    fake = Faker()
    # A method name that doesn't exist will raise on attribute access - also a "False" path.
    assert services._is_safe_generator(fake, "no_such_method_xyz_123") is False


def test_is_safe_generator_returns_false_for_non_scalar() -> None:
    fake = Faker()
    # ``profile()`` returns a dict - non-scalar - must be rejected.
    assert services._is_safe_generator(fake, "profile") is False


def test_fake_value_returns_string() -> None:
    fake = Faker()
    out = services._fake_value(fake, "name")
    assert isinstance(out, str)
    assert out  # non-empty


def test_discover_providers_returns_dict_of_methods() -> None:
    """Smoke: discover_providers exercises all branches of the introspection loop."""
    fake = Faker()
    providers = services.discover_providers(fake)
    # Faker ships with at least a handful of providers; assert structure not exact counts.
    assert isinstance(providers, dict)
    assert len(providers) > 0
    # Locale sub-packages are filtered, and every provider kept names its string methods.
    assert {type(short_name) for short_name in providers} == {str}
    assert {type(methods) for methods in providers.values()} == {list}
    assert {type(method) for methods in providers.values() for method in methods} == {str}
    malformed = {
        short_name: methods
        for short_name, methods in providers.items()
        if "." in short_name or not methods
    }
    assert malformed == {}


def test_discover_providers_handles_module_without_provider_class() -> None:
    """If a sub-module lacks ``Provider``, discover_providers must skip it gracefully."""
    fake = Faker()

    # Use a real provider but stub away its ``Provider`` attribute mid-discovery to hit the branch.

    original = bank_module.Provider
    try:
        del bank_module.Provider
        result = services.discover_providers(fake)
        assert "bank" not in result  # skipped because Provider is gone
    finally:
        bank_module.Provider = original


def test_discover_providers_handles_import_error() -> None:
    """If importing a provider sub-package raises ImportError, discover_providers continues."""
    fake = Faker()
    real_import: Callable[[str, str | None], ModuleType] = importlib.import_module

    def boom_import(name: str, package: str | None = None) -> ModuleType:
        if name == "faker.providers.bank":
            raise ImportError("synthetic")
        return real_import(name, package)

    with patch.object(importlib, "import_module", side_effect=boom_import):
        result = services.discover_providers(fake)
    assert "bank" not in result


def test_discover_providers_handles_unsignaturable_method() -> None:
    """When ``inspect.signature`` raises, discover_providers continues."""
    fake = Faker()
    real_signature: Callable[..., inspect.Signature] = inspect.signature

    def boom_signature(
        obj: Callable[..., object],
        *args: object,
        **kwargs: object,
    ) -> inspect.Signature:
        # Trigger only on an arbitrary callable so the rest still runs.
        if getattr(obj, "__name__", "") == "name":
            raise ValueError("synthetic")
        return real_signature(obj, *args, **kwargs)

    with patch.object(inspect, "signature", side_effect=boom_signature):
        result = services.discover_providers(fake)
    # The "person" provider's ``name`` method should now be excluded.
    assert "name" not in result.get("person", [])


# ---------------------------------------------------------------------------
# seed_data
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_data_creates_expected_counts() -> None:
    result = services.seed_data(1)
    assert result["categories"] == Category.objects.count()
    assert result["properties"] == Property.objects.count()
    assert result["items"] == Item.objects.count()
    assert result["entries"] == Entry.objects.count()
    # Total tracks the formula: rows = categories + properties + (categories * X) + (properties * X)
    assert Item.objects.count() == Category.objects.count()  # X=1, so one item per category
    assert Entry.objects.count() == Property.objects.count()  # one entry per property


@pytest.mark.django_db
def test_seed_data_idempotent_on_categories_and_properties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second seed at the same X creates 0 new categories/properties (and only fills item shortfall).

    Pin a minimal provider shape and prove repeated seed calls discover it only once.
    """
    discovery_calls = 0

    def discover_once(_fake: Faker) -> dict[str, list[str]]:
        nonlocal discovery_calls
        discovery_calls += 1
        return {"person": ["name"]}

    monkeypatch.setattr(services, "discover_providers", discover_once)

    services.seed_data(1)
    second = services.seed_data(1)
    assert discovery_calls == 1
    assert second["categories"] == 0
    assert second["properties"] == 0
    assert second["items"] == 0
    assert second["entries"] == 0


@pytest.mark.django_db
def test_seed_data_creates_only_shortfall_when_x_grows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bumping X from 1 to 2 should create exactly one extra item per provider.

    Pin a minimal provider shape so this test isolates shortfall behavior.
    """

    def discover_person_name(_fake: Faker) -> dict[str, list[str]]:
        return {"person": ["name"]}

    monkeypatch.setattr(services, "discover_providers", discover_person_name)

    services.seed_data(1)
    cat_count = Category.objects.count()
    total_props = Property.objects.count()
    second = services.seed_data(2)
    assert second["items"] == cat_count  # one new item per category
    # Each new item gets one entry per property in its category
    assert second["entries"] == total_props


# ---------------------------------------------------------------------------
# delete_data
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_delete_data_int_mode_deletes_first_n_items() -> None:
    services.seed_data(2)
    items_before = Item.objects.count()
    entries_before = Entry.objects.count()

    result = services.delete_data(3)

    assert result["items"] == 3
    assert Item.objects.count() == items_before - 3
    assert result["entries"] > 0
    assert Entry.objects.count() == entries_before - result["entries"]
    # Categories and properties untouched
    assert result["categories"] == 0
    assert result["properties"] == 0


@pytest.mark.django_db
def test_delete_data_int_mode_no_data_returns_zeros() -> None:
    """When no items exist, the int-mode branch short-circuits before any deletes."""
    result = services.delete_data(5)
    assert result == {
        "categories": 0,
        "properties": 0,
        "items": 0,
        "entries": 0,
    }


@pytest.mark.django_db
def test_delete_data_all_mode_clears_items_and_entries() -> None:
    services.seed_data(1)
    cat_count = Category.objects.count()
    prop_count = Property.objects.count()

    result = services.delete_data("all")

    assert result["items"] > 0
    assert result["entries"] > 0
    assert Item.objects.count() == 0
    assert Entry.objects.count() == 0
    # Categories and properties survive
    assert Category.objects.count() == cat_count
    assert Property.objects.count() == prop_count


@pytest.mark.django_db
def test_delete_data_everything_mode_wipes_all_tables() -> None:
    services.seed_data(1)
    result = services.delete_data("everything")
    assert result["categories"] > 0
    assert result["properties"] > 0
    assert result["items"] > 0
    assert result["entries"] > 0
    assert Category.objects.count() == 0
    assert Property.objects.count() == 0
    assert Item.objects.count() == 0
    assert Entry.objects.count() == 0


# ---------------------------------------------------------------------------
# create_users / delete_users
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_users_creates_six_users_per_unit() -> None:
    """One unit = staff + regular + 4 per-permission users = 6 users."""
    result = services.create_users(1)
    assert result["users"] == 6
    assert User.objects.count() == 6
    # Verify each per-permission user has exactly the matching permission
    expected = {f"{codename}_1": {codename} for codename in services.VIEW_PERMISSIONS}
    actual = {
        user.username: set(user.user_permissions.values_list("codename", flat=True))
        for user in User.objects.filter(username__in=expected)
    }
    assert actual == expected
    assert not User.objects.filter(username__in=expected, is_staff=True).exists()
    # Staff and regular users exist
    assert User.objects.filter(username="staff_1", is_staff=True).count() == 1
    assert User.objects.filter(username="regular_1", is_staff=False).count() == 1


@pytest.mark.django_db
def test_create_users_is_idempotent() -> None:
    services.create_users(1)
    second = services.create_users(1)
    assert second["users"] == 0
    assert User.objects.count() == 6


@pytest.mark.django_db
def test_delete_users_int_mode_deletes_first_n_non_superusers() -> None:
    services.create_users(2)
    User.objects.filter(username="staff_1").update(username="boss", is_superuser=True)
    pre = User.objects.count()
    result = services.delete_users(3)
    assert result["users"] == 3
    assert User.objects.count() == pre - 3
    # Superuser preserved
    assert User.objects.filter(username="boss").exists()


@pytest.mark.django_db
def test_delete_users_int_mode_no_data_returns_zero() -> None:
    result = services.delete_users(5)
    assert result == {"users": 0}


@pytest.mark.django_db
def test_delete_users_all_mode_wipes_non_superusers() -> None:
    services.create_users(1)
    User.objects.filter(username="staff_1").update(username="boss", is_superuser=True)
    removable = User.objects.filter(is_superuser=False).count()
    result = services.delete_users("all")
    assert result["users"] == removable
    assert User.objects.filter(is_superuser=True).count() == 1
    assert User.objects.filter(is_superuser=False).count() == 0


# ---------------------------------------------------------------------------
# seed_cascade_split
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_cascade_split_builds_the_fixed_privacy_split() -> None:
    """Only the two categories differ in privacy; each entry's hops land as documented.

    The cascade live tests read meaning off this shape: the private category is the
    only private row, the control chain sits wholly under the public category, and
    each mixed-edge entry crosses into the private category through exactly one hop.
    """
    rows = services.seed_cascade_split()

    assert Category.objects.count() == 2
    assert Property.objects.count() == 2
    assert Item.objects.count() == 2
    assert Entry.objects.count() == 4
    assert list(Category.objects.filter(is_private=True)) == [rows["private_cat"]]
    assert not Property.objects.filter(is_private=True).exists()
    assert not Item.objects.filter(is_private=True).exists()
    assert not Entry.objects.filter(is_private=True).exists()

    private_cat = rows["private_cat"]
    public_cat = rows["public_cat"]
    assert rows["priv_prop"].category == private_cat
    assert rows["pub_prop"].category == public_cat
    assert rows["item_under_private"].category == private_cat
    assert rows["item_under_public"].category == public_cat

    hops = {
        name: (entry.item.category, entry.property.category)
        for name, entry in rows.items()
        if isinstance(entry, Entry)
    }
    assert hops == {
        "entry_under_private": (private_cat, private_cat),
        "entry_under_public": (public_cat, public_cat),
        "entry_via_private_item": (private_cat, public_cat),
        "entry_via_private_property": (public_cat, private_cat),
    }
    stored = {
        entry.value.removeprefix("zzz_"): (entry.item.category, entry.property.category)
        for entry in Entry.objects.select_related("item__category", "property__category")
    }
    assert stored == hops


# ---------------------------------------------------------------------------
# Named fixture helpers
# ---------------------------------------------------------------------------


def _named_fixture_helpers() -> dict[str, Callable[..., object]]:
    """Discover the named fixture helpers by shape, never from a written list.

    A hand-kept roster would be a second definition of the family and would drift
    the first time someone adds a helper without remembering this file, which is
    the drift the gate below exists to catch. The family's shape is public,
    ``seed_``-prefixed, and callable with no arguments (``seed_data`` takes a
    required ``count`` and is a catalog seeder, not a fixture).
    """
    found: dict[str, Callable[..., object]] = {}
    for name in dir(services):
        if not name.startswith("seed_"):
            continue
        helper = read_attr(services, name)
        if not callable(helper):
            continue
        parameters = inspect.signature(helper).parameters.values()
        if all(
            read_attr(parameter, "default") is not inspect.Parameter.empty
            for parameter in parameters
        ):
            found[name] = helper
    return found


@pytest.mark.django_db
def test_every_named_fixture_helper_seeds_into_one_database() -> None:
    """No two fixture helpers claim the same ``Category`` name.

    ``Category.name`` is unique across the whole table, so a category name belongs
    to the module rather than to the helper that writes it. A test calling two
    helpers together dies at seed time on a name they share, and the failure
    arrives as an ``IntegrityError`` raised inside a helper the test was only using
    as a control. Calling every helper against one database moves that collision
    here, where the helper that introduced it is still named.

    The trailing count is the can't-be-vacuous half: every helper seeds at least
    one category, so a discovery predicate that matched nothing, or helpers that
    quietly stopped writing, fails instead of passing on an empty loop.
    """
    helpers = _named_fixture_helpers()
    assert services.seed_cascade_split in helpers.values(), sorted(helpers)

    failures: dict[str, str] = {}
    for name, helper in sorted(helpers.items()):
        before_count = Category.objects.count()
        try:
            with transaction.atomic():
                helper()
        except IntegrityError:
            failures[name] = "reuses a name an earlier helper seeded"
            continue
        if Category.objects.count() - before_count < 1:
            failures[name] = "did not create a Category in the database"
    assert failures == {}

    seeded = Category.objects.filter(name__startswith="zzz_").count()
    assert seeded >= len(helpers), (seeded, sorted(helpers))

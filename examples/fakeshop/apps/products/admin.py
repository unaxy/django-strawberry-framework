"""Admin registrations and shortcuts for inspecting, seeding, and deleting catalog data and test users."""

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.decorators import permission_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST
from typing_extensions import override

from apps.products.models import Category, Entry, Item, Property
from apps.products.services import create_users, delete_data, delete_users, seed_data

User = get_user_model()

# The permissions the catalog-wide actions on ``ItemAdmin`` need.
CATALOG_MODELS = (
    "category",
    "property",
    "item",
    "entry",
)
CATALOG_ADD = [f"products.add_{model}" for model in CATALOG_MODELS]
CATALOG_DELETE = [f"products.delete_{model}" for model in CATALOG_MODELS]


# --- Custom UserAdmin with create_users / delete_users actions ---
admin.site.unregister(User)


@admin.register(User)
class UserAdmin(BaseUserAdmin[AbstractBaseUser]):
    """The stock user admin, plus changelist actions that seed and delete test users.

    A POST to ``?create_users=N`` seeds ``N`` sets of users and needs the add permission; a
    POST to ``?delete_users=N`` (or ``all``) deletes users and needs the delete permission.
    """

    list_display = (
        "id",
        "username",
        "first_name",
        "last_name",
        "is_staff",
        "is_superuser",
    )
    list_display_links = ("id", "username")
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_active",
        "user_permissions",
    )

    @override
    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, object] | None = None,
    ) -> HttpResponse:
        if "create_users" in request.GET:
            return self.create_users_view(request)
        if "delete_users" in request.GET:
            return self.delete_users_view(request)
        return super().changelist_view(request, extra_context=extra_context)

    @method_decorator(require_POST)
    @method_decorator(permission_required("auth.add_user", raise_exception=True))
    def create_users_view(self, request: HttpRequest) -> HttpResponse:
        """Seed the requested number of test user sets."""
        try:
            result = create_users(int(request.GET["create_users"]))
            self.message_user(
                request,
                f"Created {result['users']} test users.",
                messages.SUCCESS,
            )
        except ValueError:
            self.message_user(
                request,
                "Invalid value for create_users. Must be an integer.",
                messages.ERROR,
            )
        return redirect(request.path)

    @method_decorator(require_POST)
    @method_decorator(permission_required("auth.delete_user", raise_exception=True))
    def delete_users_view(self, request: HttpRequest) -> HttpResponse:
        """Delete the requested non-superusers."""
        try:
            result = delete_users(request.GET["delete_users"])
            self.message_user(
                request,
                f"Deleted {result['users']} users." if result["users"] else "Nothing to delete.",
                messages.SUCCESS if result["users"] else messages.WARNING,
            )
        except ValueError:
            self.message_user(
                request,
                'Invalid value for delete_users. Use an integer or "all".',
                messages.ERROR,
            )
        return redirect(request.path)


class ItemInline(admin.TabularInline[Item, Category]):
    """A category's items, editable inline on the category page."""

    model = Item
    extra = 0
    show_change_link = True


class PropertyInline(admin.TabularInline[Property, Category]):
    """A category's properties, editable inline on the category page."""

    model = Property
    extra = 0
    show_change_link = True


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin[Category]):
    """Administers categories with their properties and items inline."""

    list_display = (
        "name",
        "description",
        "created_date",
        "updated_date",
    )
    search_fields = ("name", "description")
    inlines = [PropertyInline, ItemInline]


class EntryInline(admin.TabularInline[Entry, Item]):
    """An item's property values, editable inline on the item page."""

    model = Entry
    extra = 1
    autocomplete_fields = ["property"]


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin[Item]):
    """Administers items with entries inline, plus actions that seed and delete the catalog.

    A POST to ``?seed_data=N`` needs the add permission on all four catalog models; a POST to
    ``?delete_data=N`` (or ``all``, or ``everything``) needs the delete permission on them.
    """

    list_display = (
        "name",
        "description",
        "category",
        "created_date",
        "updated_date",
    )
    list_filter = ("category", "created_date")
    search_fields = ("name", "description")
    inlines = [EntryInline]
    autocomplete_fields = ["category"]

    @override
    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, object] | None = None,
    ) -> HttpResponse:
        if "seed_data" in request.GET:
            return self.seed_data_view(request)
        if "delete_data" in request.GET:
            return self.delete_data_view(request)
        return super().changelist_view(request, extra_context=extra_context)

    @method_decorator(require_POST)
    @method_decorator(permission_required(CATALOG_ADD, raise_exception=True))
    def seed_data_view(self, request: HttpRequest) -> HttpResponse:
        """Seed the catalog up to the requested number of items per provider."""
        try:
            count = int(request.GET["seed_data"])
            if count > 0:
                result = seed_data(count)
                self.message_user(
                    request,
                    f"Created {result['categories']} categories, "
                    f"{result['properties']} properties, "
                    f"{result['items']} items, "
                    f"{result['entries']} entries.",
                    messages.SUCCESS,
                )
        except ValueError:
            self.message_user(
                request,
                "Invalid value for seed_data. Must be an integer.",
                messages.ERROR,
            )
        return redirect(request.path)

    @method_decorator(require_POST)
    @method_decorator(permission_required(CATALOG_DELETE, raise_exception=True))
    def delete_data_view(self, request: HttpRequest) -> HttpResponse:
        """Delete the requested part of the catalog."""
        try:
            result = delete_data(request.GET["delete_data"])
            parts = [f"{count} {name}" for name, count in result.items() if count]
            self.message_user(
                request,
                f"Deleted {', '.join(parts) or 'nothing'}.",
                messages.SUCCESS,
            )
        except ValueError:
            self.message_user(
                request,
                'Invalid value for delete_data. Use an integer, "all", or "everything".',
                messages.ERROR,
            )
        return redirect(request.path)


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin[Property]):
    """Administers the properties a category defines for its items."""

    list_display = (
        "name",
        "description",
        "category",
        "created_date",
        "updated_date",
    )
    list_filter = ("category", "created_date")
    search_fields = ("name", "description")
    autocomplete_fields = ["category"]


@admin.register(Entry)
class EntryAdmin(admin.ModelAdmin[Entry]):
    """Administers the value an item holds for one property."""

    list_display = (
        "value",
        "description",
        "property",
        "item",
        "created_date",
        "updated_date",
    )
    list_filter = ("property__category", "property", "created_date")
    search_fields = (
        "value",
        "description",
        "item__name",
        "property__name",
    )
    autocomplete_fields = ["property", "item"]

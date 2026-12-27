"""A planned child seeded by a manager ``all()`` override is rebuilt per request.

A default manager may answer each request differently from ``all()`` just as
it may from ``get_queryset()``: the many-side child seed is
``base_queryset``, which reads ``all()``, so a queryset it built belongs to
the request that built it. The optimizer's plan cache must therefore refuse
a plan whose child such a manager seeded, exactly as it refuses one a
custom ``get_queryset`` seeded. This module swaps in a manager whose
``all()`` scopes sponsors to a context-variable tenant and reads the same
planned relation as each tenant in turn over HTTP.
"""

import contextvars

import pytest
import strawberry
from apps.library import models
from apps.products import services
from django.db import models as django_models
from graphql_client import (
    JSONObject,
    SchemaMount,
    json_list,
    json_str,
    post_graphql,
    response_json,
)
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.optimizer.extension import DjangoOptimizerExtension
from django_strawberry_framework.registry import registry

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql/")
urlpatterns = _MOUNT.urlpatterns

_TENANT: contextvars.ContextVar[str] = contextvars.ContextVar("authz_tenant", default="")


class _TenantAllManager(django_models.Manager["models.VenueSponsor"]):
    """Seed sponsors for the current tenant only, from ``all()`` alone."""

    @override
    def all(self) -> django_models.QuerySet["models.VenueSponsor"]:
        queryset = super().all()
        tenant = _TENANT.get()
        if tenant:
            queryset = queryset.filter(name__startswith=tenant)
        return queryset


_DOCUMENT = "{ allVenues { name venuesponsor { name } } }"


def _sponsor_names(payload: JSONObject) -> set[str]:
    for venue in json_list(payload, "data", "allVenues"):
        if json_str(venue, "name") != "Tenant Hall":
            continue
        return {json_str(sponsor, "name") for sponsor in json_list(venue, "venuesponsor")}
    raise AssertionError(f"venue not served: {payload}")


@pytest.mark.django_db
def test_a_child_seeded_by_an_all_override_manager_is_replanned_per_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each tenant reads the sponsors its own ``all()`` seeded, never a cached plan's."""
    services.seed_data(1)
    manager = _TenantAllManager()
    manager.model = models.VenueSponsor
    manager.name = "_default_manager"
    monkeypatch.setitem(
        vars(models.VenueSponsor._meta),
        "default_manager",
        manager,
    )
    venue = models.Venue.objects.create(name="Tenant Hall")
    for name in ("TenantA sponsor", "TenantB sponsor"):
        sponsor = models.VenueSponsor.objects.create(name=name)
        sponsor.venues.add(venue)

    class SponsorAllCacheType(DjangoType):
        class Meta:
            model = models.VenueSponsor
            fields = ("id", "name")
            name = "SponsorAllCacheType"

    class VenueAllCacheType(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("id", "name", "venuesponsor")
            name = "VenueAllCacheType"

    @strawberry.type
    class Query:
        all_venues: list[VenueAllCacheType] = DjangoListField(VenueAllCacheType)

    assert registry.get(models.VenueSponsor) is SponsorAllCacheType
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(query=Query, extensions=[lambda: extension])

    with _MOUNT.serving(schema):
        _TENANT.set("TenantA")
        response_a = post_graphql(_DOCUMENT, url="/graphql/")
        _TENANT.set("TenantB")
        response_b = post_graphql(_DOCUMENT, url="/graphql/")
        _TENANT.set("TenantA")
        response_a2 = post_graphql(_DOCUMENT, url="/graphql/")

    assert _sponsor_names(response_json(response_a)) == {"TenantA sponsor"}
    assert _sponsor_names(response_json(response_b)) == {"TenantB sponsor"}
    assert _sponsor_names(response_json(response_a2)) == {"TenantA sponsor"}

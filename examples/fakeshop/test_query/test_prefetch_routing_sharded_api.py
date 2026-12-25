"""Live GraphQL HTTP tests for two overlapping requests that read two databases.

``test_prefetch_routing_api.py`` owns the holder schema and the router that runs one request
inside the other, and shows which row each read is routed by. These rows give each request a
database of its own, whose shelves and books have the other's primary keys, so a child fetched
from the wrong one attaches without an error and only the answer tells.
"""

import os

import pytest

if os.environ.get("FAKESHOP_SHARDED") != "1":
    pytest.skip(
        "requires FAKESHOP_SHARDED=1 (the sharded DATABASES layout)",
        allow_module_level=True,
    )

from test_prefetch_routing_api import CASES, Case, overlap, seed_shelves, topics

# Every test declares fresh ``DjangoType`` classes over the library models.
pytestmark = pytest.mark.usefixtures("private_registry")


@pytest.mark.django_db(transaction=True, databases=["default", "shard_b"])
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimizer", "no-optimizer"])
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("case", CASES)
def test_overlapping_requests_are_served_from_their_own_database(
    case: Case,
    mode: str,
    *,
    optimizer: bool,
) -> None:
    """A request on ``default`` keeps its rows while one on ``shard_b`` runs inside it."""
    seed_shelves("held", case.shelves)
    seed_shelves("other", case.shelves, alias="shard_b")

    held, other, _routed_by = overlap(
        case,
        mode,
        held=("default", "held"),
        other=("shard_b", "other"),
        optimizer=optimizer,
    )

    assert topics(held) == {"held"}
    assert topics(other) == {"other"}

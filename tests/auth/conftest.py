"""Shared fixtures for the auth test modules.

Holds the ``sync_boundary_spy`` fixture ``test_mutations`` and
``test_queries`` share. Plain, non-fixture helpers shared
across the modules live in ``tests/auth/_helpers.py``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from asgiref.sync import sync_to_async

from django_strawberry_framework.auth import mutations as auth_mutations
from django_strawberry_framework.auth import queries as auth_queries


@pytest.fixture
def sync_boundary_spy(monkeypatch: pytest.MonkeyPatch) -> list[Callable[..., object]]:
    """Spy on each module's ``sync_to_async`` so async-body entry is counted deterministically.

    Both ``login`` / ``logout`` and ``current_user`` ride the same
    ``_make_auth_field`` dispatch seam and cross this ONE shared
    ``sync_to_async`` worker - ``current_user`` through its bridging
    async body, ``login`` / ``logout`` through their native async bodies. Counting
    its calls counts how many times an async body was awaited (and so proves which
    path resolved the field). Each async body resolves its module-global name at
    call time, so patching both module attributes is observed.
    """
    calls: list[Callable[..., object]] = []

    def _spy(fn: Callable[..., object]) -> Callable[..., Awaitable[object]]:
        calls.append(fn)
        return sync_to_async(fn)

    monkeypatch.setattr(auth_mutations, "sync_to_async", _spy)
    monkeypatch.setattr(auth_queries, "sync_to_async", _spy)
    return calls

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
    ``sync_to_async`` worker - ``current_user`` through its bridged async body,
    ``login`` / ``logout`` through their native async bodies. An async body makes one
    call, except that ``login`` / ``logout`` make none for a request they cannot resolve
    or classify, and ``_undo_login_in_worker`` adds one each time it runs. Otherwise the
    count is how many async bodies ran, and so proves which path resolved the field.
    ``current_user`` builds its bridge when the field is declared and the native bodies
    build theirs per call, so the patch is observed by every field declared after the
    fixture runs.
    """
    calls: list[Callable[..., object]] = []

    def _spy(fn: Callable[..., object]) -> Callable[..., Awaitable[object]]:
        bridged = sync_to_async(fn)

        async def _counted(*args: object, **kwargs: object) -> object:
            calls.append(fn)
            return await bridged(*args, **kwargs)

        return _counted

    monkeypatch.setattr(auth_mutations, "sync_to_async", _spy)
    monkeypatch.setattr(auth_queries, "sync_to_async", _spy)
    return calls

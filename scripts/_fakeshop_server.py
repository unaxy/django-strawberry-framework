"""Fakeshop as the WSGI application a real server runs for ``live_batch.py`` and ``load_test.py``."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import DEFAULT_DB_ALIAS, connections
from django.urls import resolve

if TYPE_CHECKING:
    from django.core.handlers.wsgi import WSGIHandler

REPO_ROOT = Path(__file__).resolve().parent.parent


def application(*, keep_connections: bool = False) -> WSGIHandler:
    """Return fakeshop with its schema built, as a deployment runs it: ``DEBUG`` off.

    ``keep_connections`` leaves each thread's database connection open between requests. Only a
    server that reuses its threads may ask for it.
    """
    sys.path[:0] = [str(REPO_ROOT), str(REPO_ROOT / "examples" / "fakeshop")]
    _ = os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.test_settings")
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["testserver"]
    if keep_connections:
        connections.settings[DEFAULT_DB_ALIAS]["CONN_MAX_AGE"] = None
    fakeshop = get_wsgi_application()
    _ = resolve("/graphql/")  # builds the schema before the first client arrives
    return fakeshop

"""Fakeshop as the WSGI application a real server runs for ``live_batch.py`` and ``load_test.py``."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import DEFAULT_DB_ALIAS, connections
from django.urls import resolve
from django.utils.module_loading import import_string

from scripts._time_split import with_time_split

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from _typeshed.wsgi import StartResponse, WSGIApplication, WSGIEnvironment
    from django.core.handlers.wsgi import WSGIHandler

REPO_ROOT = Path(__file__).resolve().parent.parent
#: Where ``measured_application`` answers without this package.
YARDSTICK_PATH = "/yardstick/"

#: ``import_string`` typed as what ``beside_yardstick`` loads with it.
_import: Callable[[str], Callable[[int], object]] = import_string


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


def measured_application() -> WSGIApplication:
    """Return fakeshop for a server that reuses its threads, with the yardstick beside it."""
    return beside_yardstick(application(keep_connections=True))


def timed_application() -> WSGIApplication:
    """Return fakeshop for a server that reuses its threads, telling where each answer's time went."""
    return with_time_split(application(keep_connections=True))


def beside_yardstick(fakeshop: WSGIApplication) -> WSGIApplication:
    """Return ``fakeshop``, but with ``YARDSTICK_PATH`` answered by ``_yardstick.py``.

    Those requests pass no middleware, as some of fakeshop's is this package's.
    """
    answer = _import("scripts._yardstick.answer")

    def serve(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
        if environ["PATH_INFO"] != YARDSTICK_PATH:
            return fakeshop(environ, start_response)
        body = json.dumps(answer(int(f"{environ['QUERY_STRING']}"))).encode()
        headers = [("Content-Type", "application/json"), ("Content-Length", f"{len(body)}")]
        _ = start_response("200 OK", headers)
        return [body]

    return serve

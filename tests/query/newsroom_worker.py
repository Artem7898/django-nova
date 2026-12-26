"""Measure the same complete list in four fresh processes against one database."""

import os

import django
from django.db import connection
from django.test.utils import CaptureQueriesContext


def start_worker(database, barrier):
    global _ready

    django.setup()
    connection.settings_dict["NAME"] = database
    _ready = barrier


def measure():
    from tests.query.test_fastapi_router import (
        NewsArticle,
        newsroom_response,
        to_fastapi_router,
    )

    router = to_fastapi_router(NewsArticle)
    endpoint = next(route.endpoint for route in router.routes if "GET" in route.methods)
    expected = newsroom_response()
    rows = NewsArticle.objects.order_by("pk")
    counts = []
    try:
        for queryset in (rows, rows.select_related("author"), rows.auto()):
            _ready.wait(timeout=60)
            with CaptureQueriesContext(connection) as queries:
                data = [row.to_pydantic().model_dump() for row in queryset]
            assert data == expected
            counts.append(len(queries))

        # Call the generated GET handler directly to count SQL on its own connection.
        _ready.wait(timeout=60)
        with CaptureQueriesContext(connection) as queries:
            data = endpoint()
        assert data == expected
        counts.append(len(queries))
        return os.getpid(), counts
    finally:
        connection.close()

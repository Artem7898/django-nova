"""Inspect a specific remote result without consulting the cache's generation index."""

from django.db import connections
from django.test.utils import CaptureQueriesContext

from nova.cache.remote_rows import remote_rows


def decode_model_rows(query, payload):
    """Decode even stale entries using only the reader's locally compiled query."""
    if payload is None:
        return None

    with CaptureQueriesContext(connections[query.db]) as sql:
        compiler = query.query.get_compiler(using=query.db)
        compiler.as_sql()
        schema = remote_rows(query, compiler)
        assert schema is not None, "The remote model query needs a data-only schema"
        rows = schema.decode(payload)
    assert len(sql) == 0
    assert rows is not None, "A present entry must match the expected model projection"
    return rows

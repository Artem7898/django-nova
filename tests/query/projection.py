"""Work bounds for automatic join planning, independent of machine speed."""

from contextlib import contextmanager
from unittest.mock import patch

from django.db.models.sql.compiler import SQLCompiler


@contextmanager
def bounded_projection(max_paths: int):
    """Allow an initial compile and a binary search over the candidate paths."""
    original = SQLCompiler.pre_sql_setup
    probes = 0

    def bounded_compile(compiler, *args, **kwargs):
        nonlocal probes
        probes += 1
        assert probes <= 1 + max_paths.bit_length(), "SQL projection search failed to converge"
        return original(compiler, *args, **kwargs)

    with patch.object(SQLCompiler, "pre_sql_setup", bounded_compile):
        yield

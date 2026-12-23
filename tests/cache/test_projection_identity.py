"""A projection is part of a query's result even when Django emits identical SQL."""

import pytest
from django.db.models import JSONField, Value

from nova.cache.backends.memory import MemoryCacheBackend
from nova.cache.queryset_cache import QuerySetCache
from tests.cache.test_remote_rows import remote_pair as remote_pair
from tests.models import CachedItem


def projections(query, shape):
    if shape == "dict":
        return query.values("id"), query.values("pk")
    if shape == "named":
        return query.values_list("id", named=True), query.values_list("pk", named=True)
    annotated = query.annotate(info=Value({"x": 5}, output_field=JSONField()))
    return annotated.values_list("name", "info", "id"), annotated.values_list("name", "id", "info")


def check_projections(cache, shape):
    item = CachedItem.objects.create(name="item", value=2)
    query = CachedItem.objects.filter(pk=item.pk)
    # EmptyResultSet gives identical compiler output across all supported Django versions.
    for base in (query, query.none()):
        first, second = projections(base, shape)
        assert cache.get_or_set(first) == list(first)
        assert cache.get(first) == list(first)
        assert cache.get(second) is None
        expected = list(second)
        assert cache.get_or_set(second) == expected
        hit = cache.get(second)
        assert hit == expected
        assert cache.get(first) == list(first)
        if shape == "named" and hit:
            assert hit[0]._fields == expected[0]._fields == ("pk",)


@pytest.mark.parametrize("shape", ["dict", "named", "tuple"])
def test_projection_identity(transactional_db, shape):
    check_projections(QuerySetCache(backend=MemoryCacheBackend()), shape)


@pytest.mark.parametrize("shape", ["dict", "named", "tuple"])
def test_remote_projection_identity(transactional_db, shape, remote_pair):
    backend, _ = remote_pair
    check_projections(QuerySetCache(backend=backend), shape)

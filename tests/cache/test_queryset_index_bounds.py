"""Bound reverse indexes independently of remote cache lifetimes."""

from unittest.mock import patch

import pytest

from nova.cache.backends.null import NullCacheBackend
from nova.cache.queryset_cache import QuerySetCache
from tests.cache.test_queryset_cache_failure_recovery import QueryStub
from tests.cache.test_remote_rows import remote_pair as remote_pair


@pytest.mark.parametrize("ttl", [0, -1])
def test_disabled_fills_leave_no_query_metadata(remote_pair, ttl):
    for backend in (remote_pair[0], NullCacheBackend()):
        cache = QuerySetCache(backend=backend, ttl=ttl)
        for i in range(20):
            query = QueryStub(parameter=i)
            assert cache.get_or_set(query) == [1]
            assert cache.get(query) is None
        assert not cache._state.key_models
        assert not cache._state.model_keys


def test_observed_remote_miss_discards_index(remote_pair):
    backend, _ = remote_pair
    reader = QuerySetCache(backend=backend)
    query = QueryStub()
    reader.get_or_set(query)
    backend.delete(reader._generate_key(query)[0])
    assert reader.get(query) is None
    assert not reader._state.key_models
    assert not reader._state.model_keys


@pytest.mark.parametrize("clear", [False, True])
def test_external_rotation_releases_superseded_generations(remote_pair, clear):
    backend, make = remote_pair
    reader = QuerySetCache(backend=backend)
    writer = QuerySetCache(backend=make())
    neighbor = QueryStub(model="neighbor")
    reader.get_or_set(neighbor)
    for i in range(10):
        reader.get_or_set(QueryStub(parameter=i))
    if clear:
        writer.clear()
        assert reader.get(neighbor) is None
    else:
        writer.invalidate_model("record")
        assert reader.get(neighbor) == [1]
    assert reader.get(QueryStub()) is None
    assert len(reader._state.key_models) == (0 if clear else 1)
    assert "record" not in reader._state.model_keys


def test_bounded_index_preserves_shared_generation_fence(remote_pair):
    reader = QuerySetCache(backend=remote_pair[0])
    reader._state.index_limit = 3
    for i in range(12):
        reader.get_or_set(QueryStub(parameter=i))
    assert len(reader._state.key_models) == 3
    assert set(reader._state.key_models) == reader._state.model_keys["record"]
    reader.invalidate_model("record")
    assert reader.get(QueryStub(parameter=0)) is None


def test_unversioned_eviction_must_remove_data_before_forgetting_key():
    backend = NullCacheBackend()
    cache = QuerySetCache(backend=backend)
    cache._state.index_limit = 1
    cache.get_or_set(QueryStub(parameter=1))
    with patch.object(backend, "delete", side_effect=OSError):
        assert cache.get_or_set(QueryStub(parameter=2)) == [1]
        assert cache.get(QueryStub(parameter=2)) is None
    assert cache.get(QueryStub(parameter=1)) == [1]
    cache.get_or_set(QueryStub(parameter=2))
    assert cache.get(QueryStub(parameter=1)) is None
    assert cache.invalidate_model("record") == 1
    assert backend.size() == 0

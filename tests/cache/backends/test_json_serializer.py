"""Remote data-only formats must never fall back to a pickle decoder."""

from unittest.mock import patch

import fakeredis
import pytest

from nova.cache.backends import serializers
from nova.cache.backends.memcached import MemcachedCacheBackend
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from tests.cache.backends.test_memcached import FakeMemcachedClient

DATA = {"items": [1, 2.5, "text", True, None]}


@pytest.mark.parametrize("backend_type", [RedisCacheBackend, MemcachedCacheBackend])
def test_json_backend_ignores_pickled_values(backend_type):
    client = fakeredis.FakeRedis() if backend_type is RedisCacheBackend else FakeMemcachedClient()
    options = {"namespace": None} if backend_type is MemcachedCacheBackend else {}
    legacy = backend_type(client=client, serializer=serializers.PickleSerializer(), **options)
    legacy.set("legacy", DATA)
    safe = backend_type(client=client, serializer=serializers.JSONSerializer(), **options)
    with patch("pickle.loads", side_effect=AssertionError("pickle decoder used")) as decoder:
        safe.set("new", DATA)
        assert safe.get("legacy") is None
        assert safe.get_many(["legacy", "new"]) == {"legacy": None, "new": DATA}
        decoder.assert_not_called()


async def test_async_json_backend_ignores_pickled_values():
    async with fakeredis.FakeAsyncRedis() as client:
        await AsyncRedisCacheBackend(client=client, serializer=serializers.PickleSerializer()).set(
            "legacy", DATA
        )
        safe = AsyncRedisCacheBackend(client=client, serializer=serializers.JSONSerializer())
        with patch("pickle.loads", side_effect=AssertionError("pickle decoder used")) as decoder:
            await safe.set_many({"new": DATA})
            assert await safe.get("legacy") is None
            assert await safe.get_many(["legacy", "new"]) == {"legacy": None, "new": DATA}
            decoder.assert_not_called()


@pytest.mark.parametrize("value", [(1, 2), {1: "a"}, {"a": object()}, float("inf")])
def test_json_backend_rejects_lossy_values(value):
    with pytest.raises((TypeError, ValueError)):
        serializers.JSONSerializer().dumps(value)


@pytest.mark.parametrize("payload", [b"NaN", b"1e500", b"{}", b"invalid"])
def test_json_memcached_rejects_invalid_envelopes(payload):
    client = FakeMemcachedClient()
    backend = MemcachedCacheBackend(
        client=client, namespace=None, serializer=serializers.JSONSerializer()
    )
    client.data["bad"] = b"nova:json:v1:" + payload
    client.data["legacy"] = serializers.JSONSerializer().dumps([None, 1])
    assert backend.get("bad", "miss") == "miss"
    assert backend.get("legacy", "miss") == "miss"

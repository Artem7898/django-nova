"""Inspect lazy Redis connection options without opening sockets."""

from unittest.mock import patch

import pytest
from django.test import override_settings

from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from nova.core.exceptions import NovaCacheError
from nova.redis import client as redis_client


@pytest.fixture(params=[RedisCacheBackend, AsyncRedisCacheBackend])
def backend(request, monkeypatch):
    monkeypatch.setattr(redis_client, "_sync_client", None)
    monkeypatch.setattr(redis_client, "_async_client", None)
    monkeypatch.setattr(redis_client, "_owned_sync_pool", None)
    monkeypatch.setattr(redis_client, "_owned_async_pool", None)
    return request.param


def test_explicit_url_uses_separate_pool_without_reading_or_replacing_global(backend, caplog):
    marker = "private-test-value"
    url = f"redis://alice:{marker}@127.0.0.1:57379/5"
    with (
        patch("nova.redis.client.get_redis_client") as sync,
        patch("nova.redis.client.get_async_redis_client") as asynchronous,
    ):
        client = backend(url=url)._client
        sync.assert_not_called()
        asynchronous.assert_not_called()
        options = client.connection_pool.connection_kwargs
        assert (options["host"], options["port"], options["db"]) == ("127.0.0.1", 57379, 5)
        assert options["username"] == "alice"
        assert options["password"] == marker
    assert marker not in caplog.text
    assert "deprecated" in caplog.text


def test_injected_client_takes_priority_over_deprecated_url(backend, caplog):
    client = object()
    assert backend(url="invalid-marker", client=client)._client is client
    assert "invalid-marker" not in caplog.text
    assert "client" in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "",
        "bad://invalid-marker",
        "redis://localhost:invalid-marker/2",
        "redis://localhost:0/2",
        "redis://localhost/invalid-marker",
    ],
)
def test_invalid_explicit_url_fails_without_fallback_or_exposing_values(backend, url, caplog):
    with pytest.raises(NovaCacheError) as error:
        backend(url=url)
    assert "invalid-marker" not in str(error.value)
    assert "invalid-marker" not in caplog.text
    assert error.value.__context__ is None


def test_shared_pool_reads_settings_at_initialization_after_import(backend):
    with override_settings(
        NOVA_REDIS_URL="redis://configured.invalid:53222/5",
        NOVA_REDIS_MAX_CONNECTIONS=19,
    ):
        client = backend()._client
        assert backend()._client is client
        options = client.connection_pool.connection_kwargs
        assert (options["host"], options["port"], options["db"]) == ("configured.invalid", 53222, 5)
        assert client.connection_pool.max_connections == 19


@pytest.mark.parametrize(
    "url",
    [
        None,
        "redis://localhost:0/5",
        "redis://localhost:invalid-marker/5",
        "redis://localhost/invalid-marker",
    ],
)
def test_invalid_configured_url_does_not_fall_back_or_leak(backend, url, caplog):
    with override_settings(NOVA_REDIS_URL=url):
        with pytest.raises(NovaCacheError) as error:
            backend()
        assert "invalid-marker" not in str(error.value)
        assert "invalid-marker" not in caplog.text
        assert error.value.__context__ is None
        assert error.value.__cause__ is None

    with override_settings(NOVA_REDIS_URL="redis://configured.invalid/7"):
        assert backend()._client.connection_pool.connection_kwargs["db"] == 7


def test_explicit_client_and_url_take_priority_over_invalid_setting(backend):
    with override_settings(NOVA_REDIS_URL="redis://localhost:invalid-marker/5"):
        client = object()
        assert backend(client=client)._client is client
        explicit = backend(url="redis://configured.invalid/7")._client
        assert explicit.connection_pool.connection_kwargs["db"] == 7


@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize(
    "query",
    [
        "decode_responses=False",
        "decode_responses=0",
        "decode_responses=True",
        "decode%5Fresponses=1&decode_responses=0",
    ],
)
def test_nova_redis_urls_preserve_binary_cache_payloads(backend, shared, query):
    url = f"redis://cache.invalid:6380/1?db=4&{query}&client_name=test%26pool"
    with override_settings(NOVA_REDIS_URL=url):
        cache = backend() if shared else backend(url=url)
    pool = cache._client.connection_pool
    assert pool.connection_kwargs["db"] == 4
    assert pool.connection_kwargs["client_name"] == "test&pool"

    # Exercise the real redis-py response decoder with Nova's wire format.
    encoded = cache._serializer.dumps(7)
    response = pool.get_encoder().decode(encoded)
    assert isinstance(response, bytes)
    assert cache._serializer.loads(response) == 7


@pytest.mark.parametrize("shared", [True, False])
def test_effective_health_interval_on_redis_connection(backend, shared):
    url = "redis://cache.invalid:6380/4"
    with override_settings(NOVA_REDIS_URL=url, NOVA_REDIS_HEALTH_CHECK_INTERVAL=137):
        cache = backend() if shared else backend(url=url)
    connection = cache._client.connection_pool.make_connection()
    assert connection.health_check_interval == 137

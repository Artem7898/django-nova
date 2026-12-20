"""Public contracts for Redis client selection, URL handling and optional imports."""

from __future__ import annotations

import runpy
import sys
from typing import Any, get_type_hints

import pytest
from django.test import override_settings
from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from nova.core.exceptions import NovaCacheError
from nova.redis import client as redis_client


@pytest.mark.parametrize("path", ["", "/"])
def test_url_keyword_defaults_to_sync_client_and_database_zero(path: str) -> None:
    client = redis_client.client_from_url(url=f"redis://localhost{path}")
    assert type(client) is Redis
    assert client.connection_pool.make_connection().db == 0


@pytest.mark.parametrize(
    ("backend", "client_type"),
    [(RedisCacheBackend, Redis), (AsyncRedisCacheBackend, AsyncRedis)],
)
@pytest.mark.parametrize(("endpoint", "port", "db"), [("", 6379, 0), (":6380/2", 6380, 2)])
def test_url_selects_the_matching_redis_client_and_settings(
    backend, client_type, endpoint, port, db
) -> None:
    with override_settings(NOVA_REDIS_HEALTH_CHECK_INTERVAL=137):
        client = backend(url=f"redis://localhost{endpoint}")._client
    assert type(client) is client_type
    connection = client.connection_pool.make_connection()
    assert (connection.host, connection.port, connection.db) == ("localhost", port, db)
    assert connection.health_check_interval == 137


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("endpoint", ["localhost:0/1", "localhost/invalid"])
def test_tls_urls_reject_invalid_port_or_database_without_fallback(endpoint, asynchronous):
    with pytest.raises(NovaCacheError, match="Cannot initialize Redis client") as error:
        redis_client.client_from_url(
            f"rediss://alice:private-marker@{endpoint}", asynchronous=asynchronous
        )
    assert "private-marker" not in str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("asynchronous", [False, True])
def test_unix_socket_path_is_independent_of_database(asynchronous: bool) -> None:
    client = redis_client.client_from_url(
        "unix:///tmp/test%20redis.sock?decode_responses=0&db=3",
        asynchronous=asynchronous,
    )
    opts = client.connection_pool.connection_kwargs
    assert opts["path"] == "/tmp/test redis.sock"
    assert opts["db"] == 3


def test_module_loads_without_optional_redis_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "redis", None)
    monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    isolated = runpy.run_path(redis_client.__file__)
    for asynchronous in (False, True):
        with pytest.raises(NovaCacheError, match=r"django-nova\[redis\]"):
            isolated["client_from_url"]("redis://localhost", asynchronous=asynchronous)


async def test_missing_async_close_keeps_injected_client_for_recovery(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = object()
    monkeypatch.setattr(redis_client, "_async_client", client)
    await redis_client.aclose_redis_clients()
    assert redis_client.get_async_redis_client() is client
    assert "does not provide an aclose()" in caplog.text


@pytest.mark.parametrize(
    "setter", [redis_client.set_sync_redis_client, redis_client.set_async_redis_client]
)
def test_injection_type_hints_resolve_at_runtime(setter) -> None:
    assert get_type_hints(setter) == {"client": Any | None, "return": type(None)}

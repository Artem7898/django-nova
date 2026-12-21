"""Tests for Nova's unified Redis client infrastructure."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.test import override_settings

import nova.redis.client as redis_client
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from nova.core.exceptions import NovaCacheError


@pytest.fixture(autouse=True)
def reset_clients() -> None:
    """Keep global Redis client state isolated between tests."""
    redis_client.reset_redis_clients()


def _client_events(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == redis_client.__name__ and record.levelno >= logging.INFO
    ]


def test_get_redis_client_returns_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Synchronous Redis client is initialized only once."""
    first = MagicMock(name="sync-redis")
    second = MagicMock(name="sync-redis-second")

    redis_module = SimpleNamespace(
        Redis=MagicMock(side_effect=[first, second]),
    )

    pool = MagicMock(name="sync-pool")

    monkeypatch.setattr(redis_client, "redis", redis_module)
    monkeypatch.setattr(redis_client, "_get_sync_pool", lambda: pool)

    result_one = redis_client.get_redis_client()
    result_two = redis_client.get_redis_client()

    assert result_one is first
    assert result_two is first
    assert result_one is result_two

    redis_module.Redis.assert_called_once_with(connection_pool=pool)


def test_get_async_redis_client_returns_singleton(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asynchronous Redis client is initialized only once."""
    first = MagicMock(name="async-redis")
    second = MagicMock(name="async-redis-second")

    redis_module = SimpleNamespace(
        Redis=MagicMock(side_effect=[first, second]),
    )

    pool = MagicMock(name="async-pool")

    monkeypatch.setattr(redis_client, "aioredis", redis_module)
    monkeypatch.setattr(redis_client, "_get_async_pool", lambda: pool)

    result_one = redis_client.get_async_redis_client()
    result_two = redis_client.get_async_redis_client()

    assert result_one is first
    assert result_two is first
    assert result_one is result_two

    redis_module.Redis.assert_called_once_with(connection_pool=pool)


def test_get_redis_client_raises_when_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sync Redis access fails explicitly when redis is unavailable."""
    monkeypatch.setattr(redis_client, "redis", None)

    with pytest.raises(NovaCacheError, match="Redis package is not installed"):
        redis_client.get_redis_client()


def test_get_async_redis_client_raises_when_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Async Redis access fails explicitly when redis.asyncio is unavailable."""
    monkeypatch.setattr(redis_client, "aioredis", None)

    with pytest.raises(
        NovaCacheError,
        match="Async redis package is not installed",
    ):
        redis_client.get_async_redis_client()


def test_get_sync_pool_raises_when_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sync pool creation respects the optional dependency boundary."""
    monkeypatch.setattr(redis_client, "redis", None)

    with pytest.raises(NovaCacheError, match="Redis package is not installed"):
        redis_client._get_sync_pool()


def test_get_async_pool_raises_when_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Async pool creation respects the optional dependency boundary."""
    monkeypatch.setattr(redis_client, "aioredis", None)

    with pytest.raises(
        NovaCacheError,
        match="Async redis package is not installed",
    ):
        redis_client._get_async_pool()


def test_get_sync_pool_uses_nova_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sync pool receives the configured Nova Redis settings."""
    pool = MagicMock(name="sync-pool")
    from_url = MagicMock(return_value=pool)

    redis_module = SimpleNamespace(
        ConnectionPool=SimpleNamespace(from_url=from_url),
    )

    settings = SimpleNamespace(
        redis_url="redis://example:6379/1",
        redis_max_connections=17,
        redis_socket_timeout=2.5,
        redis_socket_connect_timeout=3.5,
        redis_retry_on_timeout=True,
        redis_health_check_interval=30,
    )

    monkeypatch.setattr(redis_client, "redis", redis_module)
    monkeypatch.setattr(redis_client, "NovaSettings", lambda: settings)

    result = redis_client._get_sync_pool()

    assert result is pool

    from_url.assert_called_once_with(
        settings.redis_url,
        decode_responses=False,
        max_connections=settings.redis_max_connections,
        socket_timeout=settings.redis_socket_timeout,
        socket_connect_timeout=settings.redis_socket_connect_timeout,
        retry_on_timeout=settings.redis_retry_on_timeout,
        health_check_interval=settings.redis_health_check_interval,
    )


def test_get_async_pool_uses_nova_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Async pool receives the configured Nova Redis settings."""
    pool = MagicMock(name="async-pool")
    from_url = MagicMock(return_value=pool)

    redis_module = SimpleNamespace(
        ConnectionPool=SimpleNamespace(from_url=from_url),
    )

    settings = SimpleNamespace(
        redis_url="redis://example:6379/2",
        redis_max_connections=23,
        redis_socket_timeout=4.5,
        redis_socket_connect_timeout=5.5,
        redis_retry_on_timeout=False,
        redis_health_check_interval=137,
    )

    monkeypatch.setattr(redis_client, "aioredis", redis_module)
    monkeypatch.setattr(redis_client, "NovaSettings", lambda: settings)

    result = redis_client._get_async_pool()

    assert result is pool

    from_url.assert_called_once_with(
        settings.redis_url,
        decode_responses=False,
        max_connections=settings.redis_max_connections,
        socket_timeout=settings.redis_socket_timeout,
        socket_connect_timeout=settings.redis_socket_connect_timeout,
        retry_on_timeout=settings.redis_retry_on_timeout,
        health_check_interval=settings.redis_health_check_interval,
    )


def test_set_sync_redis_client_overrides_global() -> None:
    """Sync client can be explicitly injected."""
    client = MagicMock(name="sync-client")

    redis_client.set_sync_redis_client(client)

    assert redis_client.get_redis_client() is client


def test_set_async_redis_client_overrides_global() -> None:
    """Async client can be explicitly injected."""
    client = MagicMock(name="async-client")

    redis_client.set_async_redis_client(client)

    assert redis_client.get_async_redis_client() is client


def test_reset_redis_clients_clears_both_clients() -> None:
    """Reset clears both process-wide client references."""
    sync_client = MagicMock(name="sync-client")
    async_client = MagicMock(name="async-client")

    redis_client.set_sync_redis_client(sync_client)
    redis_client.set_async_redis_client(async_client)

    redis_client.reset_redis_clients()

    assert redis_client._sync_client is None
    assert redis_client._async_client is None


def test_close_redis_clients_closes_sync_client() -> None:
    """Synchronous lifecycle API closes only the sync client."""
    client = MagicMock(name="sync-client")
    async_client = MagicMock(name="async-client")

    redis_client.set_sync_redis_client(client)
    redis_client.set_async_redis_client(async_client)

    redis_client.close_redis_clients()

    client.close.assert_called_once_with()
    async_client.aclose.assert_not_called()

    assert redis_client._sync_client is None
    assert redis_client._async_client is async_client


def test_close_redis_clients_is_idempotent() -> None:
    """Synchronous close can safely be called repeatedly."""
    client = MagicMock(name="sync-client")

    redis_client.set_sync_redis_client(client)

    redis_client.close_redis_clients()
    redis_client.close_redis_clients()

    client.close.assert_called_once_with()
    assert redis_client._sync_client is None


def test_close_redis_clients_handles_missing_close_method(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing sync close method is isolated from the lifecycle boundary."""
    sync_client = MagicMock(name="sync-client")
    del sync_client.close

    async_client = MagicMock(name="async-client")

    redis_client.set_sync_redis_client(sync_client)
    redis_client.set_async_redis_client(async_client)

    redis_client.close_redis_clients()

    (warning,) = _client_events(caplog)
    assert warning.levelno == logging.WARNING
    assert warning.getMessage().casefold().startswith("sync redis ")
    assert "does not provide a close()" in warning.getMessage()

    assert redis_client._sync_client is None
    assert redis_client._async_client is async_client

    async_client.aclose.assert_not_called()


def test_close_redis_clients_isolates_close_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sync close failures are logged and do not escape shutdown."""
    client = MagicMock(name="sync-client")
    client.close.side_effect = RuntimeError("connection failure")

    redis_client.set_sync_redis_client(client)

    redis_client.close_redis_clients()

    client.close.assert_called_once_with()
    assert "Error closing Sync Redis client" in caplog.text
    assert redis_client._sync_client is None


@pytest.mark.asyncio
async def test_aclose_redis_clients_awaits_async_close() -> None:
    """Async lifecycle API awaits the client's aclose operation."""
    closed = False

    async def aclose() -> None:
        nonlocal closed
        closed = True

    client = SimpleNamespace(aclose=aclose, close=AsyncMock())

    redis_client.set_async_redis_client(client)

    await redis_client.aclose_redis_clients()

    assert closed is True
    client.close.assert_not_called()
    assert redis_client._async_client is None


@pytest.mark.asyncio
async def test_aclose_redis_clients_is_safe_when_no_client_exists() -> None:
    """Async close is idempotent when no client is configured."""
    redis_client.set_async_redis_client(None)

    await redis_client.aclose_redis_clients()

    assert redis_client._async_client is None


@pytest.mark.asyncio
async def test_aclose_redis_clients_preserves_client_on_failure() -> None:
    """Failed async cleanup preserves the client for retry/recovery."""

    async def aclose() -> None:
        raise RuntimeError("async close failure")

    client = MagicMock(name="async-client")
    client.aclose = aclose

    redis_client.set_async_redis_client(client)

    with pytest.raises(RuntimeError, match="async close failure"):
        await redis_client.aclose_redis_clients()

    assert redis_client._async_client is client


def test_close_redis_clients_is_safe_when_no_clients_exist() -> None:
    """Synchronous close is idempotent when no client is configured."""
    redis_client.close_redis_clients()

    assert redis_client._sync_client is None
    assert redis_client._async_client is None


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_redis_lifecycle_logs_omit_credentials(monkeypatch, caplog, asynchronous):
    marker = "synthetic-dsn-marker"
    caplog.set_level("INFO", logger=redis_client.__name__)
    settings = SimpleNamespace(redis_url=f"redis://user:{marker}@localhost/0")
    monkeypatch.setattr(redis_client, "NovaSettings", lambda: settings)
    module = MagicMock()
    monkeypatch.setattr(redis_client, "aioredis" if asynchronous else "redis", module)
    pool = SimpleNamespace(disconnect=AsyncMock() if asynchronous else MagicMock())
    monkeypatch.setattr(
        redis_client, "_get_async_pool" if asynchronous else "_get_sync_pool", lambda: pool
    )
    try:
        if asynchronous:
            client = redis_client.get_async_redis_client()
            assert redis_client.get_async_redis_client() is client
            client.aclose.side_effect = RuntimeError(settings.redis_url)
            with pytest.raises(RuntimeError, match=marker):
                await redis_client.aclose_redis_clients()
        else:
            client = redis_client.get_redis_client()
            assert redis_client.get_redis_client() is client
            client.close.side_effect = RuntimeError(settings.redis_url)
            redis_client.close_redis_clients()

        started, failed = _client_events(caplog)
        kind = "Async" if asynchronous else "Sync"
        assert started.levelno == logging.INFO
        assert started.getMessage().startswith("Initializing ")
        assert f"{kind} Redis" in started.getMessage()
        assert failed.levelno == logging.ERROR
        assert failed.getMessage().startswith(f"Error closing {kind} Redis")
        assert marker not in caplog.text
    finally:
        redis_client.reset_redis_clients()


def test_shutdown_disconnects_only_the_shared_sync_pool() -> None:
    shared = RedisCacheBackend()
    separate = RedisCacheBackend(url="redis://example.invalid/4")
    external = redis_client.redis.ConnectionPool.from_url("redis://example.invalid/5")
    injected = redis_client.redis.Redis(connection_pool=external)
    try:
        with (
            patch.object(shared._client.connection_pool, "disconnect") as disconnect,
            patch.object(separate._client.connection_pool, "disconnect") as separate_disconnect,
            patch.object(external, "disconnect") as external_disconnect,
        ):
            redis_client.close_redis_clients()
            redis_client.close_redis_clients()
            disconnect.assert_called_once_with()
            assert RedisCacheBackend()._client is not shared._client
            redis_client.close_redis_clients()

            redis_client.set_sync_redis_client(injected)
            assert RedisCacheBackend()._client is injected
            redis_client.close_redis_clients()
            external_disconnect.assert_not_called()
            separate_disconnect.assert_not_called()
    finally:
        separate._client.close()
        external.disconnect()


async def test_shutdown_disconnects_only_the_shared_async_pool() -> None:
    shared = AsyncRedisCacheBackend()
    separate = AsyncRedisCacheBackend(url="redis://example.invalid/4")
    external = redis_client.aioredis.ConnectionPool.from_url("redis://example.invalid/5")
    injected = redis_client.aioredis.Redis(connection_pool=external)
    try:
        with (
            patch.object(shared._client.connection_pool, "disconnect") as disconnect,
            patch.object(separate._client.connection_pool, "disconnect") as separate_disconnect,
            patch.object(external, "disconnect") as external_disconnect,
        ):
            await redis_client.aclose_redis_clients()
            await redis_client.aclose_redis_clients()
            disconnect.assert_awaited_once_with()
            assert AsyncRedisCacheBackend()._client is not shared._client
            await redis_client.aclose_redis_clients()

            redis_client.set_async_redis_client(injected)
            assert AsyncRedisCacheBackend()._client is injected
            await redis_client.aclose_redis_clients()
            external_disconnect.assert_not_called()
            separate_disconnect.assert_not_called()
    finally:
        await separate._client.connection_pool.disconnect()
        await external.disconnect()


def test_sync_disconnect_failure_is_isolated(caplog: pytest.LogCaptureFixture) -> None:
    client = redis_client.get_redis_client()
    with patch.object(client.connection_pool, "disconnect", side_effect=OSError("private-marker")):
        redis_client.close_redis_clients()
    assert "Error closing Sync Redis client" in caplog.text
    assert "private-marker" not in caplog.text
    assert redis_client._sync_client is None


async def test_async_disconnect_failure_can_be_retried(caplog: pytest.LogCaptureFixture) -> None:
    client = redis_client.get_async_redis_client()
    with patch.object(
        client.connection_pool, "disconnect", side_effect=[OSError("private-marker"), None]
    ) as disconnect:
        with pytest.raises(OSError, match="private-marker"):
            await redis_client.aclose_redis_clients()
        assert "private-marker" not in caplog.text
        assert redis_client.get_async_redis_client() is client

        await redis_client.aclose_redis_clients()
        assert disconnect.await_count == 2
        assert redis_client._async_client is None


async def test_owned_redis_5_pool_uses_legacy_async_close(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = SimpleNamespace(disconnect=AsyncMock())
    client = SimpleNamespace(connection_pool=pool, close=AsyncMock())
    monkeypatch.setattr(redis_client, "aioredis", SimpleNamespace(Redis=lambda **kwargs: client))
    monkeypatch.setattr(redis_client, "_get_async_pool", lambda: pool)
    assert redis_client.get_async_redis_client() is client

    await redis_client.aclose_redis_clients()

    client.close.assert_awaited_once_with()
    pool.disconnect.assert_awaited_once_with()


@pytest.mark.parametrize("owns_pool", [True, False])
async def test_injected_redis_5_client_controls_pool_shutdown(owns_pool: bool) -> None:
    """Expose the redis-py 5.0.0 API while retaining the driver's pool ownership rules."""
    driver = redis_client.aioredis
    url = "redis://localhost/5"
    if owns_pool:
        client = driver.Redis.from_url(url)
    else:
        client = driver.Redis(connection_pool=driver.ConnectionPool.from_url(url))
    pool = client.connection_pool
    close = AsyncMock(wraps=getattr(client, "aclose", None) or client.close)
    legacy = SimpleNamespace(connection_pool=pool, close=close)
    redis_client.set_async_redis_client(legacy)

    with patch.object(pool, "disconnect") as disconnect:
        await redis_client.aclose_redis_clients()
        await redis_client.aclose_redis_clients()

    close.assert_awaited_once_with()
    assert disconnect.await_count == int(owns_pool)
    assert redis_client.get_async_redis_client() is not legacy


async def test_injected_legacy_close_failure_allows_retry() -> None:
    close = AsyncMock(side_effect=[OSError("busy"), None])
    client = SimpleNamespace(close=close)
    redis_client.set_async_redis_client(client)

    with pytest.raises(OSError, match="busy"):
        await redis_client.aclose_redis_clients()
    assert redis_client.get_async_redis_client() is client
    await redis_client.aclose_redis_clients()
    assert close.await_count == 2
    assert redis_client._async_client is None


async def test_injected_sync_close_is_never_called_on_the_event_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = SimpleNamespace(close=MagicMock())
    redis_client.set_async_redis_client(client)
    await redis_client.aclose_redis_clients()
    (warning,) = _client_events(caplog)
    assert warning.levelno == logging.WARNING
    assert warning.getMessage().casefold().startswith("async redis ")
    assert "aclose()" in warning.getMessage()
    assert redis_client.get_async_redis_client() is client

    client.aclose = AsyncMock()
    await redis_client.aclose_redis_clients()
    client.aclose.assert_awaited_once_with()
    client.close.assert_not_called()


def test_sync_shutdown_releases_owned_pool_even_if_close_fails() -> None:
    client = redis_client.get_redis_client()
    with (
        patch.object(client, "close", side_effect=OSError("close failed")),
        patch.object(client.connection_pool, "disconnect") as disconnect,
    ):
        redis_client.close_redis_clients()
        disconnect.assert_called_once_with()
    assert redis_client._sync_client is None


async def test_async_shutdown_keeps_client_replaced_during_disconnect() -> None:
    client = redis_client.get_async_redis_client()
    replacement = SimpleNamespace(aclose=AsyncMock())

    async def replace_client() -> None:
        redis_client.set_async_redis_client(replacement)

    with patch.object(client.connection_pool, "disconnect", side_effect=replace_client):
        await redis_client.aclose_redis_clients()
    assert redis_client.get_async_redis_client() is replacement
    await redis_client.aclose_redis_clients()
    replacement.aclose.assert_awaited_once_with()


@pytest.mark.parametrize("asynchronous", [False, True])
def test_binary_url_filter_preserves_delimiters_and_health_override(asynchronous: bool) -> None:
    url = (
        "redis://localhost:6381/4?decode_responses=not=a=boolean"
        "&health_check_interval=49&client_name=search?mode=hot%26x"
    )
    with override_settings(NOVA_REDIS_HEALTH_CHECK_INTERVAL=137):
        client = redis_client.client_from_url(url, asynchronous=asynchronous)
    pool = client.connection_pool
    assert pool.get_encoder().decode_responses is False
    connection = pool.make_connection()
    assert connection.client_name == "search?mode=hot&x"
    assert connection.health_check_interval == 49
    assert (connection.port, connection.db) == (6381, 4)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_invalid_url_exposes_only_a_fixed_diagnostic(asynchronous: bool) -> None:
    with pytest.raises(NovaCacheError) as error:
        redis_client.client_from_url(
            "redis://user:private-value@localhost/2?socket_timeout=private-value",
            asynchronous=asynchronous,
        )
    assert str(error.value) == "Cannot initialize Redis client from the supplied URL."
    assert error.value.__context__ is None
    assert error.value.__cause__ is None


@pytest.mark.parametrize("asynchronous", [False, True])
def test_missing_redis_support_reports_installable_extra(
    asynchronous: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redis_client, "aioredis" if asynchronous else "redis", None)
    with pytest.raises(NovaCacheError) as error:
        redis_client.client_from_url("redis://localhost", asynchronous=asynchronous)
    assert str(error.value) == "Redis support requires django-nova[redis]."

    get_client = (
        redis_client.get_async_redis_client if asynchronous else redis_client.get_redis_client
    )
    get_pool = redis_client._get_async_pool if asynchronous else redis_client._get_sync_pool
    for factory in (get_pool, get_client):
        with pytest.raises(NovaCacheError) as error:
            factory()
        assert str(error.value).endswith("pip install 'django-nova[redis]'")


class _BorrowedClient:
    """A handle equal to the underlying client without ownership of its pool."""

    def __init__(self, wrapped: object) -> None:
        self.wrapped = wrapped
        self.close = MagicMock()
        self.aclose = AsyncMock()

    def __eq__(self, other: object) -> bool:
        return other is self or other is self.wrapped


@pytest.mark.parametrize("reset", [False, True])
async def test_injected_handles_never_disconnect_former_shared_pools(
    reset: bool, caplog: pytest.LogCaptureFixture
) -> None:
    sync = redis_client.get_redis_client()
    asynchronous = redis_client.get_async_redis_client()
    borrowed_sync = _BorrowedClient(sync)
    borrowed_async = _BorrowedClient(asynchronous)
    with (
        patch.object(sync.connection_pool, "disconnect") as sync_disconnect,
        patch.object(asynchronous.connection_pool, "disconnect") as async_disconnect,
    ):
        if reset:
            redis_client.reset_redis_clients()
        redis_client.set_sync_redis_client(borrowed_sync)
        redis_client.set_async_redis_client(borrowed_async)
        redis_client.close_redis_clients()
        await redis_client.aclose_redis_clients()
        borrowed_sync.close.assert_called_once_with()
        borrowed_async.aclose.assert_awaited_once_with()
        sync_disconnect.assert_not_called()
        async_disconnect.assert_not_called()
        assert not any(
            record.name == redis_client.__name__ and record.levelno >= logging.WARNING
            for record in caplog.records
        )


async def test_equal_replacements_survive_shutdown_in_progress() -> None:
    sync = redis_client.get_redis_client()
    asynchronous = redis_client.get_async_redis_client()
    next_sync = _BorrowedClient(sync)
    next_async = _BorrowedClient(asynchronous)
    with (
        patch.object(
            sync.connection_pool,
            "disconnect",
            side_effect=lambda: redis_client.set_sync_redis_client(next_sync),
        ),
        patch.object(
            asynchronous.connection_pool,
            "disconnect",
            side_effect=lambda: redis_client.set_async_redis_client(next_async),
        ),
    ):
        redis_client.close_redis_clients()
        await redis_client.aclose_redis_clients()
    assert redis_client.get_redis_client() is next_sync
    assert redis_client.get_async_redis_client() is next_async
    redis_client.reset_redis_clients()


async def test_reinstalling_same_singletons_preserves_ownership_and_reports_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sync = redis_client.get_redis_client()
    asynchronous = redis_client.get_async_redis_client()
    redis_client.set_sync_redis_client(sync)
    redis_client.set_async_redis_client(asynchronous)
    caplog.clear()
    with (
        patch.object(sync.connection_pool, "disconnect") as sync_disconnect,
        patch.object(asynchronous.connection_pool, "disconnect") as async_disconnect,
        caplog.at_level("INFO", logger=redis_client.__name__),
    ):
        for _ in range(2):
            redis_client.close_redis_clients()
            await redis_client.aclose_redis_clients()
        sync_disconnect.assert_called_once_with()
        async_disconnect.assert_awaited_once_with()
    for kind, event in zip(("Sync", "Async"), _client_events(caplog), strict=True):
        assert event.levelno == logging.INFO
        assert event.getMessage().startswith(f"{kind} Redis ")
        assert "closed" in event.getMessage()


async def test_unavailable_legacy_close_keeps_owned_async_pool_for_recovery(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pool = SimpleNamespace(disconnect=AsyncMock())
    client = SimpleNamespace(connection_pool=pool)
    monkeypatch.setattr(
        redis_client, "aioredis", SimpleNamespace(Redis=MagicMock(return_value=client))
    )
    monkeypatch.setattr(redis_client, "_get_async_pool", lambda: pool)
    assert redis_client.get_async_redis_client() is client
    await redis_client.aclose_redis_clients()
    assert redis_client.get_async_redis_client() is client
    pool.disconnect.assert_not_called()
    assert "aclose()" in caplog.text
    client.close = AsyncMock()
    await redis_client.aclose_redis_clients()
    client.close.assert_awaited_once_with()
    pool.disconnect.assert_awaited_once_with()


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_concurrent_first_use_retains_only_one_pool(asynchronous: bool) -> None:
    """Release all callers just after they have observed an empty singleton."""
    backend = AsyncRedisCacheBackend if asynchronous else RedisCacheBackend
    factory = "_get_async_pool" if asynchronous else "_get_sync_pool"
    ready = Barrier(4, timeout=10)
    with (
        patch.object(redis_client.logger, "info", side_effect=lambda *_: ready.wait()),
        patch.object(redis_client, factory, wraps=getattr(redis_client, factory)) as make_pool,
        ThreadPoolExecutor(max_workers=ready.parties) as executor,
    ):
        retained = list(executor.map(lambda _: backend(), range(ready.parties)))

    make_pool.assert_called_once_with()
    first = retained[0]._client
    assert all(cache._client is first for cache in retained)
    with patch.object(first.connection_pool, "disconnect") as disconnect:
        if asynchronous:
            await redis_client.aclose_redis_clients()
            await redis_client.aclose_redis_clients()
            disconnect.assert_awaited_once_with()
        else:
            redis_client.close_redis_clients()
            redis_client.close_redis_clients()
            disconnect.assert_called_once_with()


def test_sync_factory_starts_fresh_while_old_pool_disconnects() -> None:
    first = redis_client.get_redis_client()
    entered, release = Event(), Event()

    def disconnect() -> None:
        entered.set()
        release.wait(timeout=10)

    with (
        patch.object(first.connection_pool, "disconnect", side_effect=disconnect) as close,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        closing = executor.submit(redis_client.close_redis_clients)
        try:
            assert entered.wait(timeout=10)
            redis_client.close_redis_clients()
            replacement = redis_client.get_redis_client()
            assert replacement is not first
            assert not closing.done()
        finally:
            release.set()
        closing.result(timeout=10)
        close.assert_called_once_with()
    assert redis_client.get_redis_client() is replacement
    with patch.object(replacement.connection_pool, "disconnect") as disconnect_new:
        redis_client.close_redis_clients()
        disconnect_new.assert_called_once_with()


@pytest.mark.parametrize("fail", [False, True])
async def test_async_factory_starts_fresh_while_old_pool_disconnects(fail: bool) -> None:
    first = redis_client.get_async_redis_client()
    entered, release = asyncio.Event(), asyncio.Event()

    async def disconnect() -> None:
        entered.set()
        await release.wait()
        if fail:
            raise OSError("old disconnect failed")

    with patch.object(first.connection_pool, "disconnect", side_effect=disconnect) as close:
        closing = asyncio.create_task(redis_client.aclose_redis_clients())
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            await asyncio.wait_for(redis_client.aclose_redis_clients(), timeout=10)
            replacement = redis_client.get_async_redis_client()
        finally:
            release.set()
        if fail:
            with pytest.raises(OSError, match="old disconnect failed"):
                await closing
        else:
            await closing
        close.assert_awaited_once_with()
    assert replacement is not first
    assert redis_client.get_async_redis_client() is replacement
    with patch.object(replacement.connection_pool, "disconnect") as disconnect_new:
        await redis_client.aclose_redis_clients()
        disconnect_new.assert_awaited_once_with()


async def test_cancelled_async_shutdown_allows_retry() -> None:
    client = redis_client.get_async_redis_client()
    entered = asyncio.Event()

    async def stall() -> None:
        entered.set()
        await asyncio.Future()

    with patch.object(client.connection_pool, "disconnect", side_effect=stall):
        closing = asyncio.create_task(redis_client.aclose_redis_clients())
        await asyncio.wait_for(entered.wait(), timeout=10)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing

    assert redis_client.get_async_redis_client() is client
    with patch.object(client.connection_pool, "disconnect") as retry:
        await redis_client.aclose_redis_clients()
        retry.assert_awaited_once_with()

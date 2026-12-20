"""
Unified Redis Client Infrastructure.

Provides process-wide connection pools for both Sync and Async contexts.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

from nova.conf import NovaSettings
from nova.core.exceptions import NovaCacheError

logger = logging.getLogger(__name__)

_sync_client: Any = None
_async_client: Any = None

# Redis(connection_pool=...) borrows the pool, including on redis-py 5.0.0.
# Keep ownership only for pools created by the singleton factories.
_owned_sync_pool: Any = None
_owned_async_pool: Any = None

try:
    import redis as _redis_module
except ImportError:
    _redis_module = None

try:
    import redis.asyncio as _aioredis_module
except ImportError:
    _aioredis_module = None

# Explicit Any aliases prevent Pyright from cascading None to module attributes.
redis: Any = _redis_module
aioredis: Any = _aioredis_module


def _from_url(
    factory: Callable[..., Any], url: object, config: NovaSettings, **options: Any
) -> Any:
    """Apply the same URL validation and error boundary to all Redis pools."""
    try:
        if not isinstance(url, str):
            raise TypeError("Expected a Redis URL")
        parsed = urlsplit(url)
        # A zero port would silently select the default port in redis-py.
        if parsed.scheme in {"redis", "rediss"} and parsed.port == 0:
            raise ValueError("Invalid Redis port")
        # redis-py silently falls back to DB 0 for a nonnumeric database path.
        if parsed.scheme in {"redis", "rediss"} and parsed.path not in ("", "/"):
            database = unquote(parsed.path.removeprefix("/"))
            if not database.isascii() or not database.isdecimal():
                raise ValueError("Invalid Redis database")
        # URL options override kwargs in redis-py. Even "False" can be a
        # truthy string, so remove every spelling of this key before parsing.
        # Keep raw values and the scheme delimiter (including unix:///).
        if parsed.query:
            query = "&".join(
                field
                for field in parsed.query.split("&")
                if unquote_plus(field.partition("=")[0]) != "decode_responses"
            )
            if query != parsed.query:
                url = url.partition("?")[0]
                if query:
                    url += f"?{query}"
        return factory(
            url,
            decode_responses=False,
            health_check_interval=config.redis_health_check_interval,
            max_connections=config.redis_max_connections,
            socket_timeout=config.redis_socket_timeout,
            socket_connect_timeout=config.redis_socket_connect_timeout,
            **options,
        )
    except (TypeError, ValueError, OSError):
        # Parser errors can contain credentials. Detach the original exception.
        pass
    raise NovaCacheError("Cannot initialize Redis client from the supplied URL.") from None


def _get_sync_pool() -> Any:
    """Create a synchronous Redis connection pool from Nova settings."""
    if redis is None:
        raise NovaCacheError(
            "Redis package is not installed. Install it via: pip install 'django-nova[redis]'"
        )

    # Django may have been configured after the first import of nova.conf.
    config = NovaSettings()
    return _from_url(
        redis.ConnectionPool.from_url,
        config.redis_url,
        config,
        retry_on_timeout=config.redis_retry_on_timeout,
    )


def _get_async_pool() -> Any:
    """Create an asynchronous Redis connection pool from Nova settings."""
    if aioredis is None:
        raise NovaCacheError(
            "Async redis package is not installed. Install it via: pip install 'django-nova[redis]'"
        )

    config = NovaSettings()
    return _from_url(
        aioredis.ConnectionPool.from_url,
        config.redis_url,
        config,
        retry_on_timeout=config.redis_retry_on_timeout,
    )


def client_from_url(url: str, *, asynchronous: bool = False) -> Any:
    """Create an independent lazy client without changing the process-wide pool."""
    module = aioredis if asynchronous else redis
    if module is None:
        raise NovaCacheError("Redis support requires django-nova[redis].")
    config = NovaSettings()
    return _from_url(
        module.Redis.from_url,
        url,
        config,
    )


def get_redis_client() -> Any:
    """Return the process-wide singleton synchronous Redis client."""
    global _sync_client, _owned_sync_pool

    if _sync_client is not None:
        return _sync_client

    if redis is None:
        raise NovaCacheError(
            "Redis package is not installed. Install it via: pip install 'django-nova[redis]'"
        )

    logger.info("Initializing global Sync Redis client.")

    pool = _get_sync_pool()
    _sync_client = redis.Redis(connection_pool=pool)
    _owned_sync_pool = pool

    return _sync_client


def get_async_redis_client() -> Any:
    """Return the process-wide singleton asynchronous Redis client."""
    global _async_client, _owned_async_pool

    if _async_client is not None:
        return _async_client

    if aioredis is None:
        raise NovaCacheError(
            "Async redis package is not installed. Install it via: pip install 'django-nova[redis]'"
        )

    logger.info("Initializing global Async Redis client.")

    pool = _get_async_pool()
    _async_client = aioredis.Redis(connection_pool=pool)
    _owned_async_pool = pool

    return _async_client


def set_sync_redis_client(client: Any | None) -> None:
    """
    Override the global sync Redis client.

    Intended for tests, health checks, and controlled shutdown.
    """
    global _sync_client, _owned_sync_pool
    if client is not _sync_client:
        _owned_sync_pool = None
    _sync_client = client


def set_async_redis_client(client: Any | None) -> None:
    """
    Override the global async Redis client.

    Intended for tests, health checks, and controlled shutdown.
    """
    global _async_client, _owned_async_pool
    if client is not _async_client:
        _owned_async_pool = None
    _async_client = client


def reset_redis_clients() -> None:
    """Reset both process-wide Redis client references."""
    set_sync_redis_client(None)
    set_async_redis_client(None)


def close_redis_clients() -> None:
    """
    Gracefully close the global synchronous Redis client.

    Async clients are intentionally not closed here. Use
    ``aclose_redis_clients()`` from an async lifecycle boundary.

    The function is idempotent and isolates synchronous close failures
    so application shutdown is not interrupted by Redis cleanup errors.
    """
    client, pool = _sync_client, _owned_sync_pool

    if client is None:
        return

    try:
        close_method = getattr(client, "close", None)

        if close_method is None:
            logger.warning("Sync Redis client does not provide a close() method.")
            return

        try:
            close_method()
        finally:
            if pool is not None:
                pool.disconnect()

        logger.info("Sync Redis client closed.")
    except Exception:
        logger.error("Error closing Sync Redis client.")
    finally:
        if _sync_client is client:
            set_sync_redis_client(None)


async def aclose_redis_clients() -> None:
    """
    Gracefully close the global asynchronous Redis client.

    The client reference is cleared only after a successful close.
    If closing fails, the reference is preserved so callers can retry
    cleanup or perform explicit recovery.
    """
    client, pool = _async_client, _owned_async_pool

    if client is None:
        return

    close_method = getattr(client, "aclose", None)
    if close_method is None and pool is not None:
        # redis-py 5.0.0 exposed only an awaitable close().
        close_method = getattr(client, "close", None)

    if close_method is None:
        logger.warning("Async Redis client does not provide an aclose() method.")
        return

    try:
        result = close_method()

        if inspect.isawaitable(result):
            await result
        if pool is not None:
            await pool.disconnect()
    except Exception:
        logger.error("Error closing Async Redis client.")
        raise
    else:
        if _async_client is client:
            set_async_redis_client(None)
        logger.info("Async Redis client closed.")

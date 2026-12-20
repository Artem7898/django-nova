"""Transport failures must not export payloads through exceptions or formatted logs."""

import logging
import traceback
from unittest.mock import AsyncMock, MagicMock

import pytest
from redis.exceptions import RedisError

from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from nova.cache.generation import GenerationUnavailableError
from nova.cache.queryset_cache import QuerySetCache
from nova.core.exceptions import NovaCacheError
from tests.cache.test_queryset_cache_failure_recovery import QueryStub

MARKER = "synthetic-redis-private"
OPERATIONS = [
    ("get", "get", ("k",)),
    ("set", "set", ("k", 1)),
    ("delete", "delete", ("k",)),
    ("clear", "scan", ()),
    ("get_many", "mget", (["k"],)),
    ("set_many", "pipeline", ({"k": 1},)),
    ("delete_many", "delete", (["k"],)),
]


def assert_detached(error):
    assert MARKER not in str(error)
    assert MARKER not in repr((error.args, vars(error)))
    assert MARKER not in "".join(traceback.format_exception(error))
    assert error.__cause__ is error.__context__ is None


@pytest.mark.parametrize(("method", "command", "args"), OPERATIONS)
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_redis_command_errors_are_private(method, command, args, asynchronous):
    client = MagicMock()
    error = RedisError(MARKER)
    action = AsyncMock if asynchronous and command != "pipeline" else MagicMock
    failed = action(side_effect=error)
    setattr(client, command, failed)
    with pytest.raises(NovaCacheError) as caught:
        if asynchronous:
            await getattr(AsyncRedisCacheBackend(client=client), method)(*args)
        else:
            getattr(RedisCacheBackend(client=client), method)(*args)
    failed.assert_called_once()
    assert_detached(caught.value)


@pytest.mark.parametrize("failure", [RedisError, OSError])
@pytest.mark.parametrize("method", ["get_generation", "get_generations", "rotate_generation"])
def test_redis_metadata_errors_are_private(method, failure):
    client = MagicMock()
    writer = MagicMock()
    failed = {
        "get_generation": client.get,
        "get_generations": client.mget,
        "rotate_generation": writer.write,
    }[method]
    failed.side_effect = failure(MARKER)
    backend = RedisCacheBackend(client=client, generation_writer=writer)
    scope = ("scope",) if method == "get_generations" else "scope"
    with pytest.raises(GenerationUnavailableError) as caught:
        getattr(backend, method)(scope)
    failed.assert_called_once()
    assert_detached(caught.value)


def test_redis_generation_warning_and_rotation_logs_are_private(caplog):
    client = MagicMock()
    client.mget.side_effect = RedisError(MARKER)
    writer = MagicMock()
    writer.write.side_effect = RedisError(MARKER)
    cache = QuerySetCache(backend=RedisCacheBackend(client=client, generation_writer=writer))
    with caplog.at_level(logging.WARNING, logger="nova.cache.queryset_cache"):
        assert cache.get(QueryStub()) is None
        assert cache.get_or_set(QueryStub()) == [1]
        assert cache.invalidate_model("tests.record") == 0
    assert client.mget.call_count == 2
    writer.write.assert_called_once()
    records = [r for r in caplog.records if r.name == "nova.cache.queryset_cache"]
    assert [r.levelname for r in records] == ["WARNING", "WARNING", "ERROR"]
    assert MARKER not in caplog.text
    assert all(r.exc_info is None for r in records)
    assert all(MARKER not in logging.Formatter().format(r) for r in records)

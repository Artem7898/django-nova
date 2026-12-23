"""A failed task cannot depend on optional exception metadata."""

import asyncio

import pytest

from nova.tasks.backends.asyncio_backend import AsyncioBackend


class ProxyError(Exception):
    @property
    def __class__(self):
        raise RuntimeError("Class metadata unavailable")


class ProxyTimeoutError(TimeoutError):
    @property
    def __class__(self):
        raise RuntimeError("Class metadata unavailable")


@pytest.mark.parametrize(
    ("error", "category"), [(ProxyError, "Exception"), (ProxyTimeoutError, "TimeoutError")]
)
async def test_exception_metadata_cannot_stop_the_worker(error, category):
    backend = AsyncioBackend(max_concurrent=1)

    async def fail():
        raise error()

    async def succeed():
        return "next"

    await backend.start()
    try:
        failed_id = backend.submit(fail, max_retries=1, retry_delay=0)
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        failed = backend.get_status(failed_id)
        assert failed.status == "FAILED"
        assert failed.attempts == 2
        assert failed.error == category
        assert failed.finished_at is not None
        next_id = backend.submit(succeed)
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        assert backend.get_status(next_id).result == "next"
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)

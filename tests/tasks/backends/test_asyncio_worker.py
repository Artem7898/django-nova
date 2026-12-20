"""Behavior of a single asyncio worker across attempts and queued jobs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from contextvars import ContextVar
from typing import Any

import pytest

from nova.tasks.backends.asyncio_backend import AsyncioBackend


@pytest.mark.parametrize("fail_in_wrapper", [False, True])
async def test_wrapper_and_coroutine_share_only_their_attempt_context(
    fail_in_wrapper: bool,
) -> None:
    backend = AsyncioBackend(max_concurrent=1)
    tenant = ContextVar("tenant", default="unset")
    tenant.set("caller")
    seen: list[str] = []

    async def read_tenant() -> str:
        return tenant.get()

    async def handle() -> str:
        if len(seen) == 1:
            raise ValueError("retry after awaiting")
        return tenant.get()

    def wrapper() -> Coroutine[Any, Any, str]:
        seen.append(tenant.get())
        tenant.set("wrapped")
        if fail_in_wrapper and len(seen) == 1:
            raise ValueError("retry before awaiting")
        return handle()

    wrapped = backend.submit(wrapper, max_retries=1, retry_delay=0)
    neighbor = backend.submit(read_tenant)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)

    assert seen == ["unset", "unset"]
    assert backend.get_result(neighbor) == "unset"
    assert backend.get_result(wrapped) == "wrapped"
    assert tenant.get() == "caller"


@pytest.mark.parametrize("retries", [0, 1])
async def test_logging_failure_preserves_retry_policy_and_worker(
    monkeypatch: pytest.MonkeyPatch, retries: int
) -> None:
    levels: list[int] = []

    class BrokenHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            levels.append(record.levelno)
            raise OSError("log sink unavailable")

    logger = logging.Logger("broken", level=logging.WARNING)
    logger.addHandler(BrokenHandler())
    monkeypatch.setattr("nova.tasks.backends.asyncio_backend.logger", logger)

    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    calls = 0

    async def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("first attempt failed")
        return "ok"

    await backend.start()
    try:
        first = backend.submit(flaky, max_retries=retries, retry_delay=0)
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        assert levels == [logging.WARNING if retries else logging.ERROR]
        assert not backend._workers[0].done()
        result = backend.get_status(first)
        assert result is not None and result.finished_at is not None
        assert result.attempts == calls == 1 + retries
        assert result.status == ("SUCCESS" if retries else "FAILED")
        assert result.error == (None if retries else "ValueError")
        next_job = backend.submit(flaky)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(next_job) == "ok"

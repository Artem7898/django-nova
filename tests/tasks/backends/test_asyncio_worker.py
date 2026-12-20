"""Behavior of a single asyncio worker across attempts and queued jobs."""

from __future__ import annotations

import asyncio
import gc
import logging
import weakref
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import pytest

from nova.core import context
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


class _Marker:
    """An object whose lifetime can be observed without retaining it."""


async def test_idle_worker_releases_startup_context() -> None:
    backend = AsyncioBackend(max_concurrent=1)
    request = _Marker()
    request_ref = weakref.ref(request)
    with context.new_context(request=request):
        await backend.start()
    del request
    try:
        gc.collect()
        assert request_ref() is None
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)


async def test_idle_worker_releases_payload_and_expired_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr("nova.tasks.backends.asyncio_backend.monotonic", lambda: now)
    backend = AsyncioBackend(max_concurrent=1, result_ttl=10)

    async def process(payload: _Marker) -> _Marker:
        return _Marker()

    payload = _Marker()
    payload_ref = weakref.ref(payload)
    job = backend.submit(process, payload)
    del payload
    await backend.start()
    try:
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        result_ref = weakref.ref(backend.get_result(job))
        assert result_ref() is not None
        now += 10
        assert backend.get_status(job) is None
        gc.collect()
        assert (payload_ref(), result_ref()) == (None, None)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ("display_name", "display_name"),
        (ValueError("unavailable"), "unknown"),
        (None, "unknown"),
        (42, "unknown"),
    ],
)
async def test_worker_uses_one_safe_name_for_submission_and_retries(
    monkeypatch: pytest.MonkeyPatch, metadata: object, expected: str
) -> None:
    spans: list[tuple[str, object]] = []

    @contextmanager
    def observe(name: str, **attributes: object) -> Iterator[None]:
        spans.append((name, attributes["task_name"]))
        yield None

    class Work:
        reads = 0
        attempts = 0

        @property
        def __name__(self) -> object:
            self.reads += 1
            if self.reads > 1:
                raise ValueError("already read")
            if isinstance(metadata, Exception):
                raise metadata
            return metadata

        async def __call__(self) -> str:
            self.attempts += 1
            if self.attempts == 1:
                raise ValueError("retry")
            return "done"

    async def neighbor() -> str:
        return "ok"

    monkeypatch.setattr("nova.tasks.backends.asyncio_backend.nova_span", observe)
    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    work = Work()
    job = backend.submit(work, max_retries=1, retry_delay=0)
    await backend.start()
    try:
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        result = backend.get_status(job)
        assert result is not None and result.status == "SUCCESS"
        assert result.result == "done"
        assert result.finished_at is not None
        assert result.attempts == work.attempts == 2
        assert not backend._workers[0].done()
        other = backend.submit(neighbor)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)

    assert backend.get_result(other) == "ok"
    assert work.reads == 1
    assert spans == [
        ("nova.task.submit", expected),
        ("nova.task.execute", expected),
        ("nova.task.execute", expected),
        ("nova.task.submit", "neighbor"),
        ("nova.task.execute", "neighbor"),
    ]

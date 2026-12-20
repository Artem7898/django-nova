"""Observable worker behavior at retry, shutdown and capacity boundaries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from nova.tasks.backends import asyncio_backend
from nova.tasks.backends.asyncio_backend import AsyncioBackend

type Spans = list[tuple[str, dict[str, object]]]


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Spans:
    recorded: Spans = []

    @contextmanager
    def record(name: str, **attributes: object) -> Iterator[SimpleNamespace]:
        recorded.append((name, attributes))
        yield SimpleNamespace(set_attribute=attributes.__setitem__)

    monkeypatch.setattr(asyncio_backend, "nova_span", record)
    return recorded


async def test_retry_counters_match_tracing_and_logs_between_attempts(
    spans: Spans, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend = AsyncioBackend(max_concurrent=1)
    now = 10.0
    snapshots: list[tuple[float, str, int, str | None]] = []
    calls = 0

    async def fail() -> None:
        nonlocal now, calls
        now += 0.125
        calls += 1
        if calls <= 3:
            raise ValueError("private detail")

    async def observe_wait(delay: float) -> None:
        result = backend.get_status(job)
        assert result is not None and result.finished_at is None
        snapshots.append((delay, result.status, result.attempts, result.error))

    monkeypatch.setattr(asyncio_backend, "time", SimpleNamespace(perf_counter=lambda: now))
    monkeypatch.setattr(asyncio, "sleep", observe_wait)
    job = backend.submit(fail, delay=0.25, max_retries=2, retry_delay=0.5)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)

    assert snapshots == [
        (0.25, "PENDING", 0, None),
        (0.5, "RETRYING", 1, "ValueError"),
        (0.5, "RETRYING", 2, "ValueError"),
    ]
    final = backend.get_status(job)
    assert final is not None and final.status == "FAILED"
    assert final.attempts == calls == 3
    assert final.finished_at is not None
    common = {"task_id": job, "task_name": "fail", "task.execution_time_ms": 125.0}
    assert spans[1:] == [
        ("nova.task.execute", {**common, "task.status": "RETRYING", "task.attempt": 1}),
        ("nova.task.execute", {**common, "task.status": "RETRYING", "task.attempt": 2}),
        ("nova.task.execute", {**common, "task.status": "FAILED", "task.attempts": 3}),
    ]
    assert [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == asyncio_backend.__name__
    ] == [
        (logging.WARNING, f"Task {job} failed, retrying 1/2"),
        (logging.WARNING, f"Task {job} failed, retrying 2/2"),
        (logging.ERROR, f"Task {job} failed permanently after 3 attempts"),
    ]


async def test_submission_spans_only_include_positive_options(spans: Spans) -> None:
    class Work:
        async def __call__(self) -> None:
            pass

    backend = AsyncioBackend(max_concurrent=1)
    normal = backend.submit(Work())
    delayed = backend.submit(Work(), delay=0.01, max_retries=1)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)

    assert spans[:2] == [
        ("nova.task.submit", {"task_name": "unknown", "task.id": normal}),
        (
            "nova.task.submit",
            {
                "task_name": "unknown",
                "task.id": delayed,
                "task.delay_seconds": 0.01,
                "task.max_retries": 1,
            },
        ),
    ]
    for (_, attributes), job in zip(spans[2:], [normal, delayed], strict=True):
        assert attributes["task_name"] == "unknown"
        assert attributes["task_id"] == job
        assert attributes["task.status"] == "SUCCESS"


async def test_default_limits_at_capacity_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(asyncio_backend, "monotonic", lambda: now)
    backend = AsyncioBackend()

    async def echo(value: int) -> int:
        return value

    first = [backend.submit(echo, i) for i in range(1000)]
    with pytest.raises(asyncio.QueueFull):
        backend.submit(echo, 1000)
    await backend.start()
    try:
        assert len(backend._workers) == 4
    finally:
        await asyncio.wait_for(backend.stop(), timeout=10)
    assert [backend.get_result(job) for job in first] == list(range(1000))

    last = backend.submit(echo, 1000)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert sum(backend.get_status(job) is None for job in first) == 1
    now = 3599.75
    assert backend.get_result(last) == 1000
    now = 3600
    assert backend.get_status(last) is None


@pytest.mark.parametrize(
    ("option", "bad_value", "reason"),
    [
        ("max_concurrent", 0, "greater than 0"),
        ("max_pending", True, "greater than 0"),
        ("max_results", 1.5, "greater than 0"),
        ("result_ttl", float("inf"), "finite and greater than 0"),
    ],
)
def test_invalid_limit_diagnostics(option: str, bad_value: float, reason: str) -> None:
    with pytest.raises(ValueError) as caught:
        AsyncioBackend(**{option: bad_value})
    assert str(caught.value) == f"{option} must be {reason}"


@pytest.mark.parametrize(("limit", "ttl"), [(1, None), (None, 0.5), (None, None)])
async def test_independent_limits_across_restarts(
    limit: int | None, ttl: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 0.0
    monkeypatch.setattr(asyncio_backend, "monotonic", lambda: now)
    backend = AsyncioBackend(max_concurrent=1, max_pending=2, max_results=limit, result_ttl=ttl)

    async def job() -> int:
        return 1

    for _ in range(2):
        first, second = backend.submit(job), backend.submit(job)
        with pytest.raises(asyncio.QueueFull):
            backend.submit(job)
        await backend.start()
        await asyncio.wait_for(backend.stop(), timeout=2)
        assert (backend.get_status(first) is None) == (limit == 1)
        assert backend.get_result(second) == 1
        now += 0.5
        assert (backend.get_status(second) is None) == (ttl is not None)


async def test_retry_cancellation_clears_error_and_isolates_completion_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = ContextVar("request", default="empty")
    request.set("caller")
    callback_contexts: list[str] = []
    waiting = asyncio.Event()

    class ObservedBackend(AsyncioBackend):
        async def _worker(self) -> None:
            request.set("worker")
            await super()._worker()

        def _worker_done(self, worker: asyncio.Task[None]) -> None:
            callback_contexts.append(request.get())
            super()._worker_done(worker)

    async def retry_wait(seconds: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    async def fail() -> None:
        raise ValueError

    monkeypatch.setattr(asyncio, "sleep", retry_wait)
    backend = ObservedBackend(max_concurrent=1)
    job = backend.submit(fail, max_retries=1)
    await backend.start()
    try:
        worker = backend._workers[0]
        await asyncio.wait_for(waiting.wait(), timeout=2)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(worker), timeout=2)
        assert callback_contexts == ["empty"]
        assert backend._workers == [worker]
        result = backend.get_status(job)
        assert result is not None and result.status == "CANCELLED"
        assert result.attempts == 1
        assert result.error is None
        assert result.finished_at is not None
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)


async def test_stop_keeps_admission_closed_until_worker_cleanup_finishes() -> None:
    cleaning = asyncio.Event()
    release = asyncio.Event()

    class SlowCleanupBackend(AsyncioBackend):
        async def _worker(self) -> None:
            try:
                await super()._worker()
            finally:
                cleaning.set()
                await release.wait()

    backend = SlowCleanupBackend(max_concurrent=1)
    backend.submit(asyncio.sleep, 0)
    await backend.start()
    stop = asyncio.create_task(backend.stop())
    try:
        await asyncio.wait_for(cleaning.wait(), timeout=2)
        assert not stop.done()
        with pytest.raises(RuntimeError, match=r"^AsyncioBackend is stopping$"):
            backend.submit(asyncio.sleep, 0)
    finally:
        release.set()
        await asyncio.wait_for(stop, timeout=2)


@pytest.mark.parametrize("broken_attribute", [None, "task.status", "task.attempts"])
async def test_failed_retry_wait_reports_completed_attempts_even_if_tracing_fails(
    monkeypatch: pytest.MonkeyPatch, broken_attribute: str | None
) -> None:
    backend = AsyncioBackend(max_concurrent=1)
    waits: list[float] = []
    attempts = 0
    attributes: list[dict[str, object]] = []
    failures: list[str] = []

    @contextmanager
    def observe(name: str, **values: object) -> Iterator[SimpleNamespace]:
        if name == "nova.task.execute":
            attributes.append(values)

        def record(key: str, value: object) -> None:
            values[key] = value
            if key == broken_attribute and (value == "FAILED" or key == "task.attempts"):
                failures.append(key)
                raise RuntimeError("trace unavailable")

        yield SimpleNamespace(set_attribute=record)

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise OSError("private timer failure")

    async def timeout() -> None:
        nonlocal attempts
        attempts += 1
        raise TimeoutError("private handler failure")

    async def neighbor() -> str:
        return "ok"

    monkeypatch.setattr(asyncio_backend, "nova_span", observe)
    monkeypatch.setattr(asyncio, "sleep", wait)
    job = backend.submit(timeout, max_retries=3, retry_delay=0.25)
    await backend.start()
    try:
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        assert not backend._workers[0].done()
        other = backend.submit(neighbor)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)

    assert waits == [0.25, 0.25]
    result = backend.get_status(job)
    assert result is not None and result.finished_at is not None
    assert result.status == "FAILED" and result.error == "OSError"
    assert result.attempts == attempts == 2
    first, last, following = attributes
    assert first["task_id"] == last["task_id"] == job
    assert first["task.status"] == "RETRYING"
    assert last["task.status"] == result.status
    assert last["task.attempts"] == result.attempts
    assert "private" not in repr(attributes)
    assert failures == ([broken_attribute] if broken_attribute else [])
    assert following["task_id"] == other
    assert backend.get_result(other) == "ok"


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("max_retries", float("inf"), TypeError),
        ("max_retries", 1.0, TypeError),
        ("max_retries", -1, ValueError),
        ("delay", float("nan"), ValueError),
        ("retry_delay", float("nan"), ValueError),
        ("retry_delay", True, TypeError),
    ],
)
async def test_invalid_options_never_emit_submission_or_execution_spans(
    spans: Spans, name: str, value: float, error: type[Exception]
) -> None:
    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    with pytest.raises(error, match=rf"^{name} "):
        backend.submit(asyncio.sleep, 0, **{name: value})
    assert not spans
    accepted = backend.submit(asyncio.sleep, 0, max_retries=0, delay=0, retry_delay=0)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    submission, execution = spans
    assert submission[1]["task.id"] == execution[1]["task_id"] == accepted
    assert execution[1]["task.status"] == "SUCCESS"

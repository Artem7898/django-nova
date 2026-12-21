"""Admission and delay handling for the asyncio backend."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nova.tasks.backends.asyncio_backend import AsyncioBackend
from nova.tasks.engine import NovaTaskEngine


async def test_invalid_retry_count_cannot_publish_an_untracked_job() -> None:
    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    effects: list[str] = []

    async def effect(label: str) -> None:
        effects.append(label)

    await backend.start()
    try:
        options: dict[str, Any] = {"max_retries": "2"}
        with pytest.raises(TypeError):
            backend.submit(effect, "rejected", **options)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)
    assert effects == []

    accepted = backend.submit(effect, "accepted", delay=0, retry_delay=0, max_retries=0)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert effects == ["accepted"]
    status = backend.get_status(accepted)
    assert status is not None and status.status == "SUCCESS"


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("max_retries", -1, ValueError),
        ("max_retries", 1.5, TypeError),
        ("max_retries", True, TypeError),
        ("max_retries", None, TypeError),
        ("max_retries", "2", TypeError),
        *[
            (option, invalid, expected)
            for option in ("delay", "retry_delay")
            for invalid, expected in [
                (-0.01, ValueError),
                (float("nan"), ValueError),
                (float("inf"), ValueError),
                (float("-inf"), ValueError),
                (10**400, ValueError),
                ("1", TypeError),
                (None, TypeError),
                (False, TypeError),
            ]
        ],
    ],
)
def test_invalid_schedule_is_rejected_before_publication(
    name: str, value: Any, error: type[Exception]
) -> None:
    backend = AsyncioBackend(max_pending=1)
    with pytest.raises(error, match=name):
        backend.submit(asyncio.sleep, 0, **{name: value})
    assert backend._results == {}
    assert backend._queue.empty()
    assert backend.get_status(backend.submit(asyncio.sleep, 0)) is not None


@pytest.mark.parametrize("initial", [True, False])
async def test_wait_failure_is_terminal_and_releases_worker_and_capacity(
    monkeypatch: pytest.MonkeyPatch, initial: bool
) -> None:
    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    runs: list[str] = []

    async def broken_sleep(seconds: float) -> None:
        raise OSError("private detail")

    async def fail() -> None:
        runs.append("failed")
        raise ValueError("temporary")

    async def neighbor() -> str:
        return "ok"

    monkeypatch.setattr(asyncio, "sleep", broken_sleep)
    failed = backend.submit(fail, delay=1 if initial else 0, max_retries=2, retry_delay=1)
    await backend.start()
    try:
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        status = backend.get_status(failed)
        assert status is not None and status.status == "FAILED"
        assert status.finished_at is not None
        assert (status.started_at is None) == initial
        assert status.error == "OSError"
        assert status.attempts == len(runs) == (0 if initial else 1)
        assert not backend._workers[0].done()
        other = backend.submit(neighbor)
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)

    assert backend.get_result(other) == "ok"


@pytest.mark.parametrize("limit", [True, False, 1.0, 1.5, float("nan"), "2", None])
def test_invalid_worker_count_rejected_before_engine_can_accept_jobs(limit: Any) -> None:
    with pytest.raises(ValueError, match="max_concurrent"):
        NovaTaskEngine(max_concurrent=limit)

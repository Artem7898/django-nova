"""Contract and behavior tests for the in-process Asyncio task backend.

The tests intentionally separate:

1. Backend-agnostic TaskBackend semantics.
2. Asyncio-specific execution guarantees.

Philosophy:
    Application code depends on TaskBackend semantics, not on the concrete
    execution engine underneath.

The backend implementation is therefore tested through observable behavior,
not through its internal queue implementation.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

import pytest

from nova.tasks.backends.asyncio_backend import AsyncioBackend
from nova.tasks.backends.protocol import TaskBackend, TaskFunc
from nova.tasks.models import TaskResult


@dataclass(frozen=True, slots=True)
class TaskBackendExpectation:
    """Configuration for a concrete task backend contract."""

    target: str
    factory: Callable[[], TaskBackend]


class TaskBackendContract:
    """Architectural contract shared by Nova task backends.

    The tests verify observable semantics rather than implementation details.

    Philosophy:
        Application code depends on TaskBackend semantics, not on the
        concrete execution engine underneath.
    """

    expectation: TaskBackendExpectation

    def create_backend(self) -> TaskBackend:
        """Return a fresh, isolated backend instance."""
        return self.expectation.factory()

    @staticmethod
    async def _wait_until(
        predicate: Callable[[], bool],
        *,
        timeout: float = 2.0,
        interval: float = 0.005,
    ) -> None:
        """Wait until a synchronous predicate becomes true.

        A bounded wait keeps async contract tests deterministic and prevents
        an implementation failure from turning into an infinite test.
        """
        deadline = time.monotonic() + timeout

        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError("Timed out waiting for task state")
            await asyncio.sleep(interval)

    @staticmethod
    def _run(coro: Awaitable[Any]) -> Any:
        """Run an async test operation without requiring pytest-asyncio."""
        return asyncio.run(coro)

    async def _execute_and_stop(
        self,
        backend: TaskBackend,
        task_id: str,
    ) -> TaskResult:
        """Wait for a task to reach a terminal state and stop the backend."""
        try:
            await self._wait_until(
                lambda: (
                    (status := backend.get_status(task_id)) is not None
                    and status.status in {"SUCCESS", "FAILED"}
                ),
            )
        finally:
            await backend.stop()

        result = backend.get_status(task_id)
        assert result is not None
        return result

    # ------------------------------------------------------------------
    # Protocol / structural contract
    # ------------------------------------------------------------------

    def test_backend_implements_protocol(self) -> None:
        backend = self.create_backend()

        assert isinstance(backend, TaskBackend)

    def test_backend_can_start_and_stop(self) -> None:
        backend = self.create_backend()

        self._run(self._start_and_stop(backend))

    async def _start_and_stop(self, backend: TaskBackend) -> None:
        await backend.start()
        await backend.stop()

    # ------------------------------------------------------------------
    # Submission lifecycle
    # ------------------------------------------------------------------

    def test_submit_returns_task_id_and_pending_result(self) -> None:
        async def task() -> str:
            return "ok"

        backend = self.create_backend()

        task_id = backend.submit(cast(TaskFunc, task))

        assert isinstance(task_id, str)
        assert task_id

        status = backend.get_status(task_id)

        assert status is not None
        assert isinstance(status, TaskResult)
        assert status.id == task_id
        assert status.status == "PENDING"
        assert status.attempts == 0

    def test_unknown_task_status_returns_none(self) -> None:
        backend = self.create_backend()

        assert backend.get_status("does-not-exist") is None

    def test_unknown_task_result_returns_none(self) -> None:
        backend = self.create_backend()

        assert backend.get_result("does-not-exist") is None

    # ------------------------------------------------------------------
    # Successful execution
    # ------------------------------------------------------------------

    def test_successful_task_has_unified_result(self) -> None:
        async def task() -> dict[str, Any]:
            return {"status": "ok", "value": 42}

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(cast(TaskFunc, task))

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.id == task_id
            assert result.status == "SUCCESS"
            assert result.result == {"status": "ok", "value": 42}
            assert result.error is None
            assert result.attempts == 1
            assert result.started_at is not None
            assert result.finished_at is not None
            assert result.finished_at >= result.started_at

            assert backend.get_result(task_id) == {
                "status": "ok",
                "value": 42,
            }

        self._run(scenario())

    # ------------------------------------------------------------------
    # Failure semantics
    # ------------------------------------------------------------------

    def test_failed_task_exposes_error_without_leaking_exception(self) -> None:
        async def task() -> None:
            raise ValueError("contract failure")

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(cast(TaskFunc, task))

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.id == task_id
            assert result.status == "FAILED"
            assert result.result is None
            assert result.error == "ValueError"
            assert "contract failure" not in result.model_dump_json()
            assert result.attempts == 1
            assert result.started_at is not None
            assert result.finished_at is not None

            assert backend.get_result(task_id) is None

        self._run(scenario())

    # ------------------------------------------------------------------
    # Retry semantics
    # ------------------------------------------------------------------

    def test_retry_eventually_succeeds(self) -> None:
        attempts = 0

        async def task() -> str:
            nonlocal attempts
            attempts += 1

            if attempts < 3:
                raise RuntimeError(f"temporary failure #{attempts}")

            return "recovered"

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(
                cast(TaskFunc, task),
                max_retries=2,
                retry_delay=0.01,
            )

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "SUCCESS"
            assert result.result == "recovered"
            assert result.error is None
            assert "temporary failure" not in result.model_dump_json()
            assert result.attempts == 3
            assert attempts == 3

        self._run(scenario())

    def test_retry_exhaustion_produces_failed_result(self) -> None:
        attempts = 0

        async def task() -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("permanent failure")

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(
                cast(TaskFunc, task),
                max_retries=2,
                retry_delay=0.01,
            )

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "FAILED"
            assert result.result is None
            assert result.error == "RuntimeError"
            assert "permanent failure" not in result.model_dump_json()
            assert result.attempts == 3
            assert attempts == 3

        self._run(scenario())

    def test_zero_retries_means_single_attempt(self) -> None:
        attempts = 0

        async def task() -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("no retry")

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(
                cast(TaskFunc, task),
                max_retries=0,
            )

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "FAILED"
            assert result.attempts == 1
            assert attempts == 1

        self._run(scenario())

    # ------------------------------------------------------------------
    # Delay semantics
    # ------------------------------------------------------------------

    def test_delay_is_applied_before_execution(self) -> None:
        started_at: float | None = None

        async def task() -> str:
            nonlocal started_at
            started_at = time.monotonic()
            return "delayed"

        delay = 0.05
        backend = self.create_backend()

        async def scenario() -> None:
            submitted_at = time.monotonic()

            task_id = backend.submit(
                cast(TaskFunc, task),
                delay=delay,
            )

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "SUCCESS"
            assert result.result == "delayed"
            assert started_at is not None

            elapsed = started_at - submitted_at

            assert elapsed >= delay * 0.8

        self._run(scenario())

    # ------------------------------------------------------------------
    # Argument forwarding
    # ------------------------------------------------------------------

    def test_positional_and_keyword_arguments_are_preserved(self) -> None:
        async def task(
            first: int,
            second: int,
            *,
            multiplier: int,
        ) -> int:
            return (first + second) * multiplier

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(
                cast(TaskFunc, task),
                2,
                3,
                multiplier=4,
            )

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "SUCCESS"
            assert result.result == 20
            assert result.attempts == 1

        self._run(scenario())

    # ------------------------------------------------------------------
    # Result metadata
    # ------------------------------------------------------------------

    def test_result_metadata_has_consistent_lifecycle(self) -> None:
        async def task() -> str:
            await asyncio.sleep(0)
            return "done"

        backend = self.create_backend()

        async def scenario() -> None:
            task_id = backend.submit(cast(TaskFunc, task))

            pending = backend.get_status(task_id)

            assert pending is not None
            assert pending.status == "PENDING"
            assert pending.started_at is None
            assert pending.finished_at is None
            assert pending.attempts == 0

            await backend.start()

            result = await self._execute_and_stop(backend, task_id)

            assert result.status == "SUCCESS"
            assert result.started_at is not None
            assert result.finished_at is not None
            assert result.finished_at >= result.started_at
            assert result.attempts == 1

        self._run(scenario())

    # ------------------------------------------------------------------
    # Backend isolation
    # ------------------------------------------------------------------

    def test_each_backend_instance_has_isolated_task_state(self) -> None:
        async def task() -> str:
            return "isolated"

        backend_a = self.create_backend()
        backend_b = self.create_backend()

        async def scenario() -> None:
            task_id = backend_a.submit(cast(TaskFunc, task))

            assert backend_a.get_status(task_id) is not None
            assert backend_b.get_status(task_id) is None

            await backend_a.start()

            result = await self._execute_and_stop(backend_a, task_id)

            assert result.status == "SUCCESS"
            assert backend_b.get_status(task_id) is None

            await backend_b.stop()

        self._run(scenario())


class TestAsyncioBackendContract(TaskBackendContract):
    """Concrete contract binding for Nova's Asyncio backend."""

    expectation = TaskBackendExpectation(
        target="AsyncioBackend",
        factory=lambda: AsyncioBackend(max_concurrent=2),
    )

    def create_backend(self) -> TaskBackend:
        return self.expectation.factory()


# ======================================================================
# Asyncio-specific behavioral contracts
# ======================================================================


@pytest.mark.parametrize("max_concurrent", [1, 2, 4])
def test_asyncio_backend_respects_valid_worker_configuration(
    max_concurrent: int,
) -> None:
    """The configured worker count must be reflected in the running backend."""
    backend = AsyncioBackend(max_concurrent=max_concurrent)

    async def scenario() -> None:
        await backend.start()

        try:
            assert len(backend._workers) == max_concurrent
        finally:
            await backend.stop()

    asyncio.run(scenario())


def test_asyncio_backend_executes_multiple_tasks_without_result_cross_talk() -> None:
    """Multiple submitted tasks must retain independent results."""
    backend = AsyncioBackend(max_concurrent=2)

    async def task(value: int) -> dict[str, int]:
        await asyncio.sleep(0.01)
        return {"value": value}

    async def scenario() -> None:
        task_ids = [backend.submit(cast(TaskFunc, task), value) for value in (1, 2, 3, 4)]

        await backend.start()

        try:
            await TaskBackendContract._wait_until(
                lambda: all(
                    (status := backend.get_status(task_id)) is not None
                    and status.status == "SUCCESS"
                    for task_id in task_ids
                ),
            )
        finally:
            await backend.stop()

        results = [backend.get_result(task_id) for task_id in task_ids]

        assert results == [
            {"value": 1},
            {"value": 2},
            {"value": 3},
            {"value": 4},
        ]

    asyncio.run(scenario())


def test_asyncio_backend_respects_concurrency_limit() -> None:
    """At most max_concurrent tasks may execute simultaneously."""
    max_concurrent = 2
    backend = AsyncioBackend(max_concurrent=max_concurrent)

    active = 0
    maximum_active = 0

    async def task() -> str:
        nonlocal active, maximum_active

        active += 1
        maximum_active = max(maximum_active, active)

        await asyncio.sleep(0.05)

        active -= 1
        return "done"

    async def scenario() -> None:
        task_ids = [backend.submit(cast(TaskFunc, task)) for _ in range(6)]

        await backend.start()

        try:
            await TaskBackendContract._wait_until(
                lambda: all(
                    (status := backend.get_status(task_id)) is not None
                    and status.status == "SUCCESS"
                    for task_id in task_ids
                ),
            )
        finally:
            await backend.stop()

        assert maximum_active == max_concurrent

        for task_id in task_ids:
            result = backend.get_status(task_id)
            assert result is not None
            assert result.status == "SUCCESS"

    asyncio.run(scenario())


def test_asyncio_backend_stop_waits_for_queued_work() -> None:
    """stop() must not discard tasks already accepted by the backend."""
    backend = AsyncioBackend(max_concurrent=1)
    completed: list[int] = []

    async def task(value: int) -> int:
        await asyncio.sleep(0.01)
        completed.append(value)
        return value

    async def scenario() -> None:
        task_ids = [backend.submit(cast(TaskFunc, task), value) for value in (1, 2, 3)]

        await backend.start()

        await backend.stop()

        assert completed == [1, 2, 3]

        for task_id, expected in zip(task_ids, (1, 2, 3), strict=True):
            result = backend.get_status(task_id)

            assert result is not None
            assert result.status == "SUCCESS"
            assert result.result == expected

    asyncio.run(scenario())


def test_asyncio_backend_retry_does_not_reapply_initial_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Initial delay applies once; retries use retry_delay independently."""
    backend = AsyncioBackend(max_concurrent=1)

    attempts = 0
    waits: list[float] = []
    timestamps: list[float] = []
    sleep = asyncio.sleep

    async def record_wait(seconds: float) -> None:
        await sleep(seconds)
        waits.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", record_wait)

    initial_delay = 0.08
    retry_delay = 0.02

    async def task() -> str:
        nonlocal attempts

        attempts += 1
        timestamps.append(time.monotonic())

        if attempts == 1:
            raise RuntimeError("temporary failure")

        return "recovered"

    async def scenario() -> None:
        submitted_at = time.monotonic()
        task_id = backend.submit(
            cast(TaskFunc, task),
            delay=initial_delay,
            max_retries=1,
            retry_delay=retry_delay,
        )

        await backend.start()

        try:
            await asyncio.wait_for(backend._queue.join(), timeout=2)

            result = backend.get_status(task_id)

            assert result is not None
            assert result.status == "SUCCESS"
            assert result.result == "recovered"
            assert result.attempts == 2
            assert attempts == 2
            assert waits == [initial_delay, retry_delay]
            assert len(timestamps) == 2
            assert timestamps[0] - submitted_at >= initial_delay * 0.8
            assert timestamps[1] - timestamps[0] >= retry_delay * 0.8
        finally:
            await backend.stop()

    asyncio.run(scenario())


def test_asyncio_backend_start_and_stop_without_tasks_is_safe() -> None:
    """An idle backend must support a clean start/stop lifecycle."""
    backend = AsyncioBackend(max_concurrent=2)

    async def scenario() -> None:
        await backend.start()
        await backend.stop()

    asyncio.run(scenario())


#
# Lifecycle hardening
#


@pytest.mark.parametrize("max_concurrent", [0, -1])
def test_asyncio_backend_rejects_invalid_max_concurrent(
    max_concurrent: int,
) -> None:
    """Worker pool size must be strictly positive."""
    with pytest.raises(ValueError, match="max_concurrent"):
        AsyncioBackend(max_concurrent=max_concurrent)


def test_asyncio_backend_start_is_idempotent() -> None:
    """
    Starting an already started backend must not create duplicate workers.

    The configured max_concurrent value is an upper bound on the worker pool,
    not a multiplier applied on every start() call.
    """
    backend = AsyncioBackend(max_concurrent=2)

    async def scenario() -> None:
        await backend.start()

        first_workers = tuple(backend._workers)

        await backend.start()

        second_workers = tuple(backend._workers)

        try:
            assert len(first_workers) == 2
            assert len(second_workers) == 2
            assert second_workers == first_workers
            assert all(not worker.done() for worker in second_workers)
        finally:
            await backend.stop()

    asyncio.run(scenario())


def test_asyncio_backend_stop_waits_for_workers_to_finish() -> None:
    """
    stop() must leave no worker task pending.

    This verifies that shutdown is a real lifecycle transition rather than
    merely issuing Task.cancel() and returning immediately.
    """
    backend = AsyncioBackend(max_concurrent=2)

    async def scenario() -> None:
        await backend.start()

        workers = tuple(backend._workers)

        assert workers
        assert all(not worker.done() for worker in workers)

        await backend.stop()

        assert all(worker.done() for worker in workers)

    asyncio.run(scenario())


def test_asyncio_backend_worker_cancellation_is_clean() -> None:
    """
    Cancelling a worker must not leak a pending asyncio Task.

    The worker's queue bookkeeping must also remain balanced so that shutdown
    can complete without hanging.
    """
    backend = AsyncioBackend(max_concurrent=1)

    async def scenario() -> None:
        await backend.start()

        worker = backend._workers[0]

        worker.cancel()

        with pytest.raises(asyncio.CancelledError):
            await worker

        assert worker.done()
        assert worker.cancelled()

    asyncio.run(scenario())


def test_backend_restarts_in_new_event_loop_and_retains_results() -> None:
    backend = AsyncioBackend(max_concurrent=1)

    async def echo(value: int) -> int:
        return value

    async def run(value: int) -> str:
        await backend.start()
        task_id = backend.submit(echo, value)
        await asyncio.wait_for(backend.stop(), timeout=2)
        assert backend.get_result(task_id) == value
        return task_id

    first = asyncio.run(run(1))
    asyncio.run(run(2))
    assert backend.get_result(first) == 1


async def test_shutdown_rejects_new_work_until_drained() -> None:
    backend = AsyncioBackend(max_concurrent=1)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked() -> str:
        entered.set()
        await release.wait()
        return "finished"

    await backend.start()
    first = backend.submit(blocked)
    await asyncio.wait_for(entered.wait(), timeout=2)
    stopping = asyncio.create_task(backend.stop())
    await asyncio.sleep(0)
    try:
        with pytest.raises(RuntimeError, match="stopping"):
            backend.submit(blocked)
        with pytest.raises(RuntimeError, match="stopping"):
            await backend.start()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(stopping, backend.stop()), timeout=2)
    assert backend.get_result(first) == "finished"

    second = backend.submit(blocked)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(second) == "finished"


async def test_handler_cancellation_is_terminal_and_keeps_worker_available() -> None:
    backend = AsyncioBackend(max_concurrent=1)

    async def cancel_self() -> None:
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        await asyncio.sleep(0)

    async def next_job() -> str:
        return "done"

    await backend.start()
    worker = backend._workers[0]
    job = backend.submit(cancel_self, max_retries=1)
    await asyncio.wait_for(backend._queue.join(), timeout=2)
    result = backend.get_status(job)
    assert result is not None
    assert result.status == "CANCELLED"
    assert result.attempts == 1
    assert result.finished_at is not None
    assert not worker.done()
    other = backend.submit(next_job)
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(other) == "done"


async def test_worker_cancelled_during_delay_balances_drain_and_preserves_queue() -> None:
    backend = AsyncioBackend(max_concurrent=1)

    async def echo(value: int) -> int:
        return value

    delayed = backend.submit(echo, 1, delay=60)
    next_job = backend.submit(echo, 2)
    await backend.start()
    worker = backend._workers[0]
    await TaskBackendContract._wait_until(lambda: backend._queue.qsize() == 1)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    result = backend.get_status(delayed)
    assert result is not None
    assert result.status == "CANCELLED"
    assert result.attempts == 0
    assert result.started_at is None
    assert result.finished_at is not None
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(next_job) == 2


@pytest.mark.parametrize(
    "failing_attribute",
    ["task.status", "task.execution_time_ms", "task.id"],
)
async def test_span_failure_never_repeats_a_successful_effect(
    monkeypatch: pytest.MonkeyPatch, failing_attribute: str
) -> None:
    from contextlib import contextmanager

    effects: list[str] = []
    failures: list[str] = []

    class BrokenSpan:
        def set_attribute(self, name: str, value: object) -> None:
            if name == failing_attribute and not failures:
                failures.append(name)
                raise RuntimeError("tracing unavailable")

    @contextmanager
    def fake_span(*args: object, **kwargs: object):
        yield BrokenSpan()

    monkeypatch.setattr("nova.tasks.backends.asyncio_backend.nova_span", fake_span)

    async def effect() -> str:
        effects.append("saved")
        return "ok"

    backend = AsyncioBackend(max_concurrent=1)
    await backend.start()
    try:
        task_id = backend.submit(effect, max_retries=1, retry_delay=0)
        await asyncio.wait_for(backend._queue.join(), timeout=2)
        assert not backend._workers[0].done()
    finally:
        await asyncio.wait_for(backend.stop(), timeout=2)

    assert failures == [failing_attribute]
    assert effects == ["saved"]
    result = backend.get_status(task_id)
    assert result is not None
    assert result.status == "SUCCESS"
    assert result.attempts == 1
    assert result.result == "ok"
    assert result.error is None


async def test_each_attempt_has_fresh_context_even_when_started_with_bindings() -> None:
    from nova.core import context

    seen: list[object] = []
    backend = AsyncioBackend(max_concurrent=1)

    async def job() -> None:
        seen.append(context.get("tenant"))
        context.bind(tenant="inside")
        if len(seen) == 1:
            raise ValueError("retry me")

    with context.new_context(tenant="outside"):
        await backend.start()
        backend.submit(job, max_retries=1, retry_delay=0)
        backend.submit(job)
        await asyncio.wait_for(backend.stop(), timeout=2)
        assert context.get("tenant") == "outside"
    assert seen == [None, None, None]


async def test_pending_limit_includes_running_and_retrying_jobs() -> None:
    backend = AsyncioBackend(max_concurrent=1, max_pending=1)
    entered = asyncio.Event()
    release = asyncio.Event()
    attempts = 0

    async def job() -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ValueError("retry me")
        entered.set()
        await release.wait()
        return attempts

    task_id = backend.submit(job, max_retries=1, retry_delay=0)
    with pytest.raises(asyncio.QueueFull):
        backend.submit(job)
    await backend.start()
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        with pytest.raises(asyncio.QueueFull):
            backend.submit(job)
    finally:
        release.set()
        await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(task_id) == 2

    again = backend.submit(job)
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(again) == 3


async def test_completed_results_have_independent_count_and_ttl_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = AsyncioBackend(max_concurrent=1, max_results=2, result_ttl=10)
    now = 100.0
    monkeypatch.setattr("nova.tasks.backends.asyncio_backend.monotonic", lambda: now)

    async def echo(value: int) -> int:
        return value

    first, second, third = (backend.submit(echo, value) for value in (1, 2, 3))
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_status(first) is None
    assert backend.get_result(second) == 2
    assert backend.get_result(third) == 3

    pending = backend.submit(echo, 4)
    now += 10
    assert backend.get_result(second) is None
    assert backend.get_status(third) is None
    assert backend.get_status(pending) is not None
    await backend.start()
    await asyncio.wait_for(backend.stop(), timeout=2)
    assert backend.get_result(pending) == 4


@pytest.mark.parametrize("option", ["max_pending", "max_results", "result_ttl"])
def test_limits_must_be_positive(option: str) -> None:
    with pytest.raises(ValueError, match=option):
        AsyncioBackend(**{option: 0})

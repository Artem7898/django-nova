"""In-process Asyncio Task Backend with Retries and Delays."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from contextlib import suppress
from contextvars import Context
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from time import monotonic
from typing import TYPE_CHECKING, Any

from nova.core.tracing import SpanAttribute, nova_span, set_span_error
from nova.tasks.backends.protocol import TaskFunc
from nova.tasks.models import TaskResult

if TYPE_CHECKING:
    from opentelemetry.trace import Span

logger = logging.getLogger(__name__)


def _task_name(func: TaskFunc) -> str:
    """Read optional user metadata only at submission, outside the worker."""
    with suppress(Exception):
        name = getattr(func, "__name__", None)
        if type(name) is str and name:
            return name
    return "unknown"


def _task_error_category(exc: Exception) -> str:
    """Avoid rendering user exceptions or disclosing dynamic class names."""
    for category in (TimeoutError, OSError, ValueError, TypeError, LookupError, RuntimeError):
        if issubclass(type(exc), category):
            return category.__name__
    return "Exception"


def _set_attribute(span: Span | None, name: str, value: SpanAttribute) -> None:
    """Telemetry is best-effort, including after a task has been accepted."""
    if span is not None:
        with suppress(Exception):
            span.set_attribute(name, value)


def _positive_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _retry_count(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("max_retries must be an integer")
    count = int(value)
    if count < 0:
        raise ValueError("max_retries must be non-negative")
    return count


def _delay_seconds(name: str, value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise TypeError(f"{name} must be an int or float")
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be finite") from None
    if not isfinite(seconds) or seconds < 0:
        raise ValueError(f"{name} must be finite and non-negative")
    return seconds


async def _wait_for_delay(seconds: float, result: TaskResult, span: Span | None = None) -> bool:
    """A failed wait ends this job without counting an extra attempt."""
    try:
        await asyncio.sleep(seconds)
    except Exception as exc:
        result.status = "FAILED"
        result.error = _task_error_category(exc)
        set_span_error(span, result.error)
        _set_attribute(span, "task.status", result.status)
        _set_attribute(span, "task.attempts", result.attempts)
        return False
    return True


@dataclass
class _TaskPayload:
    """Internal structure to pass task metadata through the queue."""

    task_id: str
    task_name: str
    func: TaskFunc
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    delay: float = 0.0
    max_retries: int = 0
    retry_delay: float = 1.0
    attempts: int = 0

    async def invoke(self) -> Any:
        """Run even the synchronous part of a wrapper in the attempt's task."""
        return await self.func(*self.args, **self.kwargs)


class AsyncioBackend:
    """Executes tasks using a local asyncio queue, supporting retries and delays."""

    def __init__(
        self,
        max_concurrent: int = 4,
        *,
        max_pending: int | None = 1000,
        max_results: int | None = 1000,
        result_ttl: float | None = 3600,
    ) -> None:
        if not _positive_count(max_concurrent):
            raise ValueError("max_concurrent must be greater than 0")

        if max_pending is not None and not _positive_count(max_pending):
            raise ValueError("max_pending must be greater than 0")
        if max_results is not None and not _positive_count(max_results):
            raise ValueError("max_results must be greater than 0")
        if result_ttl is not None and (not isfinite(result_ttl) or result_ttl <= 0):
            raise ValueError("result_ttl must be finite and greater than 0")

        self._max_pending = max_pending
        self._max_results = max_results
        self._result_ttl = result_ttl
        self._pending = 0
        self._completed: deque[tuple[float, str]] = deque()
        self._queue: asyncio.Queue[_TaskPayload] = asyncio.Queue()
        self._results: dict[str, TaskResult] = {}
        self._max_concurrent = max_concurrent
        self._workers: list[asyncio.Task[None]] = []
        self._stopping: asyncio.Task[None] | None = None

    async def _worker(self) -> None:
        while True:
            payload: _TaskPayload = await self._queue.get()
            result = self._results[payload.task_id]

            try:
                await self._execute(payload, result)
            except asyncio.CancelledError:
                if result.status == "RUNNING":
                    result.attempts = payload.attempts + 1
                result.status = "CANCELLED"
                result.error = None
                # User code runs as a child task. Its own cancellation is
                # terminal for this job only. Honour cancellation of the worker.
                worker = asyncio.current_task()
                if worker is not None and worker.cancelling():
                    raise
            finally:
                if result.status != "RETRYING":
                    result.finished_at = datetime.now(UTC)
                    self._pending -= 1
                    if self._max_results is not None or self._result_ttl is not None:
                        self._completed.append((monotonic(), payload.task_id))
                        self._prune_results()
                self._queue.task_done()
                # The next queue.get() may suspend this frame indefinitely.
                del payload, result

    def _prune_results(self) -> None:
        if not self._completed:
            return
        now = monotonic()
        while self._completed:
            finished, task_id = self._completed[0]
            expired = self._result_ttl is not None and now - finished >= self._result_ttl
            over_limit = self._max_results is not None and len(self._completed) > self._max_results
            if not (expired or over_limit):
                break
            self._completed.popleft()
            del self._results[task_id]

    async def _execute(self, payload: _TaskPayload, result: TaskResult) -> None:
        if (
            payload.attempts == 0
            and payload.delay > 0
            and not await _wait_for_delay(payload.delay, result)
        ):
            return

        result.status = "RUNNING"
        result.error = None
        if result.started_at is None:
            result.started_at = datetime.now(UTC)

        with nova_span(
            "nova.task.execute", task_id=payload.task_id, task_name=payload.task_name
        ) as span:
            start_exec = time.perf_counter()
            try:
                res = await asyncio.create_task(payload.invoke())
            except Exception as exc:
                result.error = _task_error_category(exc)
                # Each execution span describes one attempt, even on retry.
                set_span_error(span, result.error)
                if payload.attempts < payload.max_retries:
                    payload.attempts += 1
                    result.attempts = payload.attempts
                    result.status = "RETRYING"

                    _set_attribute(span, "task.status", "RETRYING")
                    _set_attribute(span, "task.attempt", payload.attempts)

                    with suppress(Exception):
                        logger.warning(
                            "Task %s failed, retrying %d/%d",
                            payload.task_id,
                            payload.attempts,
                            payload.max_retries,
                        )

                    if await _wait_for_delay(payload.retry_delay, result, span):
                        self._queue.put_nowait(payload)
                else:
                    result.status = "FAILED"
                    result.attempts = payload.attempts + 1
                    _set_attribute(span, "task.status", "FAILED")
                    _set_attribute(span, "task.attempts", payload.attempts + 1)
                    with suppress(Exception):
                        logger.error(
                            "Task %s failed permanently after %d attempts",
                            payload.task_id,
                            payload.max_retries + 1,
                        )
            else:
                result.status = "SUCCESS"
                result.result = res
                result.attempts = payload.attempts + 1
                _set_attribute(span, "task.status", "SUCCESS")
            finally:
                exec_time = (time.perf_counter() - start_exec) * 1000
                _set_attribute(span, "task.execution_time_ms", exec_time)

    def _check_not_stopping(self) -> None:
        if self._stopping is not None:
            raise RuntimeError("AsyncioBackend is stopping")

    async def start(self) -> None:
        self._check_not_stopping()
        if not self._workers:
            self._workers = [self._new_worker() for _ in range(self._max_concurrent)]

    def _new_worker(self) -> asyncio.Task[None]:
        # Do not inherit request bindings from the caller of start(). Each
        # child task then gets its own copy of the worker's tracing context.
        worker = asyncio.create_task(self._worker(), context=Context())
        worker.add_done_callback(self._worker_done, context=Context())
        return worker

    def _worker_done(self, worker: asyncio.Task[None]) -> None:
        # An externally cancelled worker must not strand already queued work.
        # Normal shutdown only cancels workers once the queue has drained.
        if worker.cancelled() and not self._queue.empty():
            self._replace_cancelled_workers()

    def _replace_cancelled_workers(self) -> None:
        for index, worker in enumerate(self._workers):
            if worker.cancelled():
                self._workers[index] = self._new_worker()

    async def stop(self) -> None:
        if not self._workers:
            return

        # Concurrent callers share the drain. Cancelling one waiter must
        # neither abandon accepted work nor reopen admission mid-shutdown.
        if self._stopping is None:
            self._stopping = asyncio.create_task(self._drain())
        await asyncio.shield(self._stopping)

    async def _drain(self) -> None:
        await self._queue.join()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)

        self._workers.clear()
        # Queue waiters bind to an event loop. A later start may use another.
        self._queue = asyncio.Queue()
        self._stopping = None

    def submit(
        self,
        func: TaskFunc,
        *args: Any,
        delay: float = 0.0,
        max_retries: int = 0,
        retry_delay: float = 1.0,
        **kwargs: Any,
    ) -> str:
        self._check_not_stopping()
        max_retries = _retry_count(max_retries)
        delay = _delay_seconds("delay", delay)
        retry_delay = _delay_seconds("retry_delay", retry_delay)
        task_name = _task_name(func)
        self._prune_results()
        # Count accepted jobs, including those between attempts. A bounded
        # queue alone can fill before a retry is ready to rejoin it.
        if self._max_pending is not None and self._pending >= self._max_pending:
            raise asyncio.QueueFull
        task_id = uuid.uuid4().hex

        with nova_span("nova.task.submit", task_name=task_name) as span:
            self._results[task_id] = TaskResult(id=task_id)

            payload = _TaskPayload(
                task_id=task_id,
                task_name=task_name,
                func=func,
                args=args,
                kwargs=kwargs,
                delay=delay,
                max_retries=max_retries,
                retry_delay=retry_delay,
            )

            self._pending += 1
            self._queue.put_nowait(payload)
            self._replace_cancelled_workers()
            _set_attribute(span, "task.id", task_id)
            if delay > 0:
                _set_attribute(span, "task.delay_seconds", delay)
            if max_retries > 0:
                _set_attribute(span, "task.max_retries", max_retries)

        return task_id

    def get_status(self, task_id: str) -> TaskResult | None:
        self._prune_results()
        return self._results.get(task_id)

    def get_result(self, task_id: str) -> Any:
        result = self.get_status(task_id)
        if result and result.status == "SUCCESS":
            return result.result
        return None

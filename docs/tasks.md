# Background tasks

The default task backend executes async functions in the current process.
Start the shared engine during application startup and stop it during shutdown.
Both methods are coroutines and must be awaited.

```python
import asyncio

from nova import nova_task
from nova.tasks.engine import get_engine


async def main() -> None:
    engine = get_engine()
    completed = asyncio.Event()

    @nova_task(name="demo.greet")
    async def greet(person: str) -> None:
        print(f"Hello, {person}!")
        completed.set()

    await engine.start()
    try:
        task_id = await greet("Nova")
        print(f"Submitted: {task_id}")
        await asyncio.wait_for(completed.wait(), timeout=5)
    finally:
        await engine.stop()


if __name__ == "__main__":
    asyncio.run(main())
```

Awaiting `greet()` submits the task and returns its ID. It does not wait for the
function's business result. The decorator uses `get_engine()`, so starting an
unrelated `NovaTaskEngine()` instance does not start the decorator's engine.
`engine.get_status(task_id)` exposes the current result/status when available.

The default backend accepts work before startup. While `stop()` drains accepted
work, `submit()` and `start()` raise `RuntimeError`. Concurrent calls to `stop()`
share the drain. Once it finishes, you can start the same backend again, even in
a new event loop. Completed results remain available across restarts.

A handler that raises `asyncio.CancelledError` or cancels its own task ends with
status `CANCELLED` and a completion timestamp. Cancellation does not trigger a
retry or stop the worker. Cancellation during the initial delay counts as zero
attempts. To bound how long shutdown blocks your caller, use
`await asyncio.wait_for(engine.stop(), timeout=5)`. A timeout leaves the backend
draining accepted work. You can await `stop()` again to observe completion.

Only handler failures enter the retry policy. Ordinary errors from tracing
attributes cannot trigger a retry, kill a worker or hide an accepted task ID.
Handlers should still be idempotent when using retries, because a handler can
raise after performing an external side effect.

Each worker starts with an empty Python context. Each attempt runs in its own
task. Pass any needed [request metadata](context.md) explicitly in the payload.

For long-running applications, set positive limits on `AsyncioBackend` or pass
them to `NovaTaskEngine` when constructing the default backend. For example,
`NovaTaskEngine(max_pending=100, max_results=500, result_ttl=600)` accepts up
to 100 outstanding jobs including delayed, running and retrying jobs.
`submit()` raises `asyncio.QueueFull` at capacity. The backend keeps the 500 most
recently finished results for up to 600 seconds each. Expiry is checked on
submission, completion and lookup. Evicted results are reported as unknown.
These limits default to `None` (unlimited) for compatibility.

The event in this example is process-local synchronization. It is not a durable
completion protocol. The default backend does not provide persistence across
process restarts; shutdown, retries, and failure handling must match your
application's needs. Installing the `tasks` extra does not create an external
worker. Blocking work should not run directly on the event loop.

The [dogfooding demo](quickstart.md) checks submission and completion separately.

::: nova.tasks.engine

::: nova.tasks.decorators

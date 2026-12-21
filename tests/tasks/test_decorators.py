from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from nova.tasks import decorators
from nova.tasks.engine import NovaTaskEngine

TaskFunc = Callable[..., Coroutine[Any, Any, Any]]


class StubTaskEngine:
    """Minimal engine double for testing the decorator boundary."""

    def __init__(self, task_id: str = "task-123") -> None:
        self.task_id = task_id
        self.calls: list[tuple[TaskFunc, tuple[object, ...], dict[str, object]]] = []

    def submit(
        self,
        func: TaskFunc,
        *args: object,
        **kwargs: object,
    ) -> str:
        self.calls.append((func, args, kwargs))
        return self.task_id


@pytest.mark.asyncio
async def test_nova_task_submits_original_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decorator must submit the original callable, not the wrapper."""

    engine = StubTaskEngine()
    original_called = False

    async def process(value: int) -> int:
        nonlocal original_called
        original_called = True
        return value * 2

    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    decorated = decorators.nova_task()(process)

    result = await decorated(21)

    assert result == "task-123"
    assert original_called is False

    assert len(engine.calls) == 1
    func, args, kwargs = engine.calls[0]

    assert func is process
    assert args == (21,)
    assert kwargs == {}


@pytest.mark.asyncio
async def test_nova_task_uses_engine_at_invocation_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Engine resolution happens when the decorated task is invoked.

    This keeps task registration independent from engine construction.
    """

    engine = StubTaskEngine()

    async def process(value: int) -> int:
        return value

    decorated = decorators.nova_task()(process)

    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    result = await decorated(10)

    assert result == "task-123"
    assert len(engine.calls) == 1


@pytest.mark.asyncio
async def test_nova_task_forwards_args_and_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positional and keyword arguments must cross the task boundary unchanged."""

    engine = StubTaskEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process(user_id: int, *, priority: str) -> None:
        return None

    decorated = decorators.nova_task()(process)

    result = await decorated(42, priority="high")

    assert result == "task-123"
    assert len(engine.calls) == 1

    func, args, kwargs = engine.calls[0]

    assert func is process
    assert args == (42,)
    assert kwargs == {"priority": "high"}


@pytest.mark.asyncio
async def test_nova_task_preserves_function_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """functools.wraps must preserve the public identity of the task."""

    engine = StubTaskEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process(value: int) -> int:
        """Process a value."""
        return value

    decorated = decorators.nova_task()(process)

    await decorated(1)

    assert decorated.__name__ == "process"
    assert decorated.__doc__ == "Process a value."


@pytest.mark.asyncio
async def test_nova_task_default_name_uses_function_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an explicit name, Nova must use the original function name."""

    engine = StubTaskEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process_order(order_id: int) -> None:
        return None

    decorated = decorators.nova_task()(process_order)

    await decorated(100)

    assert decorated._nova_task_name == "process_order"
    assert decorated._is_nova_task is True


@pytest.mark.asyncio
async def test_nova_task_explicit_name_overrides_function_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit Nova task name must override the Python function name."""

    engine = StubTaskEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process_order(order_id: int) -> None:
        return None

    decorated = decorators.nova_task("orders.process")(process_order)

    await decorated(100)

    assert decorated._nova_task_name == "orders.process"
    assert decorated._is_nova_task is True


@pytest.mark.asyncio
async def test_nova_task_returns_engine_task_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decorator must expose the backend-generated task identifier."""

    engine = StubTaskEngine(task_id="nova-task-42")
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process() -> None:
        return None

    decorated = decorators.nova_task()(process)

    result = await decorated()

    assert result == "nova-task-42"


@pytest.mark.asyncio
async def test_nova_task_does_not_execute_business_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Decorating a task must enqueue it rather than execute business logic.

    Actual execution belongs to the configured TaskBackend.
    """

    engine = StubTaskEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    state = {"executed": False}

    async def process() -> None:
        state["executed"] = True

    decorated = decorators.nova_task()(process)

    await decorated()

    assert state["executed"] is False
    assert len(engine.calls) == 1


@pytest.mark.asyncio
async def test_nova_task_propagates_engine_submission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Infrastructure submission errors must not be silently swallowed."""

    class FailingEngine(StubTaskEngine):
        def submit(
            self,
            func: TaskFunc,
            *args: object,
            **kwargs: object,
        ) -> str:
            raise RuntimeError("submission failed")

    engine = FailingEngine()
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def process() -> None:
        return None

    decorated = decorators.nova_task()(process)

    with pytest.raises(RuntimeError, match="submission failed"):
        await decorated()


async def test_declared_schedule_names_reach_handler_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)
    calls: list[tuple[str, int, float, float]] = []

    @decorators.nova_task(name="orders.deliver")
    async def deliver(
        order: str, max_retries: int = 0, retry_delay: float = 0, delay: float = 0
    ) -> None:
        calls.append((order, max_retries, retry_delay, delay))
        raise TimeoutError("confirmation lost")

    named = await deliver("named", max_retries=2, retry_delay=0.001, delay=0.002)
    positional = await deliver("positional", 2, 0.001, 0.002)
    assert calls == []
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)

    assert calls == [("named", 2, 0.001, 0.002), ("positional", 2, 0.001, 0.002)]
    for job in named, positional:
        status = engine.get_status(job)
        assert status is not None and (status.status, status.attempts) == ("FAILED", 1)


async def test_only_explicit_keyword_parameters_override_scheduling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)
    calls: list[tuple[str, dict[str, object]]] = []

    @decorators.nova_task()
    async def deliver(*, delay: str, **extras: object) -> str:
        calls.append((delay, extras))
        if len(calls) == 1:
            raise ValueError
        return "done"

    job = await deliver(delay="overnight", max_retries=1, retry_delay=0, priority="high")
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)

    assert calls == [("overnight", {"priority": "high"})] * 2
    status = engine.get_status(job)
    assert status is not None and (status.result, status.attempts) == ("done", 2)


async def test_positional_only_parameter_still_allows_named_retry_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)
    calls: list[int] = []

    @decorators.nova_task()
    async def send(max_retries: int, /) -> None:
        calls.append(max_retries)
        raise ValueError

    job = await send(5, max_retries=1, retry_delay=0)
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)

    assert calls == [5, 5]
    status = engine.get_status(job)
    assert status is not None and (status.status, status.attempts) == ("FAILED", 2)


async def test_catch_all_preserves_submit_method_keywords_and_retry_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)
    calls: list[list[tuple[str, str]]] = []

    @decorators.nova_task()
    async def handle(**payload: str) -> None:
        calls.append(list(payload.items()))
        if len(calls) == 1:
            raise TimeoutError

    payload = {"id": "order", "func": "lookup", "source": "api", "self": "client"}
    job = await handle(**payload, delay=0, max_retries=1, retry_delay=0)
    assert not calls
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)

    assert calls == [list(payload.items())] * 2
    result = engine.get_status(job)
    assert result is not None and (result.status, result.attempts) == ("SUCCESS", 2)


async def test_builtin_without_introspectable_signature_can_run_as_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    async def feed():
        yield "new order"

    consume = decorators.nova_task()(anext)
    stream = feed()
    job = await consume(stream)
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)
    await stream.aclose()
    result = engine.get_status(job)
    assert result is not None and result.result == "new order"


@pytest.mark.parametrize("error", [TypeError, ValueError, RuntimeError])
async def test_missing_signature_keeps_scheduler_options_out_of_payload(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    class Forward:
        @property
        def __signature__(self):
            raise error("signature unavailable")

        async def __call__(self, /, **payload):
            return payload

    submit = decorators.nova_task()(Forward())
    with pytest.raises(ValueError, match="delay"):
        await submit(func="rejected", delay=-1)
    job = await submit(func="refresh", self="device", delay=0, max_retries=1, retry_delay=0)
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)
    result = engine.get_status(job)
    assert result is not None and result.result == {"func": "refresh", "self": "device"}


def test_signature_fallback_still_rejects_non_callable_tasks() -> None:
    target: Any = 42
    with pytest.raises(TypeError):
        decorators.nova_task()(target)

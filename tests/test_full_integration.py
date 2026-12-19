from __future__ import annotations

import asyncio

import pytest

from nova.cache.invalidation import connect_invalidation
from nova.cache.queryset_cache import QuerySetCache
from nova.core.exceptions import NovaValidationError
from nova.tasks.engine import NovaTaskEngine
from tests.models import Lab


@pytest.mark.django_db(transaction=True)
def test_full_lifecycle():
    # 1. Validation blocks bad data
    lab = Lab(name="Lab-1", budget=-10)
    with pytest.raises(NovaValidationError):
        lab.save()

    # 2. Accepts good data
    lab.budget = 1000.0
    lab.save()
    assert lab.pk is not None

    # 3. Cache works
    cache = QuerySetCache[Lab]()
    connect_invalidation(Lab, cache=cache)

    res1 = cache.get_or_set(Lab.objects.filter(pk=lab.pk))
    res2 = cache.get_or_set(Lab.objects.filter(pk=lab.pk))
    assert res1[0].pk == res2[0].pk
    assert cache.stats["currsize"] == 1

    # 4. Invalidation works on save
    lab.save()
    assert cache.stats["currsize"] == 0


@pytest.mark.asyncio
async def test_task_engine():
    engine = NovaTaskEngine(max_concurrent=1)
    await engine.start()

    async def dummy_task(x: int) -> int:
        await asyncio.sleep(0.01)
        return x * 2

    task_id = engine.submit(dummy_task, 21)
    await asyncio.wait_for(engine.stop(), timeout=2)

    status = engine.get_status(task_id)
    assert status is not None
    assert status.status == "SUCCESS"
    assert status.result == 42


@pytest.mark.asyncio
async def test_task_delayed_execution(monkeypatch: pytest.MonkeyPatch):
    """Check PENDING halfway through the delay without racing the worker."""
    engine = NovaTaskEngine(max_concurrent=1)
    await engine.start()
    halfway = asyncio.Event()
    resume = asyncio.Event()
    sleep = asyncio.sleep
    loop = asyncio.get_running_loop()
    execution_time = None

    async def controlled_delay(seconds: float) -> None:
        assert seconds == 0.2
        await sleep(seconds / 2)
        halfway.set()
        await resume.wait()
        await sleep(seconds / 2)

    async def track_time_task():
        nonlocal execution_time
        execution_time = loop.time()
        return "done"

    monkeypatch.setattr(asyncio, "sleep", controlled_delay)
    start = loop.time()
    task_id = engine.submit(track_time_task, delay=0.2)
    try:
        await asyncio.wait_for(halfway.wait(), timeout=2)
        assert engine.get_status(task_id).status == "PENDING"
        assert execution_time is None
    finally:
        resume.set()
        await asyncio.wait_for(engine.stop(), timeout=2)
    assert engine.get_status(task_id).status == "SUCCESS"
    assert execution_time - start >= 0.19


@pytest.mark.asyncio
async def test_task_retry_mechanism():
    """We check that the task repeats in case of an error and marks the number of attempts."""
    engine = NovaTaskEngine(max_concurrent=1)
    await engine.start()

    attempt_counter = 0

    async def flaky_task():
        nonlocal attempt_counter
        attempt_counter += 1
        if attempt_counter < 3:
            raise ValueError("Not yet!")
        return "success"

    # We start with 2 retreats (3 attempts in total)
    task_id = engine.submit(flaky_task, max_retries=2, retry_delay=0.05)

    await asyncio.wait_for(engine.stop(), timeout=2)

    status = engine.get_status(task_id)
    assert status.status == "SUCCESS"
    assert status.result == "success"
    assert status.attempts == 3  # I made it on the third attempt


@pytest.mark.asyncio
async def test_task_permanent_failure():
    """We check that after running out of retries, the task crashes with FAILED."""
    engine = NovaTaskEngine(max_concurrent=1)
    await engine.start()

    async def bad_task():
        raise RuntimeError("Fatal error")

    task_id = engine.submit(bad_task, max_retries=1, retry_delay=0.05)

    await asyncio.wait_for(engine.stop(), timeout=2)

    status = engine.get_status(task_id)
    assert status.status == "FAILED"
    assert status.error == "RuntimeError"
    assert "Fatal error" not in status.model_dump_json()
    assert status.attempts == 2  # 1 original + 1 repeat

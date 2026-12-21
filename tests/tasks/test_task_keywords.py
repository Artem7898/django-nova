"""Check that explicit handler keywords survive dispatch through a bound submit method."""

import asyncio

import pytest

from nova.tasks import decorators
from nova.tasks.engine import NovaTaskEngine


@pytest.mark.asyncio
async def test_explicit_handler_keywords_that_match_submit_parameters(monkeypatch):
    engine = NovaTaskEngine(max_concurrent=1)
    monkeypatch.setattr(decorators, "get_engine", lambda: engine)

    @decorators.nova_task()
    async def handle(*, self: str, func: str) -> list[str]:
        return [self, func]

    task_id = await handle(self="selected-device", func="refresh")
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)
    status = engine.get_status(task_id)
    assert status is not None
    assert status.result == ["selected-device", "refresh"]

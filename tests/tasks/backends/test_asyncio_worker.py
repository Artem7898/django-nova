"""Behavior of a single asyncio worker across attempts and queued jobs."""

from __future__ import annotations

import asyncio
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

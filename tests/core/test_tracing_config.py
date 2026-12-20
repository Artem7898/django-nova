"""Runtime switches and the exported OpenTelemetry instrumentation contract."""

import asyncio
from unittest.mock import patch

import pytest
from django.test import override_settings
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from nova.core import tracing
from nova.tasks.engine import NovaTaskEngine


@pytest.fixture
def recorder():
    provider = TracerProvider()
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    try:
        with patch.object(tracing.trace, "get_tracer", side_effect=provider.get_tracer) as acquire:
            yield sink, acquire
    finally:
        provider.shutdown()


async def test_disable_tracing_at_call_time_for_sync_and_async_functions(recorder):
    sink, acquire = recorder

    @tracing.trace_model()
    def work():
        return 42

    @tracing.trace_task()
    async def scheduled():
        return work()

    with override_settings(NOVA_TRACING_ENABLED=False):
        with tracing.nova_span("manual") as span:
            assert span is None
            assert await scheduled() == 42
        with pytest.raises(ValueError, match="operation"), tracing.nova_span("error"):
            raise ValueError("operation")
        assert tracing.get_tracer() is None
        acquire.assert_not_called()
        assert sink.get_finished_spans() == ()

    with override_settings(NOVA_TRACING_ENABLED=True):
        assert await scheduled() == 42
    assert [s.name for s in sink.get_finished_spans()] == ["model.execute", "task.run"]


@pytest.mark.parametrize(
    ("decorate", "component", "action", "extra"),
    [
        (tracing.trace_model, "model", "execute", {}),
        (tracing.trace_cache, "cache", "get", {}),
        (tracing.trace_task, "task", "run", {}),
        (tracing.trace_validation, "validation", "validate", {"schema": "unknown"}),
    ],
)
def test_default_instrumentation_names(recorder, decorate, component, action, extra):
    sink, acquire = recorder
    assert decorate()(lambda: 3)() == 3
    (span,) = sink.get_finished_spans()
    assert span.name == f"{component}.{action}"
    acquire.assert_called_once_with(span.name)
    assert span.attributes == {
        "nova.component": component,
        f"nova.{component}.action": action,
        **extra,
    }


def test_provider_name_and_unavailable_sdk(recorder, monkeypatch):
    _, acquire = recorder
    assert tracing.get_tracer() is not None
    acquire.assert_called_once_with("nova")
    monkeypatch.setattr(tracing, "OTEL_AVAILABLE", False)
    assert tracing.get_tracer("manual") is None
    acquire.assert_called_once()


async def test_task_attempt_status_reaches_sdk_when_worker_handles_error(recorder, monkeypatch):
    sink, _ = recorder
    engine = NovaTaskEngine(max_concurrent=1)
    calls = 0

    async def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TimeoutError("temporary")
        return "done"

    async def fail():
        raise ValueError("private payload")

    async def wait(seconds):
        if seconds:
            raise OSError("timer unavailable")

    monkeypatch.setattr(asyncio, "sleep", wait)
    failed = engine.submit(fail)
    delayed = engine.submit(fail, max_retries=1, retry_delay=1)
    recovered = engine.submit(flaky, max_retries=1, retry_delay=0)
    await engine.start()
    await asyncio.wait_for(engine.stop(), timeout=2)

    assert engine.get_status(failed).status == engine.get_status(delayed).status == "FAILED"
    assert engine.get_status(recovered).result == "done"
    assert calls == 2
    attempts = [
        (
            span.attributes["task_id"],
            span.attributes["task.status"],
            span.status.status_code,
            span.status.description,
        )
        for span in sink.get_finished_spans()
        if span.name == "nova.task.execute"
    ]
    assert attempts == [
        (failed, "FAILED", StatusCode.ERROR, "ValueError"),
        (delayed, "FAILED", StatusCode.ERROR, "OSError"),
        (recovered, "RETRYING", StatusCode.ERROR, "TimeoutError"),
        (recovered, "SUCCESS", StatusCode.OK, None),
    ]

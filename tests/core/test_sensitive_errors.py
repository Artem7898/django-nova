"""Application exceptions can be sensitive even when instrumentation succeeds."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel, ValidationError

from nova.core import tracing
from nova.core.exceptions import NovaValidationError
from nova.tasks.backends.asyncio_backend import AsyncioBackend
from nova.validation import pydantic_bridge

MARKER = "synthetic-private-input"


def test_validation_reports_field_without_value(monkeypatch):
    class Form(BaseModel):
        amount: int

    instance = SimpleNamespace(_nova_config=SimpleNamespace(pydantic_schema=Form))
    monkeypatch.setattr(pydantic_bridge, "model_to_dict", lambda *a, **kw: {"amount": MARKER})
    with pytest.raises(NovaValidationError) as caught:
        pydantic_bridge.model_to_pydantic(instance)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert MARKER not in str(caught.value)
    assert caught.value.details == {"amount": "int_parsing"}


def test_telemetry_omits_exception_data(monkeypatch):
    tracer = MagicMock()
    context = tracer.start_as_current_span.return_value
    span = context.__enter__.return_value
    monkeypatch.setattr(tracing, "get_tracer", lambda name: tracer)
    original = ValueError(MARKER)
    with pytest.raises(ValueError) as caught, tracing.nova_span("demo"):
        raise original
    assert caught.value is original
    (recorded,) = span.record_exception.call_args.args
    assert str(recorded) == "ValueError"
    assert recorded.__traceback__ is None
    assert MARKER not in str(span.set_status.call_args.args[0].description)
    context.__exit__.assert_called_once_with(None, None, None)


async def test_task_log_omits_handler_message(caplog):
    async def fail():
        raise ValueError(MARKER)

    backend = AsyncioBackend()
    await backend.start()
    task_id = backend.submit(fail, max_retries=0)
    await backend.stop()
    assert task_id in caplog.text
    assert MARKER not in caplog.text

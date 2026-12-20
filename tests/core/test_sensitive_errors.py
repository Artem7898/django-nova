"""Application exceptions can be sensitive even when instrumentation succeeds."""

import asyncio
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import OperationalError, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from nova import NovaConfig, NovaModel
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
    # The original Pydantic exception demonstrably contains the rejected value.
    with pytest.raises(ValidationError) as original:
        Form.model_validate({"amount": MARKER})
    assert original.value.errors()[0]["input"] == MARKER
    assert_clean_conversion_error(caught.value)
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


def assert_clean_conversion_error(error):
    assert error.__cause__ is None
    assert error.__context__ is None
    assert MARKER not in repr((error.args, vars(error), error.details))
    assert MARKER not in "".join(traceback.format_exception(error))


def test_custom_validator_cannot_echo_data_in_code_or_traceback(monkeypatch):
    class Form(BaseModel):
        amount: str

        @field_validator("amount")
        @classmethod
        def check_amount(cls, value):
            raise PydanticCustomError(value, "Rejected {amount}", {"amount": value})

    instance = SimpleNamespace(_nova_config=SimpleNamespace(pydantic_schema=Form))
    monkeypatch.setattr(pydantic_bridge, "model_to_dict", lambda *a, **kw: {"amount": MARKER})
    with pytest.raises(NovaValidationError) as caught:
        pydantic_bridge.model_to_pydantic(instance)
    assert caught.value.details == {"amount": "value_error"}
    assert_clean_conversion_error(caught.value)


def test_reverse_conversion_detaches_exception(monkeypatch):
    def invalid(*args, **kwargs):
        raise ValueError(MARKER)

    monkeypatch.setattr(pydantic_bridge, "schema_to_model", invalid)
    with pytest.raises(NovaValidationError, match="Failed to convert") as caught:
        pydantic_bridge.pydantic_to_model(SimpleNamespace, SimpleNamespace())
    assert_clean_conversion_error(caught.value)


async def test_retry_status_exposes_safe_category_and_clears_error(monkeypatch):
    waiting = asyncio.Event()
    resume = asyncio.Event()

    async def retry_delay(delay):
        assert delay == 1.0
        waiting.set()
        await resume.wait()

    attempts = 0

    async def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ValueError(MARKER)
        return "ok"

    monkeypatch.setattr(asyncio, "sleep", retry_delay)
    backend = AsyncioBackend()
    await backend.start()
    task_id = backend.submit(fail_once, max_retries=1)
    try:
        await asyncio.wait_for(waiting.wait(), timeout=5)
        retry = backend.get_status(task_id)
        assert retry.status == "RETRYING"
        assert retry.error == "ValueError"
        assert MARKER not in retry.model_dump_json()
    finally:
        resume.set()
        await asyncio.wait_for(backend.stop(), timeout=5)
    final = backend.get_status(task_id)
    assert final.status == "SUCCESS"
    assert final.error is None
    assert final.result == "ok"
    assert final.attempts == 2


async def test_failed_task_omits_custom_exception_name_and_message():
    error_type = type(MARKER, (Exception,), {})

    async def fail():
        raise error_type(MARKER)

    backend = AsyncioBackend()
    await backend.start()
    task_id = backend.submit(fail)
    await asyncio.wait_for(backend.stop(), timeout=5)
    failed = backend.get_status(task_id)
    assert failed.status == "FAILED"
    assert failed.error == "Exception"
    assert MARKER not in failed.model_dump_json()


@pytest.fixture
def private_record():
    with isolate_apps():

        class Record(NovaModel):
            amount = models.IntegerField()
            _nova_config = NovaConfig(strict_validation=False)

            class Meta:
                app_label = "sensitive_error_tests"

        yield Record(amount=1)


def test_django_error_factory_omits_message_and_dynamic_keys():
    error = DjangoValidationError({MARKER: DjangoValidationError(MARKER, code=MARKER)})
    wrapped = NovaValidationError.from_django(error)
    assert wrapped.details == {"source": "django", "non_field_errors": "invalid"}
    assert_clean_conversion_error(wrapped)


def test_django_field_error_omits_substituted_params(private_record):
    private_record.amount = MARKER
    with pytest.raises(DjangoValidationError) as direct:
        private_record._meta.get_field("amount").clean(MARKER, private_record)
    assert MARKER in str(direct.value)
    with pytest.raises(NovaValidationError, match="Django field validation failed") as caught:
        private_record._run_validation()
    assert caught.value.details == {"amount": "invalid"}
    assert_clean_conversion_error(caught.value)


@pytest.mark.parametrize("stage", ["clean", "validate_unique", "validate_constraints"])
def test_django_validation_uses_declared_fields_and_known_codes(private_record, monkeypatch, stage):
    def reject():
        raise DjangoValidationError(
            {
                "amount": DjangoValidationError(MARKER, code="unique"),
                MARKER: DjangoValidationError(MARKER, code=MARKER),
            }
        )

    monkeypatch.setattr(private_record, stage, reject)
    with pytest.raises(DjangoValidationError) as direct:
        getattr(private_record, stage)()
    assert direct.value.message_dict == {"amount": [MARKER], MARKER: [MARKER]}
    with pytest.raises(NovaValidationError) as caught:
        private_record._run_validation()
    assert caught.value.details == {"amount": "unique", "non_field_errors": "invalid"}
    assert_clean_conversion_error(caught.value)


@pytest.mark.parametrize("error", [RuntimeError(MARKER), OperationalError(MARKER)])
def test_non_validation_errors_propagate_unchanged(private_record, monkeypatch, error):
    def fail():
        raise error

    monkeypatch.setattr(private_record, "clean", fail)
    with pytest.raises(type(error)) as caught:
        private_record._run_validation()
    assert caught.value is error


@pytest.mark.parametrize("base", [Exception, ValueError, BaseException, asyncio.CancelledError])
def test_dynamic_error_name_is_private_even_at_provider_exit(monkeypatch, base):
    tracer = MagicMock()
    context = tracer.start_as_current_span.return_value
    span = context.__enter__.return_value
    monkeypatch.setattr(tracing, "get_tracer", lambda name: tracer)
    error = type(MARKER, (base,), {})(MARKER)
    with pytest.raises(base) as caught, tracing.nova_span("private"):
        raise error
    assert caught.value is error
    context.__exit__.assert_called_once()
    assert MARKER not in repr(context.__exit__.call_args)
    if isinstance(error, Exception):
        (event,) = span.record_exception.call_args.args
        expected = "ValueError" if base is ValueError else "Exception"
        assert str(event) == expected
        assert event.__traceback__ is None
        assert span.set_status.call_args.args[0].description == expected


@isolate_apps("tests")
def test_save_span_never_receives_primary_key_even_before_validation(monkeypatch):
    class PrivateRow(NovaModel):
        reference = models.CharField(max_length=64, primary_key=True)
        amount = models.IntegerField()

        class Meta:
            app_label = "tests"

    tracer = MagicMock()
    monkeypatch.setattr(tracing, "get_tracer", lambda name: tracer)
    with pytest.raises(NovaValidationError):
        PrivateRow(reference=MARKER, amount="bad").save()
    calls = tracer.start_as_current_span.call_args_list
    assert [call.args[0] for call in calls] == ["nova.model.save", "nova.validation.run"]
    assert calls[0].kwargs["attributes"]["model"] == "tests.PrivateRow"
    assert "pk" not in calls[0].kwargs["attributes"]
    assert MARKER not in repr(tracer.mock_calls)

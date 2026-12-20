"""Contracts for generated duration and wrapped integer schemas."""

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, ValidationError

from nova import NovaConfig, NovaModel, TypedField
from nova.core.exceptions import NovaValidationError
from nova.validation.field_compiler import compile_field
from nova.validation.pydantic_bridge import generate_pydantic_schema


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (models.DurationField(), timedelta),
        (TypedField(models.DurationField()), timedelta),
        (TypedField(models.IntegerField()), int),
        (TypedField(models.PositiveSmallIntegerField()), int),
        (TypedField(models.BigIntegerField()), int),
        (TypedField(models.CharField(max_length=8)), Any),
        (models.Field(), Any),
    ],
)
def test_generated_scalar_contract(field, expected):
    assert compile_field(field).python_type is expected


@pytest.fixture
def interval_model():
    with isolate_apps():

        class Interval(NovaModel):
            elapsed = models.DurationField()
            count = TypedField(models.IntegerField())
            delay = TypedField(models.DurationField(null=True))

            class Meta:
                app_label = "scalar_types"

        yield Interval


def test_generated_schema_converts_values_without_mutating_model(interval_model):
    instance = interval_model(elapsed="PT1M30S", count="42")
    result = instance.to_pydantic()
    assert result.elapsed == timedelta(seconds=90)
    assert result.count == 42
    assert result.delay is None
    assert instance.elapsed == "PT1M30S"
    assert instance.count == "42"


@pytest.mark.parametrize("field", ["elapsed", "count", "delay"])
def test_generated_schema_rejects_invalid_scalar(interval_model, field):
    attrs = {"elapsed": timedelta(seconds=10), "count": 2, field: "invalid"}
    with pytest.raises(NovaValidationError) as error:
        interval_model(**attrs).to_pydantic()
    assert field in error.value.details


def test_explicit_schema_can_keep_unconverted_input(interval_model, monkeypatch):
    class LegacyInterval(BaseModel):
        elapsed: Any
        count: Any

    monkeypatch.setattr(interval_model, "_nova_config", NovaConfig(pydantic_schema=LegacyInterval))
    result = interval_model(elapsed="legacy", count="0042").to_pydantic()
    assert isinstance(result, LegacyInterval)
    assert result.model_dump() == {"elapsed": "legacy", "count": "0042"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("-1 day, 23:59:00", timedelta(minutes=-1)),
        ("1 00:05:00", timedelta(days=1, minutes=5)),
        ("1:02", timedelta(minutes=1, seconds=2)),
        ("90", timedelta(seconds=90)),
    ],
)
def test_generated_durations_use_django_string_semantics(interval_model, raw, expected):
    result = interval_model(elapsed=raw, count=1, delay=raw).to_pydantic()
    assert result.elapsed == result.delay == expected


def test_out_of_range_duration_is_a_public_validation_error(interval_model):
    with pytest.raises(NovaValidationError) as error:
        interval_model(elapsed="1000000000 00:00:00", count=1).to_pydantic()
    assert "elapsed" in error.value.details


@pytest.mark.django_db(transaction=True)
def test_generated_scalars_match_persisted_values(interval_model):
    with connection.schema_editor() as editor:
        editor.create_model(interval_model)
    try:
        interval = interval_model(elapsed="-1 day, 23:59:00", count="0042", delay="PT2S")
        schema = interval.to_pydantic()
        interval.save()
        interval.refresh_from_db()
        assert interval.elapsed == schema.elapsed == timedelta(minutes=-1)
        assert interval.count == schema.count == 42
        assert interval.delay == schema.delay == timedelta(seconds=2)
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(interval_model)


@isolate_apps()
def test_generated_schema_validates_defaults_and_keeps_factory_lazy():
    calls = []

    def delay():
        calls.append(1)
        return "-1 day, 23:59:00"

    class Interval(NovaModel):
        elapsed = models.DurationField(default="PT1M30S")
        count = TypedField(models.IntegerField(default="0042"))
        pause = TypedField(models.DurationField(default=delay))

        class Meta:
            app_label = "scalar_types"

    schema = generate_pydantic_schema(Interval)
    assert calls == []
    supplied = schema.model_validate({"pause": "PT2S"})
    assert supplied.pause == timedelta(seconds=2)
    assert calls == []
    result = schema.model_validate({})
    assert calls == [1]
    assert result.pause == timedelta(minutes=-1)
    assert result.elapsed == timedelta(seconds=90)
    assert result.count == 42
    assert result.model_fields_set == set()
    assert result == Interval().to_pydantic()
    assert calls == [1, 1]


@isolate_apps()
def test_invalid_generated_default_is_rejected_when_used():
    class Interval(NovaModel):
        elapsed = models.DurationField(default="invalid")

        class Meta:
            app_label = "scalar_types"

    schema = generate_pydantic_schema(Interval)
    with pytest.raises(ValidationError) as error:
        schema.model_validate({})
    assert error.value.errors()[0]["loc"] == ("elapsed",)
    assert schema.model_validate({"elapsed": "PT3S"}).elapsed == timedelta(seconds=3)

"""Validate the same calendar day that Django's DateField persists."""

from datetime import UTC, date, datetime

import pytest
from django.db import models
from django.test import override_settings
from pydantic import BaseModel, Field

from nova import NovaConfig, NovaModel, TypedField
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class DayInput(BaseModel):
    day: date = Field(ge=date(2027, 1, 1))
    wrapped: date = Field(ge=date(2027, 1, 1))
    instant: datetime


class CalendarEntry(NovaModel):
    day = models.DateField()
    wrapped = TypedField(models.DateField())
    instant = models.DateTimeField()
    _nova_config = NovaConfig(pydantic_schema=DayInput)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("name", ["day", "wrapped"])
@override_settings(USE_TZ=True, TIME_ZONE="America/New_York")
def test_validation_rejects_date_before_the_local_cutoff(name):
    midnight = datetime(2027, 1, 1, tzinfo=UTC)
    item = CalendarEntry(day=midnight.date(), wrapped=midnight.date(), instant=midnight)
    setattr(item, name, midnight)

    with pytest.raises(NovaValidationError) as exc:
        item.save()
    assert exc.value.details == {name: "greater_than_equal"}
    assert not CalendarEntry.objects.exists()
    with pytest.raises(NovaValidationError):
        item.to_pydantic()
    assert getattr(item, name) is midnight


@override_settings(USE_TZ=True, TIME_ZONE="America/New_York")
def test_projected_dates_match_storage_without_truncating_datetime_fields():
    midnight = datetime(2027, 1, 2, tzinfo=UTC)
    item = CalendarEntry(day=midnight, wrapped=midnight, instant=midnight)
    dto = item.to_pydantic()
    assert item.day is item.wrapped is midnight
    item.save()
    item.refresh_from_db()
    assert dto.day == dto.wrapped == item.day == item.wrapped == date(2027, 1, 1)
    assert dto.instant == item.instant == midnight

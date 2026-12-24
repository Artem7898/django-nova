"""Model validation must apply to the values actually written."""

import pytest
from django.core.validators import MinValueValidator
from django.db import models
from pydantic import BaseModel, Field

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class StockInput(BaseModel):
    count: int = Field(le=100)
    amounts: list[int] = Field(min_length=1)


class CleanStock(NovaModel):
    count = models.IntegerField(validators=[MinValueValidator(1)])
    amounts = models.JSONField(blank=True)
    _nova_config = NovaConfig(pydantic_schema=StockInput)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize(
    ("value", "issue"),
    [
        (-1, "count=min_value"),
        (101, "count=less_than_equal"),
        (models.F("count") + 1, "count=unsupported_expression"),
    ],
)
def test_clean_replacements_must_pass_final_validation(monkeypatch, value, issue):
    item = CleanStock.objects.create(count=5, amounts=[2])
    calls = []

    def change(self):
        calls.append(self.pk)
        self.count = value

    monkeypatch.setattr(CleanStock, "clean", change)
    with pytest.raises(NovaValidationError, match=issue):
        item.save()

    assert calls == [item.pk]
    assert CleanStock.objects.get(pk=item.pk).count == 5


def test_clean_mutating_json_must_pass_model_schema(monkeypatch):
    def change(self):
        self.amounts.clear()

    monkeypatch.setattr(CleanStock, "clean", change)
    with pytest.raises(NovaValidationError, match="amounts=too_short"):
        CleanStock.objects.create(count=4, amounts=[2])
    assert not CleanStock.objects.exists()


@pytest.mark.parametrize("value", [-1, 101])
def test_relaxed_validation_still_checks_replacements(monkeypatch, value):
    monkeypatch.setattr(CleanStock, "_nova_config", NovaConfig(strict_validation=False))
    monkeypatch.setattr(CleanStock, "clean", lambda self: setattr(self, "count", value))
    if value == -1:
        with pytest.raises(NovaValidationError, match="count=min_value"):
            CleanStock.objects.create(count=4, amounts=[2])
        assert not CleanStock.objects.exists()
    else:
        item = CleanStock.objects.create(count=4, amounts=[2])
        assert CleanStock.objects.get(pk=item.pk).count == 101

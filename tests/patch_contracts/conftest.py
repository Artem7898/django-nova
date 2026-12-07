"""One invoice domain shared by schema, serializer and HTTP PATCH contracts."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Literal, Self
from unittest.mock import Mock

import pytest
from django.core.exceptions import ValidationError
from django.db import models
from pydantic import BaseModel, ConfigDict, Field, model_validator

from nova import NovaConfig, NovaModel


class CurrencyDefault:
    """Observable real default, deliberately different from the saved USD value."""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return "EUR"


currency_default = CurrencyDefault()


class PatchInvoiceSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3)
    amount: Decimal = Field(gt=0)
    currency: Literal["USD", "EUR"] = Field(default_factory=currency_default)
    settlement_currency: Literal["USD", "EUR"]
    note: str | None = "Default memo"

    @model_validator(mode="after")
    def matching_currencies(self) -> Self:
        if self.currency != self.settlement_currency:
            raise ValueError("invoice and settlement currencies must match")
        return self


class PatchInvoice(NovaModel):
    title = models.CharField(max_length=80)
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=3, default=currency_default)
    settlement_currency = models.CharField(max_length=3)
    note = models.CharField(max_length=100, null=True, blank=True, default="Default memo")

    _nova_config = NovaConfig(pydantic_schema=PatchInvoiceSchema)

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.title == "Rejected by model clean":
            raise ValidationError({"title": "Invoice is locked"})


@pytest.fixture
def invoice_domain(monkeypatch):
    monkeypatch.setattr(currency_default, "calls", 0)
    return SimpleNamespace(
        model=PatchInvoice,
        schema=PatchInvoiceSchema,
        default=currency_default,
        payload={
            "title": "Customer invoice",
            "amount": "12.50",
            "currency": "USD",
            "settlement_currency": "USD",
            "note": "Customer memo",
        },
    )


@pytest.fixture
def saved_invoice(invoice_domain, db):
    invoice = invoice_domain.model.objects.create(**invoice_domain.payload)
    assert invoice.currency == "USD"
    assert invoice_domain.default.calls == 0
    return invoice


@pytest.fixture
def validation_calls(invoice_domain, monkeypatch):
    """Observe actual Pydantic validation without replacing its behavior."""
    spy = Mock(wraps=invoice_domain.schema.model_validate)
    monkeypatch.setattr(invoice_domain.schema, "model_validate", spy)
    return spy

"""One invoice domain shared by schema, serializer and HTTP PATCH contracts."""

import json
from contextlib import contextmanager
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
    """Observable real creation default, EUR unless a test explicitly changes it."""

    def __init__(self, currency="EUR"):
        self.currency = currency
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.currency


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


class InvoiceBatchReceipt(models.Model):
    """Test-only idempotency receipt, committed with the batch's business rows."""

    batch_id = models.CharField(max_length=80, unique=True)
    fingerprint = models.CharField(max_length=64)
    result_ids = models.JSONField(default=list)

    class Meta:
        app_label = "tests"


@pytest.fixture
def batch_receipt_model():
    return InvoiceBatchReceipt


@pytest.fixture
def invoice_document():
    def build(operation, invoice_id, values, *, document_id="fictional-batch-001", row=1):
        return json.dumps(
            {
                "format": "nova-invoice-document-v1",
                "document_id": document_id,
                "row": row,
                "operation": operation,
                "invoice_id": invoice_id,
                "values": values,
            }
        )

    return build


@pytest.fixture
def atomic_service(invoice_domain, batch_receipt_model):
    from tests.patch_contracts.persistence_support import AtomicInvoiceService

    def build(**hooks):
        return AtomicInvoiceService(invoice_domain, batch_receipt_model, **hooks)

    return build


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
def invoice_default_switch(invoice_domain):
    """Replace both active default bindings and restore them on every exit."""

    @contextmanager
    def switched(currency):
        field = invoice_domain.model._meta.get_field("currency")
        schema = invoice_domain.schema
        schema_field = schema.model_fields["currency"]
        missing = object()
        old_default = field.default
        old_cached_default = field.__dict__.get("_get_default", missing)
        old_factory = schema_field.default_factory
        factory = CurrencyDefault(currency)

        try:
            field.default = factory
            field.__dict__.pop("_get_default", None)
            schema_field.default_factory = factory
            schema.model_rebuild(force=True)
            yield factory
        finally:
            field.default = old_default
            if old_cached_default is missing:
                field.__dict__.pop("_get_default", None)
            else:
                field.__dict__["_get_default"] = old_cached_default
            schema_field.default_factory = old_factory
            schema.model_rebuild(force=True)

    return switched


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

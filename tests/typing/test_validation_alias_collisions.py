"""One input key must never validate two unrelated database values."""

import pytest
from django.db import models
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer


class Payment(NovaModel):
    amount = models.IntegerField()
    balance = models.IntegerField()

    class Meta:
        app_label = "tests"


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["save", "create", "patch"])
@pytest.mark.parametrize("alias", ["balance", AliasChoices("balance", "amount")])
def test_conflicting_validation_inputs_do_not_substitute_a_stored_column(monkeypatch, mode, alias):
    class Schema(BaseModel):
        amount: int = Field(gt=0, validation_alias=alias)
        balance: int

    existing = Payment.objects.create(amount=1, balance=60)
    monkeypatch.setattr(Payment, "_nova_config", NovaConfig(pydantic_schema=Schema))
    data = {"amount": -22, "balance": 60}

    if mode == "save":
        with pytest.raises(NovaValidationError):
            Payment(**data).save()
    else:
        serializer = to_drf_serializer(Payment)
        if mode == "patch":
            form = serializer(existing, data={"amount": -22}, partial=True)
        else:
            form = serializer(data=data)
        assert not form.is_valid()

    assert Payment.objects.values_list("amount", "balance").get() == (1, 60)


def test_output_alias_is_not_an_input_conflict(monkeypatch):
    class Schema(BaseModel):
        amount: int = Field(serialization_alias="balance")
        balance: int

    monkeypatch.setattr(Payment, "_nova_config", NovaConfig(pydantic_schema=Schema))
    dto = Payment(amount=3, balance=7).to_pydantic()
    assert (dto.amount, dto.balance) == (3, 7)


def test_disabled_validation_alias_must_be_supported_by_pydantic(monkeypatch):
    class Schema(BaseModel):
        model_config = ConfigDict(validate_by_name=True, validate_by_alias=False)
        amount: int = Field(validation_alias="balance", serialization_alias="balance")
        balance: int

    monkeypatch.setattr(Payment, "_nova_config", NovaConfig(pydantic_schema=Schema))
    if "validate_by_alias" not in ConfigDict.__annotations__:
        # Older versions silently ignore this configuration and consume the alias.
        with pytest.raises(NovaValidationError):
            Payment(amount=3, balance=7).to_pydantic()
        return
    dto = Payment(amount=3, balance=7).to_pydantic()
    assert (dto.amount, dto.balance) == (3, 7)

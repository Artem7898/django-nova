"""One input key must never validate two unrelated database values."""

import pytest
from django.db import models
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer
from nova.validation.serialization import schema_input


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


class Payout(NovaModel):
    amount = models.IntegerField()
    metadata = models.JSONField()

    class Meta:
        app_label = "tests"


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["save", "create", "patch"])
@pytest.mark.parametrize(
    ("alias", "metadata"),
    [
        (AliasChoices(AliasPath("metadata", "amount"), "amount"), {"amount": 10}),
        (AliasPath("metadata", "items", 0, "value"), {"items": [{"value": 10}]}),
        (AliasPath("metadata", "missing"), {"other": 10}),
    ],
)
def test_alias_path_cannot_mask_a_stored_value(monkeypatch, mode, alias, metadata):
    class Schema(BaseModel):
        amount: int | None = Field(5, gt=0, validation_alias=alias)
        metadata: dict

    existing = Payout.objects.create(amount=1, metadata=metadata)
    monkeypatch.setattr(Payout, "_nova_config", NovaConfig(pydantic_schema=Schema))

    if mode == "save":
        existing.amount = -5
        with pytest.raises(NovaValidationError):
            existing.save(update_fields=["amount"])
    else:
        serializer = to_drf_serializer(Payout)
        if mode == "patch":
            form = serializer(existing, data={"amount": -5}, partial=True)
        else:
            form = serializer(data={"amount": -5, "metadata": metadata})
        assert not form.is_valid()

    assert Payout.objects.values_list("amount", "metadata").get() == (1, metadata)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("alias", "metadata"),
    [
        (AliasChoices("amount", AliasPath("metadata", "amount")), {"amount": -8}),
        (AliasChoices(AliasPath("metadata", "items", 0), "amount"), {"items": []}),
        (AliasPath("metadata", "missing"), {"other": 10}),
    ],
)
def test_alias_path_allows_unambiguous_fallbacks(monkeypatch, alias, metadata):
    class Schema(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        metadata: dict
        amount: int = Field(5, gt=0, validation_alias=alias)

    monkeypatch.setattr(Payout, "_nova_config", NovaConfig(pydantic_schema=Schema))
    row = Payout.objects.create(amount=11, metadata=metadata)
    assert row.to_pydantic().amount == 11

    serializer = to_drf_serializer(Payout)
    valid = serializer(row, data={"amount": 7}, partial=True)
    valid.is_valid(raise_exception=True)
    valid.save()
    invalid = serializer(row, data={"amount": -5}, partial=True)
    assert not invalid.is_valid()
    assert Payout.objects.values_list("amount", "metadata").get() == (7, metadata)


def test_alias_path_cannot_fill_omitted_default_from_another_projected_field():
    class Schema(BaseModel):
        amount: int = Field(5, validation_alias=AliasPath("details", "amount"))
        metadata: dict = Field(validation_alias="details")

    with pytest.raises(ValueError, match="Ambiguous validation input"):
        schema_input(Schema, {"metadata": {"amount": 10}})


def test_disjoint_paths_can_extract_inputs_without_masking_a_column():
    class Person(BaseModel):
        first: str = Field(validation_alias=AliasPath("names", 0))
        last: str = Field(validation_alias=AliasPath("names", 1))

    data = {"names": ["Ada", "Lovelace"]}
    dto = Person.model_validate(schema_input(Person, data))
    assert (dto.first, dto.last) == ("Ada", "Lovelace")
    with pytest.raises(ValueError, match="Ambiguous validation input"):
        schema_input(Person, {**data, "first": "Grace"})


def test_populate_by_name_enables_aliases_even_with_a_legacy_alias_override():
    class Schema(BaseModel):
        model_config = ConfigDict(populate_by_name=True, validate_by_alias=False)
        metadata: dict
        amount: int = Field(5, validation_alias=AliasPath("metadata", "amount"))

    data = {"amount": -5, "metadata": {"amount": 10}}
    assert Schema.model_validate(data).amount == 10
    with pytest.raises(ValueError, match="Ambiguous validation input"):
        schema_input(Schema, data)


def test_explicit_name_policy_takes_precedence_when_supported():
    class Schema(BaseModel):
        model_config = ConfigDict(populate_by_name=True, validate_by_name=False)
        amount: int = Field(5, validation_alias=AliasPath("metadata", "amount"))

    data = {"amount": 11}
    if "validate_by_name" in ConfigDict.__annotations__:
        assert Schema.model_validate(data).amount == 5
        with pytest.raises(ValueError, match="Unmatched validation input"):
            schema_input(Schema, data)
    else:
        assert Schema.model_validate(schema_input(Schema, data)).amount == 11

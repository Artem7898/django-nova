"""Round-trip supplied Django values independently of DTO output formatting."""

import pytest
from django.db import models
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from nova import NovaConfig, NovaModel, TypedField


class HiddenPrice(BaseModel):
    price: int | None = Field(5, exclude=True)


class AliasedPrice(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)
    price: int | None = Field(5, validation_alias="amount", serialization_alias="display")


class MaskedPrice(BaseModel):
    price: int | None = 5

    @field_serializer("price")
    def mask(self, value):
        return 0


class PricedRecord(NovaModel):
    price = models.IntegerField(default=7, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    details = TypedField(models.JSONField(default=dict, blank=True))
    _nova_config = NovaConfig(pydantic_schema=HiddenPrice)

    class Meta:
        app_label = "tests"


@pytest.mark.django_db
@pytest.mark.parametrize("schema", [HiddenPrice, AliasedPrice, MaskedPrice])
@pytest.mark.parametrize("value", [42, None])
def test_supplied_scalar_round_trip_preserves_value_in_database(monkeypatch, schema, value):
    monkeypatch.setattr(PricedRecord._nova_config, "pydantic_schema", schema)
    dto = PricedRecord(price=value).to_pydantic()
    assert dto.price == value
    expected = {HiddenPrice: {}, AliasedPrice: {"display": value}, MaskedPrice: {"price": 0}}
    assert dto.model_dump(by_alias=True) == expected[schema]
    restored = PricedRecord.from_pydantic(dto)
    restored.save()
    restored.refresh_from_db()
    assert restored.price == value


@pytest.mark.parametrize("schema", [HiddenPrice, AliasedPrice, MaskedPrice])
def test_omitted_scalar_uses_django_default(schema):
    dto = schema.model_validate({})
    assert dto.price == 5
    assert PricedRecord.from_pydantic(dto).price == 7


def test_extras_and_output_only_fields_cannot_supply_scalar_values():
    class Extra(BaseModel):
        model_config = ConfigDict(extra="allow")

    class Calculated(BaseModel):
        @computed_field
        def price(self) -> int:
            return 42

    assert PricedRecord.from_pydantic(Extra(price=42)).price == 7
    assert PricedRecord.from_pydantic(Calculated()).price == 7


@pytest.mark.django_db
def test_json_dump_preserves_nested_output_rules_without_serializing_scalars(monkeypatch):
    class Item(BaseModel):
        name: str
        note: str = Field("", exclude=True)
        count: int = 1

        @field_serializer("name")
        def display(self, value):
            return value.upper()

    class Input(BaseModel):
        price: int
        metadata: Item
        details: list[Item]

        @field_serializer("price")
        def forbidden(self, value):
            raise AssertionError("A scalar write must not run an output serializer")

    monkeypatch.setattr(PricedRecord._nova_config, "pydantic_schema", Input)
    dto = Input(
        price=42,
        metadata=Item(name="single", note="private"),
        details=[Item(name="multiple", count=2)],
    )
    restored = PricedRecord.from_pydantic(dto)
    restored.save()
    restored.refresh_from_db()
    assert restored.price == 42
    assert restored.metadata == {"name": "SINGLE"}
    assert restored.details == [{"name": "MULTIPLE", "count": 2}]


def test_json_conversion_keeps_the_existing_exclusion_policy():
    class Input(BaseModel):
        metadata: dict[str, int] = Field(exclude=True)
        details: dict[str, int]

    row = PricedRecord.from_pydantic(Input(metadata={"private": 1}, details={"public": 2}))
    assert row.metadata == {}
    assert row.details == {"public": 2}

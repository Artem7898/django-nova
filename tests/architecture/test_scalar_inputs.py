"""Round-trip supplied Django values independently of DTO output formatting."""

import pytest
from django.db import models
from django.test.utils import isolate_apps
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


@pytest.mark.django_db
def test_json_columns_keep_their_own_values_and_nested_output_aliases(monkeypatch):
    class Item(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True, populate_by_name=True)
        count: int = Field(alias="quantity")
        note: str = Field("", exclude=True)
        currency: str = "EUR"

    class Input(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        metadata: Item = Field(serialization_alias="public")
        details: list[Item] = Field(serialization_alias="public")

    monkeypatch.setattr(PricedRecord._nova_config, "pydantic_schema", Input)
    dto = Input(metadata=Item(count=4, note="private"), details=[Item(count=8)])
    row = PricedRecord.from_pydantic(dto)
    row.save()
    row.refresh_from_db()
    assert row.metadata == dto.metadata.model_dump(exclude_unset=True)
    assert row.details == [dto.details[0].model_dump(exclude_unset=True)]


def test_json_column_alias_cannot_supply_an_excluded_or_omitted_column():
    class Input(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        metadata: dict[str, int] = Field(serialization_alias="details")
        details: dict[str, int] = Field(default_factory=dict, exclude=True)

    for dto in (Input(metadata={"a": 1}), Input(metadata={"a": 1}, details={"b": 2})):
        row = PricedRecord.from_pydantic(dto)
        assert row.metadata == {"a": 1}
        assert row.details == {}


@pytest.mark.django_db
@pytest.mark.parametrize("by_alias", [True, False])
def test_json_payload_wins_over_same_named_extra(by_alias, monkeypatch):
    class Item(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True, populate_by_name=True)
        count: int = Field(alias="quantity")

    class Input(BaseModel):
        model_config = ConfigDict(extra="allow", serialize_by_alias=by_alias)
        metadata: Item = Field(alias="public")
        details: list[Item] = Field(validation_alias="items")

        @field_serializer("details")
        def quantities(self, values):
            return [item.model_dump() for item in values[: self.model_extra["limit"]]]

    monkeypatch.setattr(PricedRecord._nova_config, "pydantic_schema", Input)
    extras = {"metadata": {"quantity": 9}, "details": [{"quantity": 10}], "limit": 1}
    dto = Input.model_validate({"public": {"quantity": 4}, "items": [{"quantity": 5}], **extras})
    assert dto.model_extra == extras
    assert dto.metadata.count == 4 and dto.details[0].count == 5
    row = PricedRecord.from_pydantic(dto)
    assert dto.model_extra == extras
    row.save()
    row.refresh_from_db()
    assert row.metadata == dto.metadata.model_dump()
    assert row.details == [dto.details[0].model_dump()]


def test_extra_does_not_supply_excluded_json_column():
    class Input(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True, extra="allow")
        metadata: dict[str, int] = Field(alias="public", exclude=True)

    original = Input.model_validate({"public": {"value": 4}, "metadata": {"value": 9}})
    row = PricedRecord.from_pydantic(original)
    assert row.metadata == {}
    assert original.model_extra == {"metadata": {"value": 9}}


@isolate_apps()
def test_generated_column_is_absent_before_insert():
    class DoubledInput(BaseModel):
        value: int
        total: int | None

    class Doubled(NovaModel):
        value = models.IntegerField()
        total = models.GeneratedField(
            expression=models.F("value") * 2, output_field=models.IntegerField(), db_persist=True
        )
        _nova_config = NovaConfig(pydantic_schema=DoubledInput)

        class Meta:
            app_label = "scalar_inputs"

    row = Doubled(value=4)
    assert row.to_dict() == {"value": 4, "total": None}
    assert row.to_pydantic() == DoubledInput(value=4, total=None)

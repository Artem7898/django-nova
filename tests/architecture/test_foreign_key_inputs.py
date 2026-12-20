"""The reverse conversion reads validated reference inputs independently of output rules."""

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, ConfigDict, Field, field_serializer

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError


class HiddenReference(BaseModel):
    owner: int | None = Field(default=None, exclude=True)


class AliasedReference(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)
    owner: int | None = Field(default=None, validation_alias="key", serialization_alias="ownerKey")


class MaskedReference(BaseModel):
    owner: int | None = None

    @field_serializer("owner")
    def mask_owner(self, value):
        return None


@pytest.fixture
def reference_models():
    with isolate_apps():

        class Owner(NovaModel):
            class Meta:
                app_label = "reference_inputs"

        class Record(NovaModel):
            owner = models.ForeignKey(
                Owner, null=True, blank=True, default=7, on_delete=models.SET_NULL
            )
            _nova_config = NovaConfig(pydantic_schema=HiddenReference)

            class Meta:
                app_label = "reference_inputs"

        yield Owner, Record


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("schema", [HiddenReference, AliasedReference, MaskedReference])
def test_reference_output_rules_do_not_change_persisted_key(
    reference_models, schema, django_assert_num_queries
):
    owner, record = reference_models
    record._nova_config.pydantic_schema = schema
    with connection.schema_editor() as editor:
        editor.create_model(owner)
        editor.create_model(record)
    try:
        owner.objects.create(pk=42)
        with django_assert_num_queries(0):
            dto = record(owner_id=42).to_pydantic()
            assert dto.owner == 42
            assert dto.model_dump(by_alias=True).get("owner") is None
            restored = record.from_pydantic(dto)
        assert restored.owner_id == 42
        restored.save()
        restored.refresh_from_db()
        assert restored.owner_id == 42
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(record)
            editor.delete_model(owner)


@pytest.mark.parametrize("schema", [HiddenReference, AliasedReference, MaskedReference])
def test_reference_absent_uses_django_default_and_explicit_null_clears(reference_models, schema):
    _, record = reference_models
    field = "key" if schema is AliasedReference else "owner"
    assert record.from_pydantic(schema.model_validate({})).owner_id == 7
    assert record.from_pydantic(schema.model_validate({field: None})).owner_id is None


def test_undeclared_extras_and_nested_values_cannot_supply_a_reference(reference_models):
    class Extra(BaseModel):
        model_config = ConfigDict(extra="allow")

    class Nested(BaseModel):
        owner: HiddenReference = Field(exclude=True)

    _, record = reference_models
    assert record.from_pydantic(Extra(owner=42)).owner_id == 7
    with pytest.raises(NovaValidationError):
        record.from_pydantic(Nested(owner=HiddenReference(owner=42)))

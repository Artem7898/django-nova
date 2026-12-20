"""Model and DRF validation must agree about the same nested foreign key."""

from typing import Literal

import pytest
from django.db import models
from pydantic import BaseModel, Field, ValidationError

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem.drf import to_drf_serializer


class AllowedOwner(BaseModel):
    name: str = Field(validation_alias="by")
    pk: Literal[7] | None = None


class RestrictedInput(BaseModel):
    title: str
    owner: AllowedOwner


class GuardedOwner(NovaModel):
    name = models.CharField(max_length=40)

    class Meta:
        app_label = "tests"


class GuardedRecord(NovaModel):
    title = models.CharField(max_length=40)
    owner = models.ForeignKey(GuardedOwner, on_delete=models.CASCADE)
    _nova_config = NovaConfig(pydantic_schema=RestrictedInput, strict_validation=True)

    class Meta:
        app_label = "tests"


pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("key", [7, 42])
def test_nested_validation_uses_the_real_pk_without_changing_to_dict(
    key, django_assert_num_queries
):
    owner = GuardedOwner.objects.create(pk=key, name="Ada")
    row = GuardedRecord(title="Draft", owner=owner)
    payload = {"title": "Draft", "owner": {"by": "Ada", "pk": key}}
    with django_assert_num_queries(0):
        assert row.to_dict() == {"title": "Draft", "owner": {"name": "Ada"}}
        if key == 7:
            assert row.to_pydantic() == RestrictedInput.model_validate(payload)
        else:
            with pytest.raises(ValidationError):
                RestrictedInput.model_validate(payload)
            with pytest.raises(NovaValidationError) as failure:
                row.to_pydantic()
            assert failure.value.details == {"owner": "literal_error"}


@pytest.mark.parametrize("key", [7, 42])
def test_strict_save_checks_an_unloaded_nested_reference(key):
    GuardedOwner.objects.create(pk=key, name="Ada")
    row = GuardedRecord(title="Draft", owner_id=key)
    if key == 7:
        row.save()
        assert GuardedRecord.objects.get().owner_id == key
    else:
        with pytest.raises(NovaValidationError) as failure:
            row.save()
        assert failure.value.details == {"owner": "literal_error"}
        assert not GuardedRecord.objects.exists()


@pytest.mark.parametrize("key", [7, 42])
@pytest.mark.parametrize("action", ["post", "patch", "patch-omitted"])
def test_nested_reference_uses_one_lookup_for_the_candidate(key, action, django_assert_num_queries):
    owner = GuardedOwner.objects.create(pk=key, name="Ada")
    serializer = to_drf_serializer(GuardedRecord)
    data = {"title": "New"}
    if action != "patch-omitted":
        data["owner"] = key
    if action == "post":
        request = serializer(data=data)
    else:
        # Simulate a row written before the restriction existed.
        GuardedRecord.objects.bulk_create([GuardedRecord(title="Old", owner=owner)])
        request = serializer(GuardedRecord.objects.get(), data=data, partial=True)

    with django_assert_num_queries(1):
        valid = request.is_valid()
    if key == 7:
        assert valid, request.errors
        assert ("owner" in request.validated_data) == ("owner" in data)
        request.save()
        assert GuardedRecord.objects.values_list("title", "owner_id").get() == ("New", key)
    else:
        assert not valid
        assert request.errors["owner"][0].code == "literal_error"
        expected = [] if action == "post" else [("Old", key)]
        assert list(GuardedRecord.objects.values_list("title", "owner_id")) == expected

"""A PATCH can validate stored values the caller has never seen."""

from typing import Literal

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.ecosystem.drf import to_drf_serializer

MARKER = "stored-private-marker"


class PrivateInput(BaseModel):
    status: str
    note: str = Field(exclude=True)

    @model_validator(mode="after")
    def reject_close(self):
        if self.status == "closed":
            raise ValueError(f"Cannot close with note {self.note}")
        return self


class First(BaseModel):
    tag: Literal["first"]


class Second(BaseModel):
    tag: Literal["second"]


class LegacyInput(BaseModel):
    status: str
    note: First | Second = Field(discriminator="tag")


class CustomInput(BaseModel):
    status: str
    note: str

    @model_validator(mode="after")
    def dynamic_error(self):
        if self.status == "closed":
            raise ValidationError.from_exception_data(
                "custom",
                [
                    {
                        "type": PydanticCustomError(self.note, self.note),
                        "loc": (self.note,),
                        "input": self.note,
                    }
                ],
            )
        return self


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("schema", "note", "field", "code"),
    [
        (PrivateInput, MARKER, "non_field_errors", "value_error"),
        (LegacyInput, {"tag": MARKER}, "note", "union_tag_invalid"),
        (CustomInput, MARKER, "non_field_errors", "value_error"),
    ],
)
@isolate_apps("tests")
def test_patch_never_echoes_write_only_fields(schema, note, field, code):
    class Record(NovaModel):
        status = models.CharField(max_length=16)
        note = models.JSONField()
        _nova_config = NovaConfig(pydantic_schema=schema)

        class Meta:
            app_label = "tests"

    base = to_drf_serializer(Record)

    class Serializer(base):
        class Meta(base.Meta):
            extra_kwargs = {"note": {"write_only": True}}

    class View(ModelViewSet):
        serializer_class = Serializer
        queryset = Record.objects.all()

    with connection.schema_editor() as editor:
        editor.create_model(Record)
    try:
        if schema is LegacyInput:
            # Simulate data written before this schema was introduced.
            Record.objects.bulk_create([Record(status="open", note=note)])
        else:
            Record.objects.create(status="open", note=note)
        row = Record.objects.get()
        assert "note" not in Serializer(row).data
        patch = {"status": "closed"}
        with pytest.raises(ValidationError) as original:
            schema.model_validate({**patch, "note": row.note})
        assert MARKER in original.value.errors()[0]["msg"]

        request = APIRequestFactory().patch("/", patch, format="json")
        response = View.as_view({"patch": "partial_update"})(request, pk=row.pk)
        assert response.status_code == 400
        assert MARKER not in response.render().content.decode()
        assert set(response.data) == {field}
        assert response.data[field][0].code == code
        assert code in response.data[field][0]
        row.refresh_from_db()
        assert (row.status, row.note) == ("open", note)

        with pytest.raises(DRFValidationError) as wrapped:
            Serializer(row, partial=True).validate(patch)
        assert MARKER not in repr(wrapped.value.detail)
        assert wrapped.value.__cause__ is wrapped.value.__context__ is None
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Record)


@pytest.mark.parametrize("error_type", [DjangoValidationError, DRFValidationError])
@isolate_apps("tests")
def test_framework_errors_from_schema_cannot_disclose_stored_data(error_type):
    class Contract(BaseModel):
        note: str
        status: str

        @model_validator(mode="after")
        def reject(self):
            raise error_type(f"Bad note {self.note}")

    class Record(NovaModel):
        status = models.CharField(max_length=16)
        note = models.CharField(max_length=64)
        _nova_config = NovaConfig(pydantic_schema=Contract)

        class Meta:
            app_label = "tests"

    row = Record(status="open", note=MARKER)
    serializer = to_drf_serializer(Record)(row, data={"status": "closed"}, partial=True)
    assert not serializer.is_valid()
    assert MARKER not in str(serializer.errors)
    assert serializer.errors["non_field_errors"][0].code == "value_error"
    with pytest.raises(DRFValidationError) as wrapped:
        serializer.validate({"status": "closed"})
    assert wrapped.value.__cause__ is wrapped.value.__context__ is None

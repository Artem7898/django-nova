"""An API update must stay bound to the row selected for validation."""

import pytest
from django.db import models
from pydantic import BaseModel
from rest_framework.exceptions import ValidationError

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer

pytestmark = pytest.mark.django_db


class Revision(BaseModel):
    title: str


class DocumentLine(NovaModel):
    key = models.CharField(max_length=40, primary_key=True)
    title = models.CharField(max_length=50)

    _nova_config = NovaConfig(pydantic_schema=Revision)

    class Meta:
        app_label = "tests"


def test_reject_changing_a_natural_key_during_validation():
    row = DocumentLine.objects.create(key="original", title="first")
    request = to_drf_serializer(DocumentLine)(
        row, data={"key": "next", "title": "edited"}, partial=True
    )
    assert not request.is_valid()
    assert request.errors["key"][0].code == "immutable"
    assert list(DocumentLine.objects.values_list("key", "title")) == [("original", "first")]


@pytest.mark.parametrize("source", ["pk", "key", "instance"])
def test_late_reassignment_cannot_overwrite_an_unrelated_record(source):
    row = DocumentLine.objects.create(key="original", title="first")
    request = to_drf_serializer(DocumentLine)(row, data={"title": "edited"}, partial=True)
    request.is_valid(raise_exception=True)
    DocumentLine.objects.create(key="next", title="second")

    overrides = {source: "next"}
    if source == "instance":
        row.pk = "next"
        overrides = {}
    with pytest.raises(ValidationError) as failure:
        request.save(**overrides)

    assert failure.value.get_codes() == {"key": ["immutable"]}
    assert row.title == "first"
    assert dict(DocumentLine.objects.values_list("key", "title")) == {
        "original": "first",
        "next": "second",
    }


def test_create_and_update_with_the_same_key_remain_supported():
    api = to_drf_serializer(DocumentLine)
    create = api(data={"key": "original", "title": "first"})
    create.is_valid(raise_exception=True)
    row = create.save()
    update = api(row, data={"key": "original", "title": "edited"})
    update.is_valid(raise_exception=True)
    update.save()
    assert list(DocumentLine.objects.values_list("key", "title")) == [("original", "edited")]

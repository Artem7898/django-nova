"""An API update must stay bound to the row selected for validation."""

import pytest
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, Author, Lab, Tag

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
@pytest.mark.parametrize("new_key", ["next", "updated"])
def test_late_reassignment_cannot_overwrite_an_unrelated_record(source, new_key):
    row = DocumentLine.objects.create(key="original", title="first")
    request = to_drf_serializer(DocumentLine)(row, data={"title": "edited"}, partial=True)
    request.is_valid(raise_exception=True)
    DocumentLine.objects.create(key=new_key, title="second")

    overrides = {source: new_key}
    if source == "instance":
        row.pk = new_key
        overrides = {}
    with pytest.raises(ValidationError) as failure:
        request.save(**overrides)

    assert failure.value.get_codes() == {"key": ["immutable"]}
    assert row.title == "first"
    assert dict(DocumentLine.objects.values_list("key", "title")) == {
        "original": "first",
        new_key: "second",
    }


@pytest.mark.parametrize("source", ["pk", "key", "instance"])
def test_equal_but_distinct_natural_keys_identify_the_same_row(source):
    row = DocumentLine.objects.create(key="original", title="first")
    request = to_drf_serializer(DocumentLine)(row, data={"title": "edited"}, partial=True)
    request.is_valid(raise_exception=True)
    key = row.pk.encode().decode()
    assert key == row.pk and key is not row.pk

    if source == "instance":
        row.pk = key
        request.save()
    else:
        request.save(**{source: key})

    assert list(DocumentLine.objects.values_list("key", "title")) == [("original", "edited")]


def test_create_and_update_with_the_same_key_remain_supported():
    api = to_drf_serializer(DocumentLine)
    create = api(data={"key": "original", "title": "first"})
    create.is_valid(raise_exception=True)
    row = create.save()
    update = api(row, data={"key": "original", "title": "edited"})
    update.is_valid(raise_exception=True)
    update.save()
    assert list(DocumentLine.objects.values_list("key", "title")) == [("original", "edited")]


@pytest.mark.parametrize("data", [{"title": "edited"}, {}])
@pytest.mark.parametrize("direct", [False, True], ids=["save", "update"])
def test_deleted_target_is_reported_before_assigning_or_writing(data, direct):
    row = DocumentLine.objects.create(key="original", title="first")
    request = to_drf_serializer(DocumentLine)(row, data=data, partial=True)
    request.is_valid(raise_exception=True)
    DocumentLine.objects.filter(pk=row.pk).delete()

    with CaptureQueriesContext(connection) as queries, pytest.raises(ValidationError) as error:
        if direct:
            request.update(row, request.validated_data)
        else:
            request.save()

    assert error.value.get_codes() == ["missing_instance"]
    assert row.title == "first"
    assert not any(q["sql"].startswith(("INSERT ", "UPDATE ")) for q in queries)
    assert not DocumentLine.objects.exists()


def test_link_patch_rejects_a_deleted_parent_before_touching_links():
    author = Author.objects.create(name="author")
    tag = Tag.objects.create(name="tag")
    (item,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="old", author=author)]
    )
    request = to_drf_serializer(ArticleWithRelations)(item, data={"tags": [tag.pk]}, partial=True)
    request.is_valid(raise_exception=True)
    ArticleWithRelations.objects.filter(pk=item.pk).delete()

    with pytest.raises(ValidationError) as error:
        request.save()

    assert error.value.get_codes() == ["missing_instance"]
    assert not ArticleWithRelations.objects.exists()
    assert not ArticleWithRelations.tags.through.objects.exists()


def test_deleted_deferred_parent_returns_bad_request_before_save():
    class LabView(ModelViewSet):
        queryset = Lab.objects.only("name")
        serializer_class = to_drf_serializer(Lab)

        def get_object(self):
            lab = super().get_object()
            Lab.objects.filter(pk=lab.pk).delete()
            return lab

    lab = Lab.objects.create(name="before", budget=10)
    request = APIRequestFactory().patch("/", {"name": "after"}, format="json")
    with CaptureQueriesContext(connection) as queries:
        response = LabView.as_view({"patch": "partial_update"})(request, pk=lab.pk)

    assert response.status_code == 400
    assert response.data["non_field_errors"][0].code == "missing_instance"
    assert not any(q["sql"].startswith(("INSERT ", "UPDATE ")) for q in queries)
    assert not Lab.objects.filter(pk=lab.pk).exists()


def test_deferred_validation_reads_once_when_the_parent_exists(django_assert_num_queries):
    lab = Lab.objects.create(name="before", budget=10)
    row = Lab.objects.only("name").get(pk=lab.pk)
    form = to_drf_serializer(Lab)(row, data={"name": "after"}, partial=True)

    with django_assert_num_queries(1):
        form.is_valid(raise_exception=True)
    form.save()
    assert Lab.objects.values_list("name", "budget").get() == ("after", 10)


def test_same_model_lookup_failure_does_not_mean_the_parent_is_missing(monkeypatch):
    lab = Lab.objects.create(name="before", budget=10)
    row = Lab.objects.only("name").get(pk=lab.pk)
    form = to_drf_serializer(Lab)(row, data={"name": "after"}, partial=True)

    def refresh(self, **kwargs):
        Lab.objects.exclude(pk=self.pk).get(pk=self.pk)

    monkeypatch.setattr(Lab, "refresh_from_db", refresh)
    with pytest.raises(Lab.DoesNotExist):
        form.is_valid()


@pytest.mark.parametrize("related", [True, False])
def test_related_lookup_failures_are_not_stale_update_errors(monkeypatch, related):
    from nova.ecosystem import drf

    author = Author.objects.create(name="before")
    row = Author.objects.only("pk").get(pk=author.pk)
    form = to_drf_serializer(Author)(row, data={}, partial=True)
    Author.objects.filter(pk=row.pk).delete()

    def read_related(*args, **kwargs):
        if related:
            return ArticleWithRelations().author
        return Lab.objects.get(pk=author.pk)

    monkeypatch.setattr(drf, "model_to_dict", read_related)
    expected = (
        ArticleWithRelations.author.RelatedObjectDoesNotExist if related else Lab.DoesNotExist
    )
    with pytest.raises(expected):
        form.is_valid()

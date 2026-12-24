"""The generated serializer must keep its write set narrow at the SQL boundary."""

from datetime import datetime

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel, model_validator

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, ArticleWithRelationsSchema, Author, Tag

pytestmark = pytest.mark.django_db


class Change(BaseModel):
    title: str
    note: str
    updated: datetime | None = None


class EditorialRecord(NovaModel):
    title = models.CharField(max_length=50)
    note = models.CharField(max_length=50)
    updated = models.DateTimeField(auto_now=True)
    confirmed = models.BooleanField(default=False)

    _nova_config = NovaConfig(pydantic_schema=Change)

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("mode", ["full", "deferred", "empty"])
def test_patch_never_overwrites_a_concurrent_change(mode):
    row = EditorialRecord.objects.create(title="old", note="initial")
    rows = EditorialRecord.objects.filter(pk=row.pk)
    before = row.updated
    if mode == "deferred":
        row = rows.only("title").get()
    data = {} if mode == "empty" else {"title": "after"}
    request = to_drf_serializer(EditorialRecord)(row, data=data, partial=True)
    request.is_valid(raise_exception=True)
    # Interleave a second writer after the serializer read the old note.
    rows.update(confirmed=True, note="new")

    with CaptureQueriesContext(connection) as queries:
        assert request.save() is row
    updates = [entry["sql"] for entry in queries if entry["sql"].startswith("UPDATE ")]

    row.refresh_from_db()
    assert (row.title, row.note, row.confirmed) == (data.get("title", "old"), "new", True)
    if mode == "empty":
        assert not updates
        assert row.updated == before
    else:
        [statement] = updates
        assert '"title"' in statement and '"updated"' in statement
        assert '"note"' not in statement and '"confirmed"' not in statement


@pytest.mark.parametrize("edit_title", [False, True])
def test_link_patch_does_not_resave_omitted_parent_attributes(edit_title):
    author = Author.objects.create(name="author")
    new_author = Author.objects.create(name="new")
    tag = Tag.objects.create(name="tag")
    (item,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="old", author=author)]
    )
    item.tags.add(tag)
    payload = {"tags": [tag.pk]}
    if edit_title:
        payload["title"] = "revised"
    request = to_drf_serializer(ArticleWithRelations)(item, data=payload, partial=True)
    request.is_valid(raise_exception=True)
    ArticleWithRelations.objects.filter(pk=item.pk).update(author=new_author, title="concurrent")
    request.save()
    item.refresh_from_db()
    assert item.author_id == new_author.pk
    assert item.title == ("revised" if edit_title else "concurrent")
    assert list(item.tags.all()) == [tag]


def test_server_supplied_values_are_included_in_the_write_set():
    row = EditorialRecord.objects.create(title="old", note="initial")
    request = to_drf_serializer(EditorialRecord)(row, data={"title": "new"}, partial=True)
    request.is_valid(raise_exception=True)
    EditorialRecord.objects.filter(pk=row.pk).update(note="concurrent")
    request.save(confirmed=True)
    row.refresh_from_db()
    assert (row.title, row.confirmed, row.note) == ("new", True, "concurrent")


class UploadSchema(BaseModel):
    filename: str
    label: str


class EditorialUpload(NovaModel):
    filename = models.FileField(storage=InMemoryStorage())
    label = models.CharField(max_length=50)

    _nova_config = NovaConfig(pydantic_schema=UploadSchema)

    class Meta:
        app_label = "tests"


def test_uploaded_file_patch_uses_the_supplied_file_without_overwriting_label():
    row = EditorialUpload.objects.create(filename="old.txt", label="before")
    upload = SimpleUploadedFile("new.txt", b"new file")
    request = to_drf_serializer(EditorialUpload)(row, data={"filename": upload}, partial=True)
    request.is_valid(raise_exception=True)
    EditorialUpload.objects.filter(pk=row.pk).update(label="current")
    request.save()
    row.refresh_from_db()
    assert row.label == "current"
    with row.filename.open() as stored:
        assert stored.read() == b"new file"


def test_link_only_patch_validates_the_latest_parent_values(monkeypatch):
    class VisibilityChange(ArticleWithRelationsSchema):
        @model_validator(mode="after")
        def check_visibility(self):
            if self.title == "draft" and any(tag.name == "public" for tag in self.tags):
                raise ValueError("Draft articles cannot be made public.")
            return self

    monkeypatch.setattr(ArticleWithRelations._nova_config, "pydantic_schema", VisibilityChange)
    author = Author.objects.create(name="author")
    public = Tag.objects.create(name="public")
    (item,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="article", author=author)]
    )
    request = to_drf_serializer(ArticleWithRelations)(
        item, data={"tags": [public.pk]}, partial=True
    )
    request.is_valid(raise_exception=True)
    rows = ArticleWithRelations.objects.filter(pk=item.pk)
    rows.update(title="draft")

    with pytest.raises(NovaValidationError):
        request.save()

    assert item.title == "article"
    assert rows.get().title == "draft"
    assert not item.tags.exists()

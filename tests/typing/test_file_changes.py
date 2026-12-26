"""Revalidate an in-place FieldFile rename before SQL or file storage."""

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.validators import FileExtensionValidator
from django.db import connection, models
from django.test.utils import CaptureQueriesContext

from nova import NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class ReviewedFile(NovaModel):
    document = models.FileField(
        storage=InMemoryStorage(), validators=[FileExtensionValidator(["pdf"])]
    )
    title = models.CharField(max_length=60, default="original")

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.title == "rename":
            self.document.name = self.document.name.replace(".pdf", ".txt")
        elif self.title == "approve":
            self.document.name = self.document.name.replace("draft", "approved")


@pytest.mark.parametrize("mode", ["insert", "full", "partial"])
@pytest.mark.parametrize("upload", [False, True])
def test_renaming_a_file_in_place_rechecks_the_extension_before_persistence(
    mode, upload, monkeypatch
):
    row = (
        ReviewedFile() if mode == "insert" else ReviewedFile.objects.create(document="initial.pdf")
    )
    stored = []

    def save(name, content, **kwargs):
        stored.append(name)
        return name

    monkeypatch.setattr(ReviewedFile._meta.get_field("document").storage, "save", save)
    row.document = SimpleUploadedFile("draft.pdf", b"file") if upload else "draft.pdf"
    row.title = "rename"
    with CaptureQueriesContext(connection) as sql, pytest.raises(NovaValidationError) as exc:
        row.save(update_fields=["document", "title"] if mode == "partial" else None)
    assert exc.value.details == {"document": "invalid"}
    assert "draft" not in str(exc.value)
    assert stored == []
    assert not any(q["sql"].startswith(("INSERT ", "UPDATE ")) for q in sql)
    expected = [] if mode == "insert" else [("initial.pdf", "original")]
    assert list(ReviewedFile.objects.values_list("document", "title")) == expected


def test_valid_rename_rechecks_new_name_without_revalidating_untouched_files(monkeypatch):
    field = ReviewedFile._meta.get_field("document")
    seen = []
    monkeypatch.setattr(
        field, "validators", [*field.validators, lambda value: seen.append(value.name)]
    )
    row = ReviewedFile.objects.create(document="draft.pdf", title="approve")
    assert seen == ["draft.pdf", "approved.pdf"]
    assert ReviewedFile.objects.get().document.name == "approved.pdf"
    seen.clear()
    row.save()
    assert seen == ["approved.pdf"]

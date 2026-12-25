"""Validation reads must not become writes on a deferred Django instance."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class Draft(NovaModel):
    title = models.CharField(max_length=64)
    note = models.CharField(max_length=64)
    views = models.IntegerField(default=0)

    class Meta:
        app_label = "tests"


@pytest.fixture
def drafts():
    original = Draft.objects.create(title="before", note="original", views=3)
    return Draft.objects.filter(pk=original.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_only_save_preserves_an_interleaved_write(drafts, strict, asynchronous, monkeypatch):
    monkeypatch.setattr(Draft, "_nova_config", NovaConfig(strict_validation=strict))
    item = drafts.only("title").get()
    item.title = "after"
    writes = []

    def commit_change():
        try:
            return Draft.objects.filter(pk=item.pk).update(note="other writer", views=8)
        finally:
            connection.close()

    def other_writer(sender, instance, update_fields, **kwargs):
        # Commit on a separate connection after validation, before the first UPDATE.
        writes.append(update_fields)
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(commit_change).result(timeout=10) == 1

    pre_save.connect(other_writer, sender=Draft)
    try:
        if asynchronous:
            async_to_sync(item.asave)()
        else:
            item.save()
    finally:
        pre_save.disconnect(other_writer, sender=Draft)

    assert drafts.values_list("title", "note", "views").get() == ("after", "other writer", 8)
    assert writes == [frozenset({"title"})]
    assert item.get_deferred_fields() == {"note", "views"}


@pytest.mark.parametrize("explicit", [False, True])
def test_clean_reads_do_not_expand_the_current_or_next_update(drafts, monkeypatch, explicit):
    item = drafts.defer("note").get()
    item.title = "after"
    seen = []

    def clean(self):
        seen.append(self.note)

    monkeypatch.setattr(Draft, "clean", clean)
    with CaptureQueriesContext(connection) as queries:
        item.save(update_fields=(name for name in ["title"]) if explicit else None)

    [sql] = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
    assert '"title"' in sql and '"note"' not in sql
    assert ('"views"' in sql) is not explicit
    assert seen and set(seen) == {"original"}
    assert item.get_deferred_fields() == {"note"}

    drafts.update(note="changed")
    item.title = "again"
    item.save()
    assert drafts.values_list("title", "note").get() == ("again", "changed")


def test_failed_validation_does_not_expand_a_retry(drafts):
    item = drafts.only("title").get()
    item.title = ""
    with pytest.raises(NovaValidationError):
        item.save()
    assert item.get_deferred_fields() == {"note", "views"}
    drafts.update(note="changed")
    item.title = "valid"
    item.save()
    assert drafts.get().note == "changed"


def test_assignment_before_save_includes_the_previously_deferred_field(drafts):
    item = drafts.only("title").get()
    item.views = 12
    item.save(force_update=True)
    assert drafts.get().views == 12
    assert item.get_deferred_fields() == {"note"}


def test_deferred_column_still_participates_in_validation(drafts):
    item = drafts.only("title").get()
    drafts.update(note="")
    item.title = "after"
    with pytest.raises(NovaValidationError) as error:
        item.save()
    assert error.value.details == {"note": "blank"}
    assert drafts.get().title == "before"
    assert item.get_deferred_fields() == {"note", "views"}


def test_clean_cannot_silently_change_an_omitted_column(drafts, monkeypatch):
    item = drafts.only("title").get()
    item.title = "after"

    def mirror_title(self):
        self.note = self.title

    monkeypatch.setattr(Draft, "clean", mirror_title)
    with pytest.raises(NovaValidationError, match="requires a full save"):
        item.save()
    assert drafts.values_list("title", "note").get() == ("before", "original")
    assert item.get_deferred_fields() == {"note", "views"}

    item.note = "after"
    item.save()
    assert drafts.values_list("title", "note").get() == ("after", "after")


def test_deferred_values_are_loaded_once_and_an_explicit_target_is_kept(drafts):
    item = drafts.only("title").get()
    with CaptureQueriesContext(connection) as queries:
        item.save()
    assert len([q for q in queries if q["sql"].startswith("SELECT ")]) == 1
    assert item.get_deferred_fields() == {"note", "views"}
    item.save(update_fields=["note"])
    assert item.get_deferred_fields() == {"views"}
    assert item.note == "original"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rule", ["schema", "clean", "normalize"])
@pytest.mark.parametrize("new_limit", [4, 9])
def test_deferred_edits_check_the_committed_limit(drafts, monkeypatch, rule, new_limit):
    from django.core.exceptions import ValidationError
    from pydantic import BaseModel, model_validator

    class Limit(BaseModel):
        title: str
        views: int

        @model_validator(mode="after")
        def validate_views(self):
            if self.views > int(self.title):
                raise ValueError("over limit")
            return self

    def check_limit(self):
        if rule == "normalize":
            self.views = min(self.views, int(self.title))
            return
        if self.views > int(self.title):
            raise ValidationError("over limit")

    if rule == "schema":
        monkeypatch.setattr(Draft, "_nova_config", NovaConfig(pydantic_schema=Limit))
    else:
        monkeypatch.setattr(Draft, "clean", check_limit)
    drafts.update(title="10")
    item = drafts.only("views").get()
    item.views = 7

    def change_limit():
        try:
            return Draft.objects.filter(pk=item.pk).update(title=str(new_limit))
        finally:
            connection.close()

    def before_write(sender, **kwargs):
        # Both individual changes are valid against the original row.
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(change_limit).result(timeout=10) == 1

    pre_save.connect(before_write, sender=Draft)
    try:
        if new_limit < 7:
            with pytest.raises(NovaValidationError):
                item.save()
        else:
            item.save()
    finally:
        pre_save.disconnect(before_write, sender=Draft)

    assert drafts.values_list("views", "title").get() == (
        3 if new_limit < 7 else 7,
        str(new_limit),
    )
    assert item.get_deferred_fields() == {"note", "title"}


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_rejected_explicit_save_restores_the_retry_projection(
    drafts, strict, asynchronous, monkeypatch
):
    monkeypatch.setattr(Draft, "_nova_config", NovaConfig(strict_validation=strict))
    item = drafts.only("title").get()
    save = async_to_sync(item.asave) if asynchronous else item.save
    item.title = ""
    item.views = 4  # A caller assignment belongs in the retry, even after failure.
    with pytest.raises(NovaValidationError):
        save(update_fields=["title", "note"])
    deferred = item.get_deferred_fields()

    assert drafts.update(note="other writer") == 1
    item.title = "fixed"
    with CaptureQueriesContext(connection) as queries:
        save()

    assert drafts.values_list("title", "note", "views").get() == ("fixed", "other writer", 4)
    assert deferred == {"note"}
    [sql] = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
    assert connection.ops.quote_name("note") not in sql


def test_rejected_projection_discards_an_explicit_validation_read(drafts, monkeypatch):
    item = drafts.only("title").get()
    item.title = "edited"
    item.views = 4

    def normalize(self):
        if self.views == 3:
            self.title = "normalized"

    monkeypatch.setattr(Draft, "clean", normalize)
    with pytest.raises(NovaValidationError, match="requires a full save"):
        item.save(update_fields=["title", "note"])

    assert item.get_deferred_fields() == {"note"}
    assert drafts.values_list("title", "note", "views").get() == ("before", "original", 3)

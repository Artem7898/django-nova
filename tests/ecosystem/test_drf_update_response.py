"""PATCH reports the row on the writer without replacing unrelated local edits."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, connections, models
from django.db.models.signals import post_save
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel
from rest_framework import serializers
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations, Author, Tag

pytestmark = pytest.mark.django_db


class UpdateData(BaseModel):
    title: str
    note: str


class UpdateStory(NovaModel):
    title = models.CharField(max_length=40)
    note = models.CharField(max_length=40)
    internal = models.CharField(max_length=40, default="private")
    _nova_config = NovaConfig(pydantic_schema=UpdateData)

    class Meta:
        app_label = "tests"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("deferred", [False, True])
def test_patch_response_includes_an_independent_commit(deferred):
    story = UpdateStory.objects.create(title="before", note="old")

    def other_writer():
        try:
            return UpdateStory.objects.filter(pk=story.pk).update(note="concurrent")
        finally:
            connection.close()

    class StoryView(ModelViewSet):
        queryset = UpdateStory.objects.only("title") if deferred else UpdateStory.objects.all()
        serializer_class = to_drf_serializer(UpdateStory)

        def perform_update(self, serializer):
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(other_writer).result(timeout=10) == 1
            super().perform_update(serializer)

    request = APIRequestFactory().patch("/", {"title": "after"}, format="json")
    with CaptureQueriesContext(connection) as queries:
        response = StoryView.as_view({"patch": "partial_update"})(request, pk=story.pk)

    assert response.status_code == 200
    assert response.data == {"id": story.pk, "title": "after", "note": "concurrent"}
    assert UpdateStory.objects.values_list("title", "note").get() == ("after", "concurrent")
    [update] = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
    assert '"note"' not in update and '"internal"' not in update


@pytest.mark.parametrize("direct", [False, True])
def test_repeated_updates_snapshot_the_writer_before_returning(direct, django_assert_num_queries):
    story = UpdateStory.objects.create(title="before", note="old")
    rows = UpdateStory.objects.filter(pk=story.pk)
    form = to_drf_serializer(UpdateStory)(story, data={"title": "after"}, partial=True)
    form.is_valid(raise_exception=True)
    story.note = "local draft"

    for note in ("first", "second"):
        rows.update(note=note)
        if direct:
            assert form.update(story, form.validated_data) is story
        else:
            assert form.save() is story
        assert story.note == "local draft"

    rows.update(note="later")
    with django_assert_num_queries(0):
        assert form.data["note"] == "second"
    assert rows.get().note == "later"


def test_empty_patch_and_direct_updates_invalidate_old_responses():
    story = UpdateStory.objects.create(title="before", note="old")
    form = to_drf_serializer(UpdateStory)(story, data={}, partial=True)
    form.is_valid(raise_exception=True)
    UpdateStory.objects.update(note="first")
    with CaptureQueriesContext(connection) as queries:
        form.save()
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert form.data["note"] == "first"
    UpdateStory.objects.update(note="second")
    form.update(story, {"title": "after"})
    assert form.data["note"] == "second"
    form.update(story, {"title": "last", "note": "supplied"})
    assert form.data == {"id": story.pk, "title": "last", "note": "supplied"}


def test_readback_failure_rolls_back_parent_write_and_deletion():
    story = UpdateStory.objects.create(title="before", note="old")
    form = to_drf_serializer(UpdateStory)(story, data={"title": "after"}, partial=True)
    form.is_valid(raise_exception=True)

    def remove(sender, instance, **kwargs):
        sender.objects.filter(pk=instance.pk).delete()

    post_save.connect(remove, sender=UpdateStory)
    try:
        with pytest.raises(serializers.ValidationError) as error:
            form.save()
    finally:
        post_save.disconnect(remove, sender=UpdateStory)

    assert error.value.get_codes() == ["missing_instance"]
    assert UpdateStory.objects.values_list("title", "note").get() == ("before", "old")


def test_full_update_without_omitted_response_columns_avoids_a_reload():
    story = UpdateStory.objects.create(title="before", note="old")
    form = to_drf_serializer(UpdateStory)(story, data={"title": "after", "note": "new"})
    form.is_valid(raise_exception=True)
    with CaptureQueriesContext(connection) as queries:
        form.save()
        assert form.data["note"] == "new"
    statements = [q["sql"] for q in queries if q["sql"].startswith(("SELECT", "UPDATE"))]
    assert [statement.split()[0] for statement in statements] == ["SELECT", "SELECT", "UPDATE"]


def test_response_includes_post_save_changes_and_custom_attributes():
    base = to_drf_serializer(UpdateStory)

    class AnnotatedStory(base):
        label = serializers.CharField(read_only=True)

        class Meta(base.Meta):
            fields = ["title", "note", "label"]

    def set_note(sender, instance, **kwargs):
        sender.objects.filter(pk=instance.pk).update(note="signal")

    story = UpdateStory.objects.create(title="before", note="old")
    story.label = "annotation"
    form = AnnotatedStory(story, data={"title": "after"}, partial=True)
    form.is_valid(raise_exception=True)
    post_save.connect(set_note, sender=UpdateStory)
    try:
        form.save()
    finally:
        post_save.disconnect(set_note, sender=UpdateStory)
    assert form.data == {"title": "after", "note": "signal", "label": "annotation"}


def test_foreign_key_snapshot_preserves_local_related_object_and_changed_links():
    first = Author.objects.create(name="first")
    second = Author.objects.create(name="second")
    tag = Tag.objects.create(name="tag")
    (story,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="before", author=first)]
    )
    form = to_drf_serializer(ArticleWithRelations)(story, data={"tags": [tag.pk]}, partial=True)
    form.is_valid(raise_exception=True)
    ArticleWithRelations.objects.update(title="concurrent", author=second)
    form.save()
    assert (form.data["title"], form.data["author"], form.data["tags"]) == (
        "concurrent",
        second.pk,
        [tag.pk],
    )
    assert story.author is first
    original = form.to_representation(story)
    assert original["author"] == second.pk
    (other,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="other", author=first)]
    )
    assert form.to_representation(other)["author"] == first.pk


def test_response_uses_writer_and_leaves_unrelated_columns_deferred(django_assert_num_queries):
    alias = "nova_update_response"
    db = ConnectionHandler(
        {"default": {}, alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )[alias]
    connections[alias] = db
    try:
        with db.schema_editor() as editor:
            editor.create_model(UpdateStory)
        rows = UpdateStory.objects.using(alias)
        rows.create(title="before", note="old")
        story = rows.defer("internal").get()
        form = to_drf_serializer(UpdateStory)(story, data={"title": "after"}, partial=True)
        form.is_valid(raise_exception=True)
        rows.update(note="writer")
        before = story.get_deferred_fields()
        with django_assert_num_queries(0):
            form.save()
            assert form.data["note"] == "writer"
        assert story.get_deferred_fields() == before == {"internal"}
    finally:
        del connections[alias]
        db.close()


class WithAuthor(models.Manager):
    def get_queryset(self):
        return super().get_queryset().select_related("author")


class AttributedStory(NovaModel):
    title = models.CharField(max_length=40)
    note = models.CharField(max_length=40)
    author = models.ForeignKey(Author, on_delete=models.CASCADE)
    objects = models.Manager()
    with_author = WithAuthor()
    _nova_config = NovaConfig(pydantic_schema=UpdateData)

    class Meta:
        app_label = "tests"
        base_manager_name = "with_author"


def test_response_projection_allows_a_base_manager_join_outside_the_serializer():
    author = Author.objects.create(name="author")
    story = AttributedStory.objects.create(title="before", note="old", author=author)
    form = to_drf_serializer(AttributedStory)(story, data={"title": "after"}, partial=True)
    form.is_valid(raise_exception=True)
    AttributedStory.objects.update(note="current")
    form.save()
    assert form.data == {"id": story.pk, "title": "after", "note": "current"}

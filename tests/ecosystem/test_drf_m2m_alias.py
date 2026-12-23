"""Generated M2M writes must resolve keys and commit on the parent's database."""

import pytest
from django.db import connections
from django.db.models.signals import m2m_changed
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations as Article
from tests.models import Author, Tag, TagSchema


class ArticleInput(BaseModel):
    title: str
    tags: list[TagSchema] = Field(default_factory=list)


@pytest.fixture
def other_article(monkeypatch, transactional_db):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", ArticleInput)
    alias = "nova_drf_write"
    other = ConnectionHandler(
        {"default": {}, alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )[alias]
    connections[alias] = other
    try:
        with other.schema_editor() as editor:
            for model in (Author, Tag, Article):
                editor.create_model(model)
        Author.objects.using(alias).bulk_create([Author(pk=1, name="Author")])
        Tag.objects.using(alias).bulk_create([Tag(pk=7, name="Target"), Tag(pk=9, name="Old")])
        (article,) = Article.objects.using(alias).bulk_create(
            [Article(title="Before", author_id=1)]
        )
        article.tags.add(9)
        Tag.objects.bulk_create([Tag(pk=7, name="Another"), Tag(pk=8, name="Wrong")])
        yield article
    finally:
        del connections[alias]
        other.close()


@pytest.mark.parametrize("override", [False, True])
def test_m2m_resolves_on_parent_database(other_article, override):
    data = {"title": "After"}
    selection = {"tags": [7]}
    if not override:
        data.update(selection)
    serializer = to_drf_serializer(Article)(other_article, data=data, partial=True)
    with CaptureQueriesContext(connections["default"]) as queries:
        serializer.is_valid(raise_exception=True)
        serializer.save(**(selection if override else {}))
    assert len(queries) == 0
    other_article.refresh_from_db()
    assert other_article.title == "After"
    assert other_article.tags.get().name == "Target"


def test_m2m_rejects_default_only_key_before_parent_update(other_article):
    serializer = to_drf_serializer(Article)(other_article, data={"title": "After"}, partial=True)
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError):
        serializer.save(tags=[8])
    other_article.refresh_from_db()
    assert other_article.title == "Before"
    assert other_article.tags.get().pk == 9


def test_m2m_signal_failure_rolls_back_the_parent(other_article):
    def reject_change(sender, action, **kwargs):
        if action == "pre_add":
            raise ValueError("Rejected link")

    through = Article.tags.through
    serializer = to_drf_serializer(Article)(other_article, data={"title": "After"}, partial=True)
    serializer.is_valid(raise_exception=True)
    m2m_changed.connect(reject_change, sender=through)
    try:
        with pytest.raises(ValueError, match="Rejected link"):
            serializer.save(tags=[Tag.objects.using(other_article._state.db).get(pk=7)])
    finally:
        m2m_changed.disconnect(reject_change, sender=through)
    other_article.refresh_from_db()
    assert other_article.title == "Before"
    assert other_article.tags.get().pk == 9


def test_instance_override_rejects_a_foreign_row_with_the_same_key(other_article):
    foreign = Tag.objects.get(pk=7)
    serializer = to_drf_serializer(Article)(other_article, data={"title": "After"}, partial=True)
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError) as error:
        serializer.save(tags=[foreign])
    assert "tags" in error.value.detail
    other_article.refresh_from_db()
    assert other_article.title == "Before"
    assert other_article.tags.get().pk == 9

"""DRF must validate the actual link selection before it writes the parent."""

import pytest
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from nova.ecosystem import to_drf_serializer
from tests.models import ArticleWithRelations as Article
from tests.models import Author, Tag, TagSchema


class Input(BaseModel):
    title: str
    tags: list[TagSchema] = Field(default_factory=list)


@pytest.fixture
def article(db):
    author = Author.objects.create(name="Writer")
    (row,) = Article.objects.bulk_create([Article(title="Story", author=author)])
    Tag.objects.bulk_create(
        [Tag(pk=1, name="One"), Tag(pk=7, name="Seven"), Tag(pk=9, name="Nine")]
    )
    row.tags.add(9)
    return row


@pytest.mark.parametrize("tags", [[1.5], [1, True], [999], [Tag(pk=999)]])
def test_many_rejects_invalid_save_override_before_first_insert(article, monkeypatch, tags):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Second", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError) as exc:
        serializer.save(author=article.author, tags=tags)
    assert "tags" in exc.value.detail
    assert list(Article.objects.values_list("title", flat=True)) == ["Story"]


def test_many_reuses_validated_generator_for_each_item(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Input)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Second", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    saved = serializer.save(author=article.author, tags=iter([" +001 "]))
    assert [row.tags.get().pk for row in saved] == [1, 1]

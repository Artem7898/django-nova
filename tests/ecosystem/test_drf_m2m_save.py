"""DRF must validate the actual link selection before it writes the parent."""

import pytest
from pydantic import BaseModel, Field, model_validator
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


class Domain(Input):
    @model_validator(mode="after")
    def check_visibility(self):
        if self.title == "Draft" and any(tag.name == "Nine" for tag in self.tags):
            raise ValueError("Draft articles cannot be public")
        return self


def test_patch_validates_omitted_m2m_without_overwriting_it(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer_class = to_drf_serializer(Article)
    rejected = serializer_class(article, data={"title": "Draft"}, partial=True)
    assert not rejected.is_valid()
    assert "non_field_errors" in rejected.errors
    accepted = serializer_class(article, data={"title": "Edit"}, partial=True)
    accepted.is_valid(raise_exception=True)
    assert "tags" not in accepted.validated_data
    accepted.save()
    article.refresh_from_db()
    assert article.title == "Edit"
    assert article.tags.get().pk == 9


@pytest.mark.parametrize(
    ("data", "override"),
    [
        ({"title": "Draft", "tags": [7]}, {"tags": [9]}),
        ({"title": "Edit", "tags": [9]}, {"title": "Draft"}),
    ],
)
def test_save_rechecks_final_domain_rule(article, monkeypatch, data, override):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer = to_drf_serializer(Article)(article, data=data, partial=True)
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError) as exc:
        serializer.save(**override)
    assert "non_field_errors" in exc.value.detail
    article.refresh_from_db()
    assert article.title == "Story"
    assert article.tags.get().pk == 9


def test_batch_validates_every_final_selection_before_save(article, monkeypatch):
    monkeypatch.setattr(Article._nova_config, "pydantic_schema", Domain)
    serializer = to_drf_serializer(Article)(
        data=[{"title": "First", "tags": [7]}, {"title": "Draft", "tags": [7]}], many=True
    )
    serializer.is_valid(raise_exception=True)
    with pytest.raises(ValidationError):
        serializer.save(author=article.author, tags=[9])
    assert list(Article.objects.values_list("title", flat=True)) == ["Story"]

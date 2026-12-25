"""Form updates must distinguish omitted fields from explicit values."""

import pytest
from django.db import models
from django.http import QueryDict
from pydantic import BaseModel, Field
from rest_framework import serializers
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.ecosystem import to_drf_serializer
from tests.models import Article, Tag, TagSchema

pytestmark = pytest.mark.django_db


class FormArticleSchema(BaseModel):
    title: str
    published: bool
    tags: list[TagSchema] = Field(default_factory=list)


class FormArticle(NovaModel):
    title = models.CharField(max_length=100)
    published = models.BooleanField(default=True)
    tags = models.ManyToManyField(Tag, blank=True)

    _nova_config = NovaConfig(pydantic_schema=FormArticleSchema)

    class Meta:
        app_label = "tests"


class ArticleView(ModelViewSet):
    queryset = FormArticle.objects.all()
    serializer_class = to_drf_serializer(FormArticle)


@pytest.fixture
def article():
    row = FormArticle.objects.create(title="Original")
    row.tags.add(Tag.objects.create(name="original"))
    return row


@pytest.mark.parametrize(
    ("method", "transport"),
    [("put", "multipart"), ("put", "urlencoded"), ("put", "json"), ("patch", "multipart")],
)
def test_update_preserves_omitted_optional_fields(article, method, transport):
    tag = article.tags.get()
    factory = APIRequestFactory()
    if transport == "urlencoded":
        request = factory.put("/", "title=Edited", content_type="application/x-www-form-urlencoded")
    else:
        request = getattr(factory, method)("/", {"title": "Edited"}, format=transport)

    action = "update" if method == "put" else "partial_update"
    response = ArticleView.as_view({method: action})(request, pk=article.pk)

    assert response.status_code == 200
    article.refresh_from_db()
    assert (article.title, article.published, list(article.tags.all())) == ("Edited", True, [tag])
    assert response.data["tags"] == [tag.pk]
    assert response.data["published"] is True


def test_omitted_checkbox_on_a_model_without_relations(monkeypatch):
    class ArticleForm(BaseModel):
        title: str
        published: bool

    monkeypatch.setattr(Article._nova_config, "pydantic_schema", ArticleForm)
    row = Article.objects.create(title="Original", body="Article", published=True)
    serializer = to_drf_serializer(Article)(row, data=QueryDict("title=Edited"))
    serializer.is_valid(raise_exception=True)
    assert serializer.validated_data == {"title": "Edited"}
    serializer.save()

    row.refresh_from_db()
    assert (row.title, row.published) == ("Edited", True)


def test_multipart_put_writes_explicit_false_and_every_selected_tag(article):
    tags = [Tag.objects.create(name=name) for name in ("news", "review")]
    data = {"title": "Edited", "published": "false", "tags": [tag.pk for tag in tags]}

    request = APIRequestFactory().put("/", data, format="multipart")
    response = ArticleView.as_view({"put": "update"})(request, pk=article.pk)

    assert response.status_code == 200
    article.refresh_from_db()
    assert article.published is False
    assert set(article.tags.all()) == set(tags)


def test_json_put_can_explicitly_clear_an_optional_relation(article):
    request = APIRequestFactory().put("/", {"title": "Edited", "tags": []}, format="json")
    response = ArticleView.as_view({"put": "update"})(request, pk=article.pk)

    assert response.status_code == 200
    article.refresh_from_db()
    assert not article.tags.exists()
    assert article.published is True


def test_form_omission_keeps_required_checks_and_create_semantics(article):
    serializer = ArticleView.serializer_class(article, data=QueryDict("published=false"))
    assert not serializer.is_valid()
    assert serializer.errors["title"][0].code == "required"

    create = ArticleView.serializer_class(data=QueryDict("title=Draft"))
    create.is_valid(raise_exception=True)
    assert create.save().published is False


def test_form_omission_cannot_bypass_a_required_selection(article, monkeypatch):
    monkeypatch.setattr(FormArticle._meta.get_field("tags"), "blank", False)
    serializer = ArticleView.serializer_class(article, data=QueryDict("title=Edited"))
    assert not serializer.is_valid()
    assert serializer.errors["tags"][0].code == "empty"


def test_declared_form_fields_keep_drf_omission_policy(article):
    class CheckboxForm(ArticleView.serializer_class):
        published = serializers.BooleanField(required=False)
        tags = serializers.PrimaryKeyRelatedField(
            many=True, queryset=Tag.objects.all(), required=False
        )

    serializer = CheckboxForm(article, data=QueryDict("title=Edited"))
    serializer.is_valid(raise_exception=True)

    assert serializer.validated_data == {"title": "Edited", "published": False, "tags": []}


def test_omitted_form_fields_do_not_run_input_validators_or_overwrite_new_links(article):
    class EditForm(ArticleView.serializer_class):
        def validate_tags(self, tags):
            pytest.fail("No list of tags was supplied")

        def validate_published(self, published):
            pytest.fail("No checkbox was supplied")

    serializer = EditForm(article, data=QueryDict("title=Edited"))
    serializer.is_valid(raise_exception=True)
    assert serializer.validated_data == {"title": "Edited"}
    newer = Tag.objects.create(name="newer")
    article.tags.set([newer])
    serializer.save()

    assert list(article.tags.all()) == [newer]

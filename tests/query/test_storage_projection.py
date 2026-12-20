"""Django accepts FK storage attributes as intermediate projection segments."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from tests.models import ArticleDeep, AuthorDeep, AuthorDeepSchema, Profile


class Byline(BaseModel):
    author: AuthorDeepSchema


class FeatureSchema(BaseModel):
    article: Byline


@pytest.mark.django_db(transaction=True)
@isolate_apps()
def test_nested_storage_names_keep_projection_and_required_joins(django_assert_num_queries):
    class Feature(NovaModel):
        article = models.ForeignKey(ArticleDeep, on_delete=models.CASCADE, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=FeatureSchema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    author = AuthorDeep.objects.create(name="Ada", profile=Profile.objects.create(bio="Writer"))
    (article,) = ArticleDeep.objects.bulk_create([ArticleDeep(title="News", author=author)])
    with connection.schema_editor() as ddl:
        ddl.create_model(Feature)
    try:
        Feature.objects.bulk_create([Feature(article=article)])
        with django_assert_num_queries(1):
            row = Feature.objects.only("article_id__author_id__name").auto().get()
            assert row.article.get_deferred_fields() == {"title"}
            assert row.to_pydantic().article.author.profile.bio == "Writer"

        with django_assert_num_queries(1):
            row = (
                Feature.objects.defer("article_id__author_id__profile_id", "article__title")
                .auto()
                .get()
            )
            assert row.article.get_deferred_fields() == {"title"}
            assert row.to_pydantic().article.author.name == "Ada"

        async def render():
            (fresh,) = await Feature.async_objects.only("article__author_id__name").aauto().alist()
            return fresh.to_pydantic().article.author.profile.bio

        assert async_to_sync(render)() == "Writer"
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Feature)

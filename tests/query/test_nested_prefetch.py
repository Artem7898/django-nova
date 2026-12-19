"""Collection prefetches must retain the path through their parent joins."""

from __future__ import annotations

import pytest
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from tests.models import ArticleWithRelations, Author, Hub, HubSchema, Item, Tag, TagSchema


class ArticleTags(BaseModel):
    tags: list[TagSchema]


class EnvelopeSchema(BaseModel):
    hub: HubSchema
    article: ArticleTags


@pytest.mark.django_db(transaction=True)
@isolate_apps()
def test_auto_prefetches_nested_reverse_and_many_to_many_relations(django_assert_num_queries):
    class Envelope(NovaModel):
        hub = models.ForeignKey(Hub, on_delete=models.CASCADE, related_name="+")
        article = models.ForeignKey(
            ArticleWithRelations, on_delete=models.CASCADE, related_name="+"
        )
        _nova_config = NovaConfig(pydantic_schema=EnvelopeSchema)

        class Meta:
            app_label = "tests"

    (hub,) = Hub.objects.bulk_create([Hub(name="Hub")])
    Item.objects.bulk_create([Item(title="Entry", hub=hub)])
    author = Author.objects.create(name="Writer")
    (article,) = ArticleWithRelations.objects.bulk_create(
        [ArticleWithRelations(title="Story", author=author)]
    )
    article.tags.add(Tag.objects.create(name="Topic"))

    with connection.schema_editor() as ddl:
        ddl.create_model(Envelope)
    try:
        Envelope.objects.bulk_create([Envelope(hub=hub, article=article)])
        with django_assert_num_queries(3):
            envelope = Envelope.objects.all().auto().get()
        with django_assert_num_queries(0):
            assert [entry.title for entry in envelope.hub.items.all()] == ["Entry"]
            assert [tag.name for tag in envelope.article.tags.all()] == ["Topic"]
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Envelope)

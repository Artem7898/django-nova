"""Collection prefetches must retain the path through their parent joins."""

from __future__ import annotations

from typing import Optional

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models
from django.test.utils import isolate_apps
from pydantic import BaseModel, create_model

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from tests.models import (
    ArticleWithRelations,
    Author,
    Hub,
    HubSchema,
    Item,
    ItemSchema,
    Tag,
    TagSchema,
)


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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("annotation", ["Optional[list[ItemSchema]]", "list[ItemSchema] | None"])
@isolate_apps()
def test_optional_nested_collection_is_loaded_for_sync_and_async(
    annotation, django_assert_num_queries
):
    hub_schema = create_model("OptionalHub", items=(annotation, None))
    hub_schema.model_rebuild(_types_namespace={"Optional": Optional, "ItemSchema": ItemSchema})
    envelope_schema = create_model("OptionalEnvelope", hub=(hub_schema, ...))

    class Envelope(NovaModel):
        hub = models.ForeignKey(Hub, on_delete=models.CASCADE, related_name="+")
        _nova_config = NovaConfig(pydantic_schema=envelope_schema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    (hub,) = Hub.objects.bulk_create([Hub(name="Hub")])
    Item.objects.bulk_create([Item(title="Entry", hub=hub)])
    with connection.schema_editor() as ddl:
        ddl.create_model(Envelope)
    try:
        Envelope.objects.bulk_create([Envelope(hub=hub) for _ in range(3)])

        def titles(rows):
            return [[entry.title for entry in row.hub.items.all()] for row in rows]

        with django_assert_num_queries(2):
            rows = list(Envelope.objects.all().auto())
        with django_assert_num_queries(0):
            assert titles(rows) == [["Entry"]] * 3

        async def read():
            return titles(await Envelope.async_objects.all().aauto().alist())

        assert async_to_sync(read)() == [["Entry"]] * 3
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Envelope)


class GuestSchema(BaseModel):
    name: str


class EntrySchema(BaseModel):
    details: GuestSchema
    schedule: GuestSchema
    guest: GuestSchema | None
    notes: list[GuestSchema]


class ScheduleSchema(BaseModel):
    entries: list[EntrySchema] | None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("asynchronous", [False, True])
@isolate_apps("tests")
def test_collection_prefetches_foreign_keys_of_each_item(asynchronous, django_assert_num_queries):
    class Schedule(NovaModel):
        name = models.CharField(max_length=40)
        _nova_config = NovaConfig(pydantic_schema=ScheduleSchema)
        async_objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    class Entry(NovaModel):
        schedule = models.ForeignKey(
            Schedule, on_delete=models.CASCADE, related_name="entries", related_query_name="entry"
        )
        guest = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="+", null=True)
        notes = models.JSONField()

        @property
        def details(self):
            return {"name": "computed"}

        class Meta:
            app_label = "tests"

    with connection.schema_editor() as ddl:
        ddl.create_model(Schedule)
        ddl.create_model(Entry)
    try:
        (schedule,) = Schedule.objects.bulk_create([Schedule(name="Meeting")])
        authors = Author.objects.bulk_create([Author(name=name) for name in "ABC"])
        Entry.objects.bulk_create(
            [Entry(schedule=schedule, guest=guest, notes=[{"name": "OK"}]) for guest in authors]
        )

        def verify(row):
            guests = sorted(
                (entry.guest.name, entry.notes[0]["name"]) for entry in row.entries.all()
            )
            assert guests == [("A", "OK"), ("B", "OK"), ("C", "OK")]
            assert [entry.schedule.name for entry in row.entries.all()] == ["Meeting"] * 3
            assert [entry.details["name"] for entry in row.entries.all()] == ["computed"] * 3

        async def read():
            (row,) = await Schedule.async_objects.all().aauto().alist()
            verify(row)

        if asynchronous:
            with django_assert_num_queries(3):
                async_to_sync(read)()
        else:
            with django_assert_num_queries(3):
                row = Schedule.objects.all().auto().get()
            with django_assert_num_queries(0):
                verify(row)
    finally:
        with connection.schema_editor() as ddl:
            ddl.delete_model(Entry)
            ddl.delete_model(Schedule)

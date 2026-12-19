"""Database selection for async manager operations."""

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, connections, models
from django.db.utils import ConnectionHandler
from django.test.utils import isolate_apps

from nova.async_orm import AsyncNovaManager
from tests.models import AsyncArticle


def test_async_manager_preserves_alias_and_hints() -> None:
    hints = {"instance": AsyncArticle()}
    queryset = AsyncArticle.objects.db_manager("other", hints=hints).all()
    assert queryset.db == "other"
    assert queryset._hints == hints


@pytest.mark.django_db(transaction=True)
@isolate_apps("tests")
def test_async_manager_reads_and_creates_in_selected_database() -> None:
    class Record(models.Model):
        title = models.CharField(max_length=32)
        objects = AsyncNovaManager()

        class Meta:
            app_label = "tests"

    databases = ConnectionHandler(
        {
            "default": {},
            "async_other": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
        }
    )
    other = databases["async_other"]
    connections["async_other"] = other
    try:
        with other.schema_editor() as editor:
            editor.create_model(Record)
        with connection.schema_editor() as editor:
            editor.create_model(Record)
        try:
            Record.objects.create(title="primary")

            async def round_trip() -> None:
                manager = Record.objects.db_manager("async_other")
                created = await manager.acreate(title="secondary")
                assert created._state.db == "async_other"
                assert (await manager.aget()).title == "secondary"

            async_to_sync(round_trip)()
            assert Record.objects.get().title == "primary"
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(Record)
    finally:
        del connections["async_other"]
        other.close()

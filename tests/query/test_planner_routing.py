"""Explicit database selection must cover automatic prefetches at every level."""

from contextlib import nullcontext

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, connections, models
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext, isolate_apps, override_settings
from pydantic import BaseModel

from nova import NovaConfig, NovaModel
from nova.async_orm import AsyncNovaManager
from nova.db.router import _lag_tracker
from nova.query import QueryPlan


class AgencySchema(BaseModel):
    name: str


class WriterSchema(BaseModel):
    name: str
    agency: AgencySchema


class BookSchema(BaseModel):
    title: str
    writer: WriterSchema | None


@pytest.fixture
def catalog(transactional_db):
    with isolate_apps("tests"):

        class Agency(NovaModel):
            name = models.CharField(max_length=32)

            class Meta:
                app_label = "tests"

        class Writer(NovaModel):
            name = models.CharField(max_length=32)
            agency = models.ForeignKey(Agency, on_delete=models.CASCADE)

            class Meta:
                app_label = "tests"

        class Book(NovaModel):
            title = models.CharField(max_length=32)
            writer = models.ForeignKey(Writer, null=True, on_delete=models.SET_NULL)
            _nova_config = NovaConfig(pydantic_schema=BookSchema)
            async_objects = AsyncNovaManager()

            class Meta:
                app_label = "tests"

        replica = ConnectionHandler(
            {
                "default": {},
                "replica": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
            }
        )["replica"]
        connections["replica"] = replica
        try:
            for db in (connection, replica):
                with db.schema_editor() as editor:
                    editor.create_model(Agency)
                    editor.create_model(Writer)
                    editor.create_model(Book)
            try:
                for alias in ("default", "replica"):
                    Agency.objects.using(alias).bulk_create([Agency(pk=1, name=alias)])
                    Writer.objects.using(alias).bulk_create([Writer(pk=1, name=alias, agency_id=1)])
                    Book.objects.using(alias).bulk_create([Book(pk=1, title=alias, writer_id=1)])
                yield Book, Writer
            finally:
                with connection.schema_editor() as editor:
                    editor.delete_model(Book)
                    editor.delete_model(Writer)
                    editor.delete_model(Agency)
        finally:
            del connections["replica"]
            replica.close()


@pytest.mark.parametrize("alias", ["replica", "default"])
@pytest.mark.parametrize("asynchronous", [False, True])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_explicit_alias_wins_over_router_for_nullable_path(
    catalog, monkeypatch, alias, asynchronous
):
    book, writer = catalog
    other = "default" if alias == "replica" else "replica"
    monkeypatch.setattr(_lag_tracker, "get_lag", lambda: 0)

    def check(row):
        assert row.title == row._state.db == alias
        assert row.writer_id == 1
        assert row.writer is not None
        assert row.writer.name == row.writer._state.db == alias
        assert row.writer.agency.name == row.writer.agency._state.db == alias
        assert row.to_pydantic().writer.agency.name == alias

    async def read():
        (row,) = await book.async_objects.db_manager(alias).all().select_related().aauto().alist()
        check(row)

    for missing in (False, True):
        if missing:
            book.objects.using(other).update(writer_id=None)
            writer.objects.using(other).all().delete()
        scope = book.objects.all().using_replica() if alias == "default" else nullcontext()
        with scope, CaptureQueriesContext(connections[other]) as wrong_db:
            if asynchronous:
                async_to_sync(read)()
            else:
                check(book.objects.using(alias).select_related().auto().get())
        assert not wrong_db.captured_queries


@pytest.mark.parametrize("implicit", [False, True])
@pytest.mark.parametrize("joined", [False, True])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_existing_custom_prefetch_keeps_its_database(catalog, implicit, joined):
    book, writer = catalog
    writers = writer.objects.using("default")
    if joined:
        writers = writers.select_related("agency")
    custom = models.Prefetch("writer", queryset=writers)
    qs = book.objects.using("replica").prefetch_related(custom)
    if implicit:
        qs = qs.select_related()
    row = qs.auto().get()
    assert row.title == "replica"
    assert row.writer.name == row.writer.agency.name == "default"
    assert custom.queryset.db == "default"


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_non_joined_nested_prefetch_remains_on_explicit_database(catalog):
    book, _ = catalog
    query = book.objects.using("replica").apply_plan(QueryPlan(prefetch_related=["writer__agency"]))
    with CaptureQueriesContext(connection) as wrong_db:
        (row,) = query.iterator(chunk_size=10)
        assert row.title == row.writer.name == row.writer.agency.name == "replica"
    assert not wrong_db.captured_queries


@pytest.mark.parametrize("implicit", [False, True])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_existing_string_lookup_follows_explicit_alias(catalog, implicit):
    book, _ = catalog
    original = book.objects.using("replica").prefetch_related("writer")
    if implicit:
        query = original.select_related().auto()
    else:
        query = original.apply_plan(QueryPlan(prefetch_related=["writer__agency"]))
    with CaptureQueriesContext(connection) as wrong_db:
        row = query.get()
        assert row.title == row.writer.name == row.writer.agency.name == "replica"
    assert not wrong_db.captured_queries
    assert original._prefetch_related_lookups == ("writer",)

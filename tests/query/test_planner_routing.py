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


class RosterSchema(BaseModel):
    name: str
    writers: list[AgencySchema]


@pytest.fixture
def catalog(transactional_db):
    with isolate_apps("tests"):

        class Agency(NovaModel):
            name = models.CharField(max_length=32)
            slug = models.CharField(max_length=32, unique=True)
            notes = models.TextField(default="")
            async_objects = AsyncNovaManager()
            _nova_config = NovaConfig(pydantic_schema=RosterSchema)

            class Meta:
                app_label = "tests"

        class Writer(NovaModel):
            name = models.CharField(max_length=32)
            agency = models.ForeignKey(
                Agency, to_field="slug", related_name="writers", on_delete=models.CASCADE
            )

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
                    Agency.objects.using(alias).bulk_create([Agency(pk=1, name=alias, slug=alias)])
                    Writer.objects.using(alias).bulk_create(
                        [Writer(pk=1, name=alias, agency_id=alias)]
                    )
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


@pytest.mark.parametrize("method", ["only", "defer"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_prefetch_retains_projected_to_field_on_the_selected_database(catalog, method):
    _, writer = catalog
    agency = writer._meta.get_field("agency").related_model

    def project(manager):
        qs = manager.filter(pk=1)
        return qs.only("id", "name") if method == "only" else qs.defer("slug", "notes")

    def check(row):
        assert row.get_deferred_fields() == {"notes"}
        assert row.name == row.slug == row._state.db == "replica"
        assert [(w.name, w._state.db) for w in row.writers.all()] == [("replica", "replica")]

    async def read():
        (row,) = await project(agency.async_objects.db_manager("replica")).aauto().alist()
        check(row)

    # The primary key is stable but the secondary key has changed. The
    # primary's slug is first absent, then owned by someone else on replica.
    for occupied in (False, True):
        if occupied:
            agency.objects.using("replica").bulk_create([agency(pk=2, name="B", slug="default")])
            writer.objects.using("replica").bulk_create(
                [writer(pk=2, name="B's writer", agency_id="default")]
            )
        for asynchronous in (False, True):
            with (
                CaptureQueriesContext(connection) as primary,
                CaptureQueriesContext(connections["replica"]) as replica,
            ):
                if asynchronous:
                    async_to_sync(read)()
                else:
                    check(project(agency.objects.using("replica")).auto().get())
            assert len(primary) == 0
            assert len(replica) == 2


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


@pytest.mark.parametrize("columns", [("name",), ("name", "agency__name")])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_to_field_is_kept_on_joined_parent_without_narrowing_full_joins(catalog, columns):
    _, writer = catalog
    plan = QueryPlan(select_related=["agency"], prefetch_related=["agency__writers"])
    query = writer.objects.using("replica").only(*columns).apply_plan(plan)
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        row = query.get()
        assert row.agency.get_deferred_fields() == ({"notes"} if len(columns) > 1 else set())
        assert row.agency.name == row.agency.slug == row.agency._state.db == "replica"
        assert [w.name for w in row.agency.writers.all()] == ["replica"]
    assert len(primary) == 0
    assert len(replica) == 2


class Title(BaseModel):
    title: str


class WriterBooks(BaseModel):
    name: str
    book_set: list[Title]


class CatalogSchema(BaseModel):
    writers: list[WriterBooks]


@pytest.mark.parametrize("leaf_db", ["replica", "default"])
@pytest.mark.parametrize("with_string", [False, True])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_nested_custom_prefetch_binds_the_intermediate_collection(catalog, leaf_db, with_string):
    book, writer = catalog
    agency = writer._meta.get_field("agency").related_model
    agency._nova_config = NovaConfig(pydantic_schema=CatalogSchema)
    book.objects.using(leaf_db).bulk_create([book(pk=2, title="excluded", writer_id=1)])
    books = book.objects.using(leaf_db).filter(pk=1)
    custom = models.Prefetch("writers__book_set", queryset=books)
    paths = ("writers", custom) if with_string else (custom,)

    def check(row):
        (author,) = row.writers.all()
        (item,) = author.book_set.all()
        assert row._state.db == author._state.db == author.name == "replica"
        assert item.title == item._state.db == leaf_db

    async def read():
        query = agency.async_objects.db_manager("replica").all().prefetch_related(*paths)
        (row,) = await query.aauto().alist()
        check(row)

    for asynchronous in (False, True):
        with (
            CaptureQueriesContext(connection) as primary,
            CaptureQueriesContext(connections["replica"]) as replica,
        ):
            if asynchronous:
                async_to_sync(read)()
            else:
                check(agency.objects.using("replica").prefetch_related(*paths).auto().get())
        assert len(primary) == int(leaf_db == "default")
        assert len(primary) + len(replica) == 3
        assert custom.queryset is books


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_custom_prefetch_propagates_alias_without_explicit_root(catalog):
    book, writer = catalog
    custom = models.Prefetch("writer", queryset=writer.objects.using("replica"))
    row = book.objects.prefetch_related(custom).auto().get()
    assert row.title == "default"
    assert row.writer.name == row.writer.agency.name == "replica"

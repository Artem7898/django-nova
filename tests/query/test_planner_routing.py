"""Explicit database selection must cover automatic prefetches at every level."""

from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django import VERSION as DJANGO_VERSION
from django.db import connection, connections, models
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext, isolate_apps, override_settings
from pydantic import BaseModel, create_model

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


@contextmanager
def replicated_tables(*model_classes):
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
                for model in model_classes:
                    editor.create_model(model)
        try:
            yield
        finally:
            with connection.schema_editor() as editor:
                for model in reversed(model_classes):
                    editor.delete_model(model)
    finally:
        del connections["replica"]
        replica.close()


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

        with replicated_tables(Agency, Writer, Book):
            for alias in ("default", "replica"):
                Agency.objects.using(alias).bulk_create([Agency(pk=1, name=alias, slug=alias)])
                Writer.objects.using(alias).bulk_create([Writer(pk=1, name=alias, agency_id=alias)])
                Book.objects.using(alias).bulk_create([Book(pk=1, title=alias, writer_id=1)])
            yield Book, Writer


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


@pytest.fixture
def nested_prefetch_routing(catalog, leaf_db):
    routers = ["nova.db.router.NovaDatabaseRouter"]
    if DJANGO_VERSION < (5, 2) and leaf_db == "default":
        # Before 5.2 Django assigns the reverse FK through its write descriptor.
        # Permit only this fixture's matching pair to exercise the chosen aliases.
        book, writer = catalog

        class AllowCatalogPair:
            def allow_relation(self, obj1, obj2, **hints):
                if (
                    type(obj1) is writer
                    and type(obj2) is book
                    and obj1._state.db == "replica"
                    and obj2._state.db == "default"
                    and obj2.writer_id == obj1.pk
                ):
                    return True
                return None

        routers.append(AllowCatalogPair())
    with override_settings(DATABASE_ROUTERS=routers):
        yield


@pytest.mark.parametrize("leaf_db", ["replica", "default"])
@pytest.mark.parametrize("with_string", [False, True])
@pytest.mark.usefixtures("nested_prefetch_routing")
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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("strategy", ["custom", "schema-limit", "filter-limit"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
@isolate_apps("tests")
def test_reverse_one_to_one_keeps_the_parent_key_when_a_join_moves_to_prefetch(strategy):
    # A filter adds a join that only becomes visible when compiling the actual query.
    count = {"custom": 0, "schema-limit": 63, "filter-limit": 62}[strategy]
    keys = [f"label_{i:02}" for i in range(count)]
    schema = create_model(
        "TeamSchema",
        name=(str, ...),
        bio=(AgencySchema | None, ...),
        **{key: (AgencySchema, ...) for key in keys},
    )

    class Label(NovaModel):
        name = models.CharField(max_length=32)

        class Meta:
            app_label = "tests"

    class Team(NovaModel):
        name = models.CharField(max_length=32)
        slug = models.CharField(max_length=32, unique=True)
        notes = models.TextField(default="")
        async_objects = AsyncNovaManager()
        _nova_config = NovaConfig(pydantic_schema=schema)

        class Meta:
            app_label = "tests"

    class Bio(NovaModel):
        team = models.OneToOneField(
            Team,
            to_field="slug",
            related_name="bio",
            related_query_name="profile",
            on_delete=models.CASCADE,
        )
        name = models.CharField(max_length=32)
        notes = models.TextField(default="")

        class Meta:
            app_label = "tests"

    for key in [*keys, "other"]:
        Team.add_to_class(key, models.ForeignKey(Label, related_name="+", on_delete=models.CASCADE))

    custom = models.Prefetch("bio", queryset=Bio.objects.using("replica").defer("notes"))

    def query(manager, projection):
        qs = manager.filter(pk=1)
        if strategy == "custom":
            qs = qs.prefetch_related(custom)
        elif strategy == "filter-limit":
            qs = qs.filter(other__name="label")
        if projection == "only":
            return qs.only("name", "bio__name")
        if projection == "defer":
            return qs.defer("slug", "bio__notes")
        return qs

    def check(row, projection):
        assert row.name == row.bio.name == row.to_pydantic().bio.name == "A"
        assert row._state.db == row.bio._state.db == "replica"
        assert row.slug == row.bio.team_id == "a"
        assert row.get_deferred_fields() == (
            {"other_id", "notes"} if projection == "only" else {"notes"}
        )
        if strategy == "custom" or projection != "automatic":
            assert row.bio.get_deferred_fields() == {"notes"}

    async def read(projection):
        qs = query(Team.async_objects.db_manager("replica"), projection)
        (row,) = await qs.aauto().alist()
        check(row, projection)

    with replicated_tables(Label, Team, Bio):
        for db in ("default", "replica"):
            # A's primary slug belongs to B on the replica.
            pairs = [("A", "b")] if db == "default" else [("A", "a"), ("B", "b")]
            (label,) = Label.objects.using(db).bulk_create([Label(name="label")])
            Team.objects.using(db).bulk_create(
                [
                    Team(
                        pk=i,
                        name=name,
                        slug=slug,
                        other_id=label.pk,
                        **{key + "_id": label.pk for key in keys},
                    )
                    for i, (name, slug) in enumerate(pairs, 1)
                ]
            )
            Bio.objects.using(db).bulk_create(
                [Bio(name=name, team_id=slug) for name, slug in pairs]
            )
        for projection in ("automatic", "only", "defer"):
            for asynchronous in (False, True):
                with (
                    CaptureQueriesContext(connection) as primary,
                    CaptureQueriesContext(connections["replica"]) as replica,
                ):
                    if asynchronous:
                        # Async planning compiles SQL in another context.
                        settings = connections["replica"].settings_dict
                        with patch.dict(connections.databases, {"replica": settings}):
                            async_to_sync(read)(projection)
                    else:
                        check(
                            query(Team.objects.using("replica"), projection).auto().get(),
                            projection,
                        )
                assert len(primary) == 0
                assert len(replica) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["guest", "guest-attr", "entries"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
@isolate_apps("tests")
def test_nested_prefetch_keeps_foreign_key_in_intermediate_projection(path):
    class EntrySchema(BaseModel):
        name: str
        guest: AgencySchema

    item_type = EntrySchema if path == "entries" else AgencySchema
    schema = create_model("GroupSchema", entries=(list[item_type], ...))

    class Group(NovaModel):
        name = models.CharField(max_length=32)
        async_objects = AsyncNovaManager()
        _nova_config = NovaConfig(pydantic_schema=schema)

        class Meta:
            app_label = "tests"

    class Guest(NovaModel):
        name = models.CharField(max_length=32)

        class Meta:
            app_label = "tests"

    class Entry(NovaModel):
        group = models.ForeignKey(Group, related_name="entries", on_delete=models.CASCADE)
        guest = models.ForeignKey(Guest, on_delete=models.CASCADE)
        name = models.CharField(max_length=32)
        notes = models.TextField(default="")

        class Meta:
            app_label = "tests"

    def projected(manager, method, prefix=""):
        if method == "only":
            return manager.only(prefix + "name")
        return manager.defer(prefix + "guest_id", prefix + "notes")

    def prepare(method, leaf_db):
        if path == "entries":
            entries = Entry.objects.using("replica").filter(pk=1).annotate(marker=models.Value(7))
            return models.Prefetch("entries", queryset=projected(entries, method))
        guests = Guest.objects.using(leaf_db).annotate(marker=models.Value(7))
        return models.Prefetch(
            "entries__guest", queryset=guests, to_attr="person" if path == "guest-attr" else None
        )

    def query(manager, method, custom):
        qs = manager.all().prefetch_related(custom)
        return qs if path == "entries" else projected(qs, method, "entries__")

    def check(row, leaf_db):
        (entry,) = row.entries.all()
        assert entry.name == entry._state.db == "replica"
        assert entry.guest_id == 1
        assert entry.get_deferred_fields() == {"notes"}
        guest = entry.person if path == "guest-attr" else entry.guest
        assert guest.name == "A-" + leaf_db
        assert guest._state.db == leaf_db
        assert (entry if path == "entries" else guest).marker == 7
        if path == "guest-attr":
            assert not Entry._meta.get_field("guest").is_cached(entry)

    async def read(method, custom, leaf_db):
        qs = query(Group.async_objects.db_manager("replica"), method, custom)
        (row,) = await qs.aauto().alist()
        check(row, leaf_db)

    with replicated_tables(Group, Guest, Entry):
        for db in ("default", "replica"):
            Group.objects.using(db).bulk_create([Group(pk=1, name=db)])
            Guest.objects.using(db).bulk_create(
                [Guest(pk=i, name=name + "-" + db) for i, name in enumerate("AB", 1)]
            )
            Entry.objects.using(db).bulk_create(
                [Entry(pk=1, group_id=1, guest_id=1 if db == "replica" else 2, name=db)]
            )

        for method in ("only", "defer"):
            for leaf_db in ("replica",) if path == "entries" else ("replica", "default"):
                custom = prepare(method, leaf_db)
                original = custom.queryset
                projection = original.query.deferred_loading
                for asynchronous in (False, True):
                    with (
                        CaptureQueriesContext(connection) as primary,
                        CaptureQueriesContext(connections["replica"]) as replica,
                    ):
                        if asynchronous:
                            async_to_sync(read)(method, custom, leaf_db)
                        else:
                            qs = query(Group.objects.using("replica"), method, custom)
                            check(qs.auto().get(), leaf_db)
                    assert len(primary) == int(leaf_db == "default")
                    assert len(primary) + len(replica) == 3
                    assert custom.queryset is original
                    assert original.query.deferred_loading == projection


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_automatic_prefetch_binds_a_longer_user_string_lookup(catalog):
    _, writer = catalog
    agency = writer._meta.get_field("agency").related_model
    original = agency.objects.using("replica").prefetch_related("writers__book_set")
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        row = original.auto().get()
        (author,) = row.writers.all()
        (book,) = author.book_set.all()
        assert row.name == author.name == book.title == "replica"
    assert len(primary) == 0
    assert len(replica) == 3


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_custom_leaf_binds_every_prefix_beyond_the_schema(catalog):
    book, writer = catalog
    custom = models.Prefetch(
        "writer__agency__writers",
        queryset=writer.objects.using("replica").annotate(marker=models.Value(42)),
        to_attr="authors",
    )
    original = book.objects.using("replica").prefetch_related(custom)
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        row = original.apply_plan(QueryPlan(prefetch_related=["writer"])).get()
        (author,) = row.writer.agency.authors
        assert row.title == row.writer.name == row.writer.agency.name == author.name == "replica"
        assert author.marker == 42
    assert len(primary) == 0
    assert len(replica) == 4


@override_settings(DATABASE_ROUTERS=[])
def test_projection_keeps_unprojected_children_and_siblings(catalog, django_assert_num_queries):
    _, writer = catalog
    plan = QueryPlan(prefetch_related=["agency__writers", "book_set"])
    with django_assert_num_queries(4):
        row = writer.objects.only("agency__name").apply_plan(plan).get()
    with django_assert_num_queries(0):
        (author,) = row.agency.writers.all()
        (book,) = row.book_set.all()
        assert row.agency.name == author.name == book.title == "default"
        assert row.agency.get_deferred_fields() == {"notes"}


@override_settings(DATABASE_ROUTERS=[])
def test_custom_only_retains_both_keys_without_a_router(catalog, django_assert_num_queries):
    book, writer = catalog
    only_title = book.objects.only("title")
    custom = models.Prefetch("book_set", queryset=only_title)
    plan = QueryPlan(prefetch_related=["book_set"])
    with django_assert_num_queries(2):
        row = writer.objects.prefetch_related(custom).apply_plan(plan).get()
        (child,) = row.book_set.all()
        assert child.writer_id == row.pk
        assert child.title == "default"
    assert custom.queryset is only_title


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_projected_grandparent_keeps_its_nested_matching_key(catalog):
    book, _ = catalog
    plan = QueryPlan(
        select_related=["writer__agency"], prefetch_related=["writer__agency__writers"]
    )
    original = book.objects.using("replica").only("writer__name", "writer__agency__name")
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        agency = original.apply_plan(plan).get().writer.agency
        (author,) = agency.writers.all()
        assert agency.name == agency.slug == author.name == "replica"
        assert agency.get_deferred_fields() == {"notes"}
    assert len(primary) == 0
    assert len(replica) == 2


@pytest.mark.parametrize("custom", [False, True])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_collection_does_not_hide_the_following_foreign_key(catalog, custom):
    book, writer = catalog
    original = writer.objects.using("replica").only("name")
    if custom:
        books = models.Prefetch("book_set", queryset=book.objects.using("replica"), to_attr="items")
        original = original.prefetch_related(books)
    first = "items__writer" if custom else "book_set"
    plan = QueryPlan(prefetch_related=[first, "agency"])
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        row = original.apply_plan(plan).get()
        (item,) = row.items if custom else row.book_set.all()
        assert item.writer is row
        assert item.title == row.name == row.agency_id == row.agency.name == "replica"
    assert len(primary) == 0
    assert len(replica) == 3


@pytest.mark.parametrize("automatic", [False, True], ids=["django", "nova"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_reverse_prefetch_respects_django_cross_database_assignment(catalog, automatic):
    book, writer = catalog
    writer._nova_config = NovaConfig(pydantic_schema=WriterBooks)
    custom = models.Prefetch("book_set", queryset=models.QuerySet(model=book, using="default"))
    if automatic:
        query = writer.objects.using("replica").prefetch_related(custom).auto()
    else:
        query = models.QuerySet(model=writer, using="replica").prefetch_related(custom)

    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        if DJANGO_VERSION < (5, 2):
            with pytest.raises(ValueError, match="current database router"):
                query.get()
        else:
            # From 5.2 Django fills the relation cache without performing an assignment.
            author = query.get()
            (child,) = author.book_set.all()
            assert child.writer is author
            assert child.writer_id == author.pk
            assert (author._state.db, child._state.db) == ("replica", "default")
    assert len(primary) == len(replica) == 1


@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_cross_database_foreign_key_assignment_remains_forbidden(catalog):
    book, writer = catalog
    child = book.objects.using("default").get()
    author = writer.objects.using("replica").get()
    with pytest.raises(ValueError, match="current database router"):
        child.writer = author
    assert not book._meta.get_field("writer").is_cached(child)


@pytest.mark.parametrize("kind", ["implicit", "filtered", "leaf", "to_attr"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_unbound_prefetch_inherits_parent_database(catalog, kind):
    book, writer = catalog
    agency = writer._meta.get_field("agency").related_model
    lookup = {
        "implicit": models.Prefetch("writer"),
        "filtered": models.Prefetch(
            "writer",
            queryset=writer.objects.filter(name="replica").annotate(marker=models.Value(7)),
        ),
        "leaf": models.Prefetch("writer__agency", queryset=agency.objects.only("name")),
        "to_attr": models.Prefetch("writer__agency", to_attr="employer"),
    }[kind]
    original = lookup.queryset
    qs = book.objects.using("replica").prefetch_related(lookup)
    with CaptureQueriesContext(connection) as primary:
        row = qs.apply_plan(QueryPlan(prefetch_related=["writer__agency"])).get()
        assert row.title == row.writer.name == row.writer.agency.name == "replica"
        if kind == "filtered":
            assert row.writer.marker == 7
        if kind == "to_attr":
            assert row.writer.employer.name == "replica"
    assert len(primary) == 0
    assert lookup.queryset is original
    assert original is None or original._db is None


@pytest.mark.parametrize("kind", ["string", "filtered", "to_attr", "pinned", "deeper"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_nested_queryset_prefetch_runs_once_on_its_own_alias(catalog, kind):
    book, writer = catalog
    agency = writer._meta.get_field("agency").related_model
    agencies = agency.objects.filter(name="replica").annotate(marker=models.Value(7))
    if kind == "pinned":
        # The same FK target also exists on the primary, with different data.
        agency.objects.using("default").bulk_create([agency(pk=2, slug="replica", name="other")])
    nested = {
        "string": "agency",
        "filtered": models.Prefetch("agency", queryset=agencies),
        "to_attr": models.Prefetch("agency", queryset=agencies, to_attr="employer"),
        "pinned": models.Prefetch("agency", queryset=agency.objects.using("default")),
        "deeper": "agency__writers",
    }[kind]
    authors = writer.objects.using("replica").prefetch_related(nested)
    custom = models.Prefetch("writer", queryset=authors)
    query = book.objects.using("replica").prefetch_related(custom)
    with (
        CaptureQueriesContext(connection) as primary,
        CaptureQueriesContext(connections["replica"]) as replica,
    ):
        row = query.auto().get()
        assert row.writer.name == "replica"
        assert row.writer.agency.name == ("other" if kind == "pinned" else "replica")
        if kind == "filtered":
            assert row.writer.agency.marker == 7
        if kind == "to_attr":
            assert row.writer.employer.marker == 7
            assert not hasattr(row.writer.agency, "marker")
        if kind == "deeper":
            assert [w.name for w in row.writer.agency.writers.all()] == ["replica"]
    assert len(primary) == int(kind == "pinned")
    assert len(primary) + len(replica) == 3 + int(kind in {"to_attr", "deeper"})
    assert custom.queryset is authors
    assert authors._prefetch_related_lookups[0] is nested


@pytest.mark.parametrize("mode", ["joined", "alias", "nested_alias"])
@override_settings(DATABASE_ROUTERS=["nova.db.router.NovaDatabaseRouter"])
def test_to_attr_paths_follow_the_parent_when_the_schema_uses_joins(catalog, mode):
    book, writer = catalog
    authors = writer.objects.all()
    if mode == "nested_alias":
        authors = authors.prefetch_related(models.Prefetch("agency", to_attr="employer"))
    custom = models.Prefetch("writer", queryset=authors, to_attr="author")
    query = book.objects.using("replica").prefetch_related(custom)
    if mode == "joined":
        plan = QueryPlan(select_related=["writer__agency"])
    else:
        child = "employer" if mode == "nested_alias" else "agency"
        plan = QueryPlan(prefetch_related=["author__" + child])

    with CaptureQueriesContext(connection) as primary:
        row = query.apply_plan(plan).get()
        assert row.author.name == "replica"
        if mode == "joined":
            assert row.writer.agency.name == "replica"
        else:
            assert getattr(row.author, child).name == "replica"
    assert len(primary) == 0
    assert custom.queryset is authors

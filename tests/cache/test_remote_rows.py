"""Remote cache defaults must never deserialize Python objects supplied by a writer."""

from unittest.mock import patch

import fakeredis
import pytest
from django.db import connection, models
from django.db.models import Model
from django.test.utils import CaptureQueriesContext, isolate_apps

from nova.cache.backends.memcached import MemcachedCacheBackend
from nova.cache.backends.memory import MemoryCacheBackend
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.backends.redis_backend import AsyncRedisCacheBackend
from nova.cache.backends.serializers import PickleSerializer
from nova.cache.generation_transport import MemcachedGenerationWriter, RedisGenerationWriter
from nova.cache.queryset_cache import QuerySetCache
from nova.typing.models import NovaModel
from tests.cache.test_generation_command_replay import StoreClient
from tests.cache.test_related_invalidation import relations as relations
from tests.models import Author, CachedItem


@pytest.fixture(params=["redis", "memcached"])
def remote_pair(request):
    if request.param == "redis":
        client = fakeredis.FakeRedis()
        writer = RedisGenerationWriter(client)
        backend = RedisCacheBackend
    else:
        client = StoreClient()
        writer = MemcachedGenerationWriter(client)
        backend = MemcachedCacheBackend

    def make(**kwargs):
        return backend(client=client, generation_writer=writer, **kwargs)

    return make(), make


def test_remote_defaults_never_unpickle_even_during_migration(remote_pair):
    backend, make = remote_pair
    legacy = make(serializer=PickleSerializer())
    legacy.set("old", {"a": 42})
    with patch("pickle.loads", side_effect=AssertionError("unsafe read")) as decoder:
        backend.set("new", {"a": (1, b"x")})
        backend.set("empty", None)
        assert backend.get("old", "miss") == "miss"
        assert backend.get("empty", "miss") is None
        assert backend.get_many(["old", "new"]) == {"old": None, "new": {"a": (1, b"x")}}
        decoder.assert_not_called()


async def test_async_default_never_unpickles():
    async with fakeredis.FakeAsyncRedis() as client:
        legacy = AsyncRedisCacheBackend(client=client, serializer=PickleSerializer())
        await legacy.set("old", {"a": 42})
        backend = AsyncRedisCacheBackend(client=client)
        with patch("pickle.loads", side_effect=AssertionError("unsafe read")) as decoder:
            await backend.set("new", (b"abc",))
            assert await backend.get("old", "miss") == "miss"
            assert await backend.get_many(["old", "new"]) == {"old": None, "new": (b"abc",)}
            decoder.assert_not_called()


@pytest.mark.parametrize("defer", [False, True])
def test_remote_queryset_rebuilds_rows_from_local_schema(transactional_db, remote_pair, defer):
    backend, make = remote_pair
    item = CachedItem.objects.create(name="original", value=7)
    query = CachedItem.objects.filter(pk=item.pk)
    if defer:
        query = query.defer("value")
    cache = QuerySetCache(backend=backend)
    peer = QuerySetCache(backend=make())
    key = cache._generate_key(query)[0]
    make(serializer=PickleSerializer()).set(key, ["legacy"])
    with patch("pickle.loads", side_effect=AssertionError("unsafe read")) as decoder:
        assert cache.get(query) is None
        rows = cache.get_or_set(query)
        rows[0].name = "unsaved"
        with CaptureQueriesContext(connection) as queries:
            hit = peer.get_or_set(query)[0]
            assert type(hit) is CachedItem
            assert hit.pk == item.pk
            assert hit.name == "original"
            assert hit._state.db == query.db
            assert not hit._state.adding
            assert hit.get_deferred_fields() == ({"value"} if defer else set())
        assert len(queries) == 0
        decoder.assert_not_called()
    peer.invalidate_model("cacheditem")
    assert cache.get(query) is None


@pytest.mark.parametrize(
    "fields",
    [(), ("value", "name"), ("value", "metadata", "name")],
    ids=["implicit", "reordered", "interleaved-annotation"],
)
def test_remote_named_rows_keep_django_column_order(
    transactional_db, remote_pair, fields, django_assert_num_queries
):
    backend, make = remote_pair
    CachedItem.objects.create(name="first", value=17)
    CachedItem.objects.create(name="second", value=21)
    query = (
        CachedItem.objects.order_by("pk")
        .annotate(metadata=models.Value({"n": 47}, output_field=models.JSONField()))
        .values_list(*fields, named=True)
    )
    expected = list(query)
    with django_assert_num_queries(1):
        cold = QuerySetCache(backend=backend).get_or_set(query.all())
    with django_assert_num_queries(0):
        hit = QuerySetCache(backend=make()).get(query.all())
        for rows in (cold, hit):
            assert rows == expected
            assert rows[0]._fields == expected[0]._fields
            assert [(row.name, row.value) for row in rows] == [("first", 17), ("second", 21)]


def test_remote_reader_rejects_incompatible_version_or_join_projection(remote_pair, relations):
    backend, make = remote_pair
    writer = QuerySetCache(backend=backend)
    reader = QuerySetCache(backend=make())
    articles = relations.Article.objects.select_related("author")
    names = articles.only("pk", "author__name")
    profiles = articles.only("pk", "author__profile")
    writer.get_or_set(names)
    assert reader.get(names)[0].author.name == relations.author.name
    key = writer._generate_key(names)[0]
    payload = backend.get(key)
    # Both projections have the same root columns and the same width in the join.
    backend.set(writer._generate_key(profiles)[0], payload)
    assert reader.get(profiles) is None
    backend.set(key, ("unknown-version", *payload[1:]))
    assert reader.get(names) is None


@pytest.mark.parametrize("version", ["nova:rows:v1", "nova:rows:v2"])
def test_remote_queryset_rejects_forged_schema_and_wrong_row_width(
    transactional_db, remote_pair, version
):
    backend, _ = remote_pair
    query = CachedItem.objects.all()
    cache = QuerySetCache(backend=backend)
    key = cache._generate_key(query)[0]
    for payload in (
        [{"__class__": "untrusted"}],
        (version, ("__class__",), [("untrusted",)]),
        (
            version,
            (CachedItem._meta.label_lower, ("id", "name", "value"), (), ()),
            [(1, "short")],
        ),
    ):
        backend.set(key, payload)
        with (
            patch.object(Model, "from_db", side_effect=AssertionError) as factory,
            patch.object(backend, "get", wraps=backend.get) as read,
        ):
            assert cache.get(query) is None
            read.assert_called_once_with(key)
            factory.assert_not_called()


def test_remote_prefetch_restores_complete_rows_without_sql(transactional_db, remote_pair):
    backend, _ = remote_pair
    author = Author.objects.create(name="Ada")
    query = Author.objects.filter(pk=author.pk).prefetch_related("articles")
    cache = QuerySetCache(backend=backend)
    cache.get_or_set(query)
    with CaptureQueriesContext(connection) as queries:
        result = cache.get(query)
        assert list(result[0].articles.all()) == []
    assert len(queries) == 0


def test_legacy_orm_key_is_never_reused_by_data_only_readers(transactional_db, remote_pair):
    backend, make = remote_pair
    legacy = QuerySetCache(backend=make(serializer=PickleSerializer()))
    query = CachedItem.objects.all()
    cache = QuerySetCache(backend=backend)
    assert legacy._generate_key(query)[0] != cache._generate_key(query)[0]
    item = CachedItem.objects.create(name="legacy", value=1)
    legacy.get_or_set(query)
    with CaptureQueriesContext(connection) as queries:
        assert legacy.get(query)[0].pk == item.pk
        assert cache.get(query) is None
    assert len(queries) == 0


def test_remote_graph_uses_local_relation_plan_without_pickle(remote_pair, relations):
    backend, make = remote_pair
    query = (
        relations.Article.objects.select_related("author__profile")
        .annotate(metadata=models.Value({"labels": ["news"]}, output_field=models.JSONField()))
        .prefetch_related("tags", "comments")
        .filter(pk=relations.article.pk)
    )
    with patch("pickle.loads", side_effect=AssertionError("unsafe read")) as decoder:
        original = QuerySetCache(backend=backend).get_or_set(query)[0]
        original.metadata["labels"].append("draft")
        with CaptureQueriesContext(connection) as queries:
            row = QuerySetCache(backend=make()).get(query)[0]
            assert row.metadata == {"labels": ["news"]}
            assert row.author.profile._state.db == query.db
            assert row.author.profile.label == "profile-old"
            assert row.author.profile.author is row.author
            assert row.comments.all()[0].article is row
            assert row.tags.all()[0].name == "tag-old"
        assert len(queries) == 0
        decoder.assert_not_called()


@pytest.mark.django_db(transaction=True)
@isolate_apps("tests")
def test_remote_reverse_join_and_prefetch_share_the_accessor(
    remote_pair, django_assert_num_queries
):
    class Revision(Model):
        previous = models.OneToOneField(
            "self",
            null=True,
            on_delete=models.CASCADE,
            related_name="successor",
            related_query_name="next_version",
        )
        template = models.ForeignKey(
            "self", null=True, on_delete=models.SET_NULL, related_name="copies"
        )

        class Meta:
            app_label = "tests"

    backend, make = remote_pair
    with connection.schema_editor() as editor:
        editor.create_model(Revision)
    try:
        first = Revision.objects.create()
        second = Revision.objects.create(previous=first, template=first)
        copy = Revision.objects.create(template=second)
        query = (
            Revision.objects.filter(pk__in=[first.pk, second.pk])
            .order_by("pk")
            .select_related("next_version__template")
            .prefetch_related("successor__copies")
        )
        with django_assert_num_queries(2):
            cold = QuerySetCache(backend=backend).get_or_set(query)
        with django_assert_num_queries(0):
            hit = QuerySetCache(backend=make()).get(query)
            assert hit is not None
            for start, end in (cold, hit):
                assert start.successor.pk == second.pk
                assert start.successor.previous is start
                assert start.successor.template.pk == first.pk
                assert list(start.successor.copies.all()) == [copy]
                with pytest.raises(Revision.DoesNotExist):
                    _ = end.successor
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Revision)


def test_remote_reverse_many_to_many_keeps_empty_and_populated_results(
    remote_pair, relations, django_assert_num_queries
):
    backend, make = remote_pair
    query = relations.Tag.objects.order_by("pk").prefetch_related("articles__comments__article")
    with django_assert_num_queries(3):
        QuerySetCache(backend=backend).get_or_set(query)
    with django_assert_num_queries(0):
        hit = QuerySetCache(backend=make()).get(query)
        assert hit is not None
        tagged, empty = hit
        [article] = tagged.articles.all()
        assert article == relations.article
        assert article.comments.all()[0].article is article
        assert list(empty.articles.all()) == []


@pytest.fixture
def custom_profile_loader(relations, monkeypatch):
    load = relations.Profile.from_db

    @classmethod
    def from_db(cls, db, field_names, values):
        profile = load(db, field_names, values)
        profile.label += "!"
        return profile

    monkeypatch.setattr(relations.Profile, "from_db", from_db)
    return relations


@pytest.mark.parametrize("plan", ["root", "select", "prefetch", "mixed"])
def test_remote_custom_from_db_bypasses_whole_query(remote_pair, custom_profile_loader, plan):
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    case = custom_profile_loader
    articles = case.Article.objects.prefetch_related("tags")
    query = {
        "root": case.Profile.objects.all(),
        "select": articles.select_related("author__profile"),
        "prefetch": articles.prefetch_related("author__profile"),
        "mixed": articles.select_related("author").prefetch_related("author__profile"),
    }[plan]

    with patch.object(backend, "get_generations", wraps=backend.get_generations) as generations:
        for _ in range(2):
            row = cache.get_or_set(query)[0]
            profile = row if plan == "root" else row.author.profile
            assert profile.label == "profile-old!"
        assert cache.get(query) is None
        generations.assert_not_called()


def test_custom_from_db_keeps_memory_and_remote_projections_cacheable(
    remote_pair, custom_profile_loader
):
    backend, _ = remote_pair
    memory = QuerySetCache(backend=MemoryCacheBackend())
    remote = QuerySetCache(backend=backend)
    query = custom_profile_loader.Profile.objects.all()
    labels = query.values_list("label", flat=True)
    memory.get_or_set(query)
    remote.get_or_set(labels)
    with CaptureQueriesContext(connection) as queries:
        assert memory.get(query)[0].label == "profile-old!"
        assert remote.get(labels) == ["profile-old"]
    assert len(queries) == 0


def test_inherited_custom_from_db_bypasses_existing_snapshot(
    transactional_db, remote_pair, monkeypatch
):
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    item = CachedItem.objects.create(name="original", value=7)
    query = CachedItem.objects.filter(pk=item.pk)
    cache.get_or_set(query)
    assert cache.get(query)[0].value == 7

    @classmethod
    def from_db(cls, db, field_names, values):
        row = super(NovaModel, cls).from_db(db, field_names, values)
        row.value *= 10
        return row

    monkeypatch.setattr(NovaModel, "from_db", from_db)
    assert cache.get(query) is None
    with CaptureQueriesContext(connection) as queries:
        assert cache.get_or_set(query)[0].value == 70
    assert len(queries) == 1


def test_remote_related_manager_preserves_parent_identity(remote_pair, relations):
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    query = relations.article.comments.all()
    for _ in range(2):
        row = cache.get_or_set(query)[0]
        with CaptureQueriesContext(connection) as queries:
            assert row.article is relations.article
        assert len(queries) == 0
    assert cache.get(query) is None


def test_remote_custom_iterable_keeps_attributes_added_after_loading(
    remote_pair, relations, django_assert_num_queries
):
    from django.db.models.query import ModelIterable

    class LabeledProfiles(ModelIterable):
        def __iter__(self):
            for profile in super().__iter__():
                profile.caption = profile.label.upper()
                yield profile

    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    query = relations.Profile.objects.all()
    query._iterable_class = LabeledProfiles
    for _ in range(2):
        with django_assert_num_queries(1):
            assert cache.get_or_set(query)[0].caption == "PROFILE-OLD"
    assert cache.get(query) is None


def test_remote_filtered_relation_uses_django_alias(remote_pair, relations):
    from django.db.models import FilteredRelation, Q

    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    query = relations.Article.objects.annotate(
        matching=FilteredRelation("comments", condition=Q(comments__text="comment-old"))
    ).select_related("matching")
    assert cache.get_or_set(query)[0].matching.pk == relations.comment.pk
    assert cache.get(query) is None


def test_remote_prefetch_retains_implicitly_loaded_foreign_key(remote_pair, relations):
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    query = relations.Article.objects.only("pk").prefetch_related("author")
    for _ in range(2):
        row = cache.get_or_set(query)[0]
        with CaptureQueriesContext(connection) as queries:
            assert row.author_id == relations.author.pk
            assert row.author.name == "author-old"
        assert len(queries) == 0


@pytest.mark.parametrize("plan", ["prefetch", "nested", "mixed", "joined"])
def test_remote_hit_preserves_shared_prefetch_objects_per_read(remote_pair, relations, plan):
    backend, make = remote_pair
    second = relations.Article.objects.create(title="second", author=relations.author)
    relations.Comment.objects.create(article=second, text="second-comment")
    articles = relations.Article.objects.order_by("pk")
    comments = relations.Comment.objects.order_by("pk")
    query = {
        "prefetch": articles.prefetch_related("author__profile"),
        "nested": comments.prefetch_related("article__author__profile"),
        "mixed": comments.select_related("article").prefetch_related("article__author__profile"),
        "joined": articles.select_related("author__profile"),
    }[plan]

    def authors(rows):
        return [row.article.author if plan in ("nested", "mixed") else row.author for row in rows]

    expected = authors(QuerySetCache(backend=backend).get_or_set(query))
    assert (expected[0] is expected[1]) is (plan != "joined")
    peer = QuerySetCache(backend=make())
    with CaptureQueriesContext(connection) as queries:
        left, right = authors(peer.get(query))
        assert (left is right) is (expected[0] is expected[1])
        assert (left.profile is right.profile) is (expected[0].profile is expected[1].profile)
        assert left.profile.author is left
        left.name = "changed"
        if plan != "joined":
            assert right.name == "changed"
        fresh = authors(peer.get(query))
        assert fresh[0] is not left
        assert fresh[0].name == "author-old"
    assert len(queries) == 0


@pytest.mark.parametrize("reference", [-1, 0, 1, True])
def test_remote_reference_requires_an_earlier_row_of_the_same_plan(
    remote_pair, relations, reference
):
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    query = relations.Article.objects.prefetch_related("author")
    cache.get_or_set(query)
    key = cache._generate_key(query)[0]
    version, schema, [article] = backend.get(key)
    backend.set(key, (version, schema, [(*article[:-1], reference)]))
    assert cache.get(query) is None


@pytest.mark.parametrize(
    ("plan", "sql_count"),
    [("root", 1), ("joined", 1), ("prefetch", 3), ("mixed", 2)],
)
@pytest.mark.parametrize("hook", ["post_init", "setattr", "descriptor"])
def test_remote_initialization_runs_once_per_loaded_instance(
    remote_pair, relations, plan, sql_count, hook, monkeypatch, django_assert_num_queries
):
    from django.db.models.query_utils import DeferredAttribute
    from django.db.models.signals import post_init

    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    articles = relations.Article.objects.all()
    query = {
        "root": relations.Profile.objects.all(),
        "joined": articles.select_related("author__profile"),
        "prefetch": articles.prefetch_related("author__profile"),
        "mixed": articles.select_related("author").prefetch_related("author__profile"),
    }[plan]

    def suffix(instance, **kwargs):
        instance.label += "!"

    def assign(self, name, value):
        object.__setattr__(self, name, value + "!" if name == "label" else value)

    class LabelDescriptor(DeferredAttribute):
        def __set__(self, instance, value):
            instance.__dict__[self.field.attname] = value + "!"

    if hook == "setattr":
        monkeypatch.setattr(relations.Profile, "__setattr__", assign)
    elif hook == "descriptor":
        field = relations.Profile._meta.get_field("label")
        monkeypatch.setattr(relations.Profile, "label", LabelDescriptor(field))
    else:
        post_init.connect(suffix, sender=relations.Profile)
    try:
        with patch.object(backend, "get_generations", wraps=backend.get_generations) as generations:
            for _ in range(2):
                with django_assert_num_queries(sql_count):
                    row = cache.get_or_set(query)[0]
                    profile = row if plan == "root" else row.author.profile
                    assert profile.label == "profile-old!"
            assert cache.get(query) is None
            generations.assert_not_called()

        labels = relations.Profile.objects.values_list("label", flat=True)
        memory = QuerySetCache(backend=MemoryCacheBackend())
        memory.get_or_set(relations.Profile.objects.all())
        cache.get_or_set(labels)
        cache.get_or_set(articles)
        with django_assert_num_queries(0):
            assert memory.get(relations.Profile.objects.all())[0].label == "profile-old!"
            assert cache.get(labels) == ["profile-old"]
            assert cache.get(articles)[0].pk == relations.article.pk
    finally:
        if hook == "post_init":
            post_init.disconnect(suffix, sender=relations.Profile)


@pytest.mark.parametrize("hook", ["pre_init", "post_init", "constructor"])
def test_remote_initialization_hook_bypasses_warm_rows(
    transactional_db, remote_pair, monkeypatch, hook, django_assert_num_queries
):
    from django.db.models.signals import post_init, pre_init

    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    item = CachedItem.objects.create(name="original", value=7)
    query = CachedItem.objects.filter(pk=item.pk)
    cache.get_or_set(query)
    assert cache.get(query)[0].value == 7
    calls = []

    def record(sender, **kwargs):
        if sender is CachedItem:
            calls.append(sender)

    signal = {"pre_init": pre_init, "post_init": post_init}.get(hook)
    if signal is not None:
        signal.connect(record)
    else:
        init = CachedItem.__init__

        def custom_init(self, *args, **kwargs):
            init(self, *args, **kwargs)
            self.value *= 10
            calls.append(type(self))

        monkeypatch.setattr(CachedItem, "__init__", custom_init)
    try:
        assert cache.get(query) is None
        assert calls == []
        with django_assert_num_queries(1):
            assert cache.get_or_set(query)[0].value == (70 if hook == "constructor" else 7)
        assert calls == [CachedItem]
    finally:
        if signal is not None:
            signal.disconnect(record)


def test_remote_annotation_with_write_descriptor_bypasses_snapshot(
    remote_pair, relations, monkeypatch, django_assert_num_queries
):
    from django.db.models import JSONField, Value

    class Marker:
        def __set__(self, instance, value):
            instance.__dict__["metadata"] = [*value, "loaded"]

    monkeypatch.setattr(relations.Profile, "metadata", Marker(), raising=False)
    query = relations.Profile.objects.annotate(metadata=Value([1], output_field=JSONField()))
    backend, _ = remote_pair
    cache = QuerySetCache(backend=backend)
    for _ in range(2):
        with django_assert_num_queries(1):
            assert cache.get_or_set(query)[0].metadata == [1, "loaded"]
    assert cache.get(query) is None

"""Remote cache defaults must never deserialize Python objects supplied by a writer."""

from unittest.mock import patch

import fakeredis
import pytest
from django.db import connection
from django.db.models import Model
from django.test.utils import CaptureQueriesContext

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


def test_remote_queryset_rejects_forged_schema_and_wrong_row_width(transactional_db, remote_pair):
    backend, _ = remote_pair
    query = CachedItem.objects.all()
    cache = QuerySetCache(backend=backend)
    key = cache._generate_key(query)[0]
    for payload in (
        [{"__class__": "untrusted"}],
        ("nova:rows:v1", ("__class__",), [("untrusted",)]),
        (
            "nova:rows:v1",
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
        .prefetch_related("tags", "comments")
        .filter(pk=relations.article.pk)
    )
    with patch("pickle.loads", side_effect=AssertionError("unsafe read")) as decoder:
        QuerySetCache(backend=backend).get_or_set(query)
        with CaptureQueriesContext(connection) as queries:
            row = QuerySetCache(backend=make()).get(query)[0]
            assert row.author.profile.label == "profile-old"
            assert row.author.profile.author is row.author
            assert row.comments.all()[0].article is row
            assert row.tags.all()[0].name == "tag-old"
        assert len(queries) == 0
        decoder.assert_not_called()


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

"""Default cache settings must control the active backend and actual fills."""

import time
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from nova.cache import queryset_cache
from nova.cache.backends.django_cache import DjangoCacheBackend
from nova.cache.backends.memcached import MemcachedCacheBackend
from nova.cache.backends.memory import MemoryCacheBackend
from nova.cache.backends.null import NullCacheBackend
from nova.cache.backends.redis import RedisCacheBackend
from nova.cache.queryset_cache import QuerySetCache, get_default_cache
from tests.cache.test_queryset_cache_failure_recovery import QueryStub


@pytest.fixture(autouse=True)
def isolated_default(monkeypatch):
    monkeypatch.setattr(queryset_cache, "_default_state", None)
    monkeypatch.setattr(queryset_cache, "_default_cache", None)


@pytest.mark.parametrize("backend", ["memory", "null"])
def test_configured_backend_ttl_and_limit_apply_to_actual_entries(backend, monkeypatch):
    with override_settings(NOVA_CACHE_BACKEND=backend, NOVA_CACHE_TTL=7, NOVA_CACHE_MAXSIZE=9):
        cache = get_default_cache()
        peer = QuerySetCache()
        assert peer._state is cache._state
        assert cache._state.backend.backend_name == backend
        now = [100.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])
        for i in range(10):
            cache.get_or_set(QueryStub(parameter=i))
        assert peer.get(QueryStub(parameter=0)) is None
        assert cache._state.backend.size() == 9
        now[0] += 6
        assert peer.get(QueryStub(parameter=9)) == [1]
        now[0] += 1
        assert peer.get(QueryStub(parameter=9)) is None
        assert cache.get(QueryStub(parameter=9)) is None


@override_settings(NOVA={"CACHE_TTL": 7, "CACHE_BACKEND": "null"}, NOVA_CACHE_BACKEND="memory")
def test_legacy_setting_and_per_instance_override(monkeypatch):
    cache = QuerySetCache()
    assert isinstance(cache._state.backend, MemoryCacheBackend)
    now = [100.0]
    monkeypatch.setattr(cache._state.backend, "_now", lambda: now[0])
    cache.get_or_set(QueryStub())
    QuerySetCache(ttl=13).get_or_set(QueryStub(parameter=2))
    now[0] += 7
    assert get_default_cache().get(QueryStub()) is None
    assert get_default_cache().get(QueryStub(parameter=2)) == [1]
    now[0] += 6
    assert get_default_cache().get(QueryStub(parameter=2)) is None


@override_settings(NOVA={"CACHE_TTL": 7, "CACHE_BACKEND": "null"}, NOVA_CACHE_TTL=0)
def test_zero_ttl_wins_over_legacy_mapping():
    cache = get_default_cache()
    assert isinstance(cache._state.backend, NullCacheBackend)
    cache.get_or_set(QueryStub())
    assert cache.get(QueryStub()) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("redis", RedisCacheBackend),
        ("memcached", MemcachedCacheBackend),
        ("django", DjangoCacheBackend),
    ],
)
def test_configured_backend_is_selected_without_io(name, expected):
    with (
        override_settings(NOVA_CACHE_BACKEND=name, NOVA_CACHE_MAXSIZE=9),
        patch("nova.redis.client.get_redis_client"),
    ):
        cache = get_default_cache()
        assert isinstance(cache._state.backend, expected)
        assert cache._state.index_limit == 9


@pytest.mark.parametrize(
    "bad", [{"NOVA_CACHE_BACKEND": "typo"}, {"NOVA_CACHE_MAXSIZE": -1}, {"NOVA_CACHE_TTL": "bad"}]
)
def test_invalid_default_settings_do_not_silently_change_backends(bad):
    with override_settings(**bad):
        with pytest.raises(ImproperlyConfigured, match="NOVA_CACHE"):
            get_default_cache()
        explicit = QuerySetCache(backend=MemoryCacheBackend(), ttl=5)
        assert explicit.get_or_set(QueryStub()) == [1]


def test_null_deadline_follows_the_value_across_explicit_wrappers(monkeypatch):
    backend = NullCacheBackend()
    short = QuerySetCache(backend=backend, ttl=5)
    long = QuerySetCache(backend=backend, ttl=20)
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    assert short.get_or_set(QueryStub(1)) == [1]
    now[0] = 104.0
    assert long.get(QueryStub()) == [1]
    now[0] = 105.0
    assert long.get_or_set(QueryStub(2)) == [2]
    now[0] = 106.0
    assert short.get(QueryStub()) == [2]
    now[0] = 125.0
    assert short.get(QueryStub()) is None


@override_settings(
    NOVA_CACHE_BACKEND="django",
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "nova-reset-test",
        }
    },
)
def test_django_default_reset_starts_fresh_without_clearing_alias(transactional_db):
    from django.core.cache import cache as django_cache

    from tests.models import CachedItem

    django_cache.set("neighbor", "untouched")
    first = get_default_cache()
    assert first.get_or_set(QueryStub(1)) == [1]
    assert QuerySetCache().get(QueryStub()) == [1]
    queryset_cache.reset_default_cache()
    fresh = get_default_cache()
    fresh.invalidate_model("tests.record")
    assert fresh.get_or_set(QueryStub(2)) == [2]
    assert django_cache.get("neighbor") == "untouched"

    # Signal handlers were connected before reset. They must target the fresh cache.
    item = CachedItem.objects.create(name="before", value=1)
    query = CachedItem.objects.filter(pk=item.pk)
    assert fresh.get_or_set(query)[0].name == "before"
    assert fresh.get(query)[0].name == "before"
    item.name = "after"
    item.save()
    assert fresh.get(query) is None

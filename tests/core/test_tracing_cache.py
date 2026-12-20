"""Tests for Cache layer instrumentation."""

from __future__ import annotations

from asyncio import CancelledError
from unittest.mock import MagicMock, call, patch

import pytest

from nova.cache.backends.memory import MemoryCacheBackend
from nova.cache.queryset_cache import QuerySetCache


@pytest.fixture
def mock_span():
    span = MagicMock()

    span.__enter__ = MagicMock(return_value=span)
    span.__exit__ = MagicMock(return_value=False)
    return span


@patch("nova.cache.queryset_cache.nova_span")
def test_get_or_set_miss_lifecycle(mock_nova_span, mock_span, transactional_db):
    mock_nova_span.return_value = mock_span

    from tests.models import CachedItem

    CachedItem.objects.create(name="test", value=1)

    cache = QuerySetCache(backend=MemoryCacheBackend())
    qs = CachedItem.objects.all()

    cache.get_or_set(qs)

    mock_nova_span.assert_any_call("nova.cache.lookup", model="cacheditem")
    mock_nova_span.assert_any_call("nova.cache.store", model="cacheditem")

    mock_span.set_attribute.assert_any_call("cache.outcome", "miss")


@patch("nova.cache.queryset_cache.nova_span")
def test_invalidate_lifecycle(mock_nova_span, mock_span, transactional_db):
    mock_nova_span.return_value = mock_span

    cache = QuerySetCache(backend=MemoryCacheBackend())
    cache.invalidate_model("cacheditem")

    mock_nova_span.assert_called_once_with("nova.cache.invalidate", model="cacheditem")


@pytest.mark.parametrize("failure", ["cache.outcome", "cache.rows", "cache.invalidated"])
def test_attribute_failure_preserves_cache_results_and_query_count(
    failure, mock_span, transactional_db, django_assert_num_queries
):
    from tests.models import CachedItem

    def record(name, value):
        if name == failure:
            raise RuntimeError("telemetry failure")

    item = CachedItem.objects.create(name="test", value=7)
    qs = CachedItem.objects.filter(pk=item.pk).values_list("value", flat=True)
    cache = QuerySetCache(backend=MemoryCacheBackend())
    mock_span.set_attribute.side_effect = record
    with patch("nova.core.tracing.get_tracer") as tracer:
        tracer.return_value.start_as_current_span.return_value = mock_span
        with django_assert_num_queries(0):
            assert cache.get(qs) is None
        with django_assert_num_queries(1):
            assert cache.get_or_set(qs) == [7]
        with django_assert_num_queries(0):
            assert cache.get(qs) == [7]
            assert cache.get_or_set(qs) == [7]
            assert cache.invalidate_model("") == 0
            assert cache.invalidate_model("cacheditem") == 1
            assert cache.invalidate_model("cacheditem") == 0
            assert cache.get(qs) is None

    assert mock_span.set_attribute.call_args_list == [
        call("cache.outcome", "miss"),
        call("cache.outcome", "miss"),
        call("cache.rows", 1),
        call("cache.outcome", "hit"),
        call("cache.outcome", "hit"),
        call("cache.invalidated", 0),
        call("cache.invalidated", 1),
        call("cache.invalidated", 0),
        call("cache.outcome", "miss"),
    ]


def test_attribute_failure_does_not_hide_backend_errors_or_cancellation(
    mock_span, transactional_db
):
    from tests.models import CachedItem

    backend = MemoryCacheBackend()
    cache = QuerySetCache(backend=backend)
    qs = CachedItem.objects.all()
    error = OSError("backend failure")
    with patch("nova.core.tracing.get_tracer") as tracer:
        tracer.return_value.start_as_current_span.return_value = mock_span
        mock_span.set_attribute.side_effect = RuntimeError("telemetry failure")
        with patch.object(backend, "set", side_effect=error), pytest.raises(OSError) as exc:
            cache.get_or_set(qs)
        assert exc.value is error
        mock_span.set_attribute.side_effect = CancelledError
        with pytest.raises(CancelledError):
            cache.get(qs)

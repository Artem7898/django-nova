"""Tests for Model save instrumentation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.django_db
@patch("nova.typing.models.nova_span")
def test_model_save_tracing_lifecycle(mock_nova_span):
    mock_span = MagicMock()
    mock_span.__enter__ = MagicMock(return_value=mock_span)
    mock_span.__exit__ = MagicMock(return_value=False)

    def span_side_effect(name, **kwargs):
        mock_span.reset_mock()
        mock_span.__enter__ = MagicMock(return_value=mock_span)
        mock_span.__exit__ = MagicMock(return_value=False)
        return mock_span

    mock_nova_span.side_effect = span_side_effect

    from tests.models import Article

    article = Article(title="Traced", body="Content")
    article.save()

    calls = mock_nova_span.call_args_list

    assert calls[0][0][0] == "nova.model.save"
    assert calls[0][1]["model"] == "tests.Article"
    assert "database" in calls[0][1]
    assert "table" in calls[0][1]

    assert calls[1][0][0] == "nova.validation.run"

    mock_span.set_attribute.assert_any_call("validation.time_ms", pytest.approx(0, abs=100))
    mock_span.set_attribute.assert_any_call("validation.passed", True)


@pytest.fixture
def broken_save_span(monkeypatch):
    from nova.core import tracing

    tracer = MagicMock()
    span = tracer.start_as_current_span.return_value.__enter__.return_value
    monkeypatch.setattr(tracing, "get_tracer", lambda name: tracer)
    return span


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "attribute", ["validation.time_ms", "validation.passed", "nova.validation.time_ms"]
)
@pytest.mark.parametrize("partial", [False, True], ids=["insert", "partial-update"])
def test_attribute_failure_preserves_one_model_write(broken_save_span, attribute, partial):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from tests.models import Article

    assert connection.get_autocommit()
    if partial:
        item = Article.objects.create(title="initial", body="example")
        item.title = "saved"
    recorded = []

    def write(name, value):
        recorded.append(name)
        if name == attribute:
            raise RuntimeError("failed span write")

    broken_save_span.set_attribute.side_effect = write
    with CaptureQueriesContext(connection) as queries:
        if partial:
            item.save(update_fields=["title"])
        else:
            item = Article.objects.create(title="saved", body="example")
    writes = [query["sql"] for query in queries if query["sql"].startswith(("INSERT", "UPDATE"))]
    assert len(writes) == 1
    assert recorded == ["validation.time_ms", "validation.passed", "nova.validation.time_ms"]
    assert list(Article.objects.values_list("pk", "title")) == [(item.pk, "saved")]


@pytest.mark.django_db
def test_attribute_failures_do_not_mask_database_errors(broken_save_span):
    from django.db import OperationalError, models

    from tests.models import Article

    error = OperationalError("write unavailable")
    broken_save_span.set_attribute.side_effect = RuntimeError("failed span write")
    with (
        patch.object(models.Model, "save", side_effect=error) as save,
        pytest.raises(OperationalError) as caught,
    ):
        Article.objects.create(title="test", body="example")
    assert caught.value is error
    save.assert_called_once()
    assert not Article.objects.exists()

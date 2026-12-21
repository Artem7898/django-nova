"""Tests for NovaModel typed mixins."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.db import DatabaseError, IntegrityError, models, transaction
from pydantic import ValidationError as PydanticValidationError

from nova.core.exceptions import NovaValidationError
from nova.typing.models import NovaConfig, NovaModel
from nova.validation.pydantic_bridge import (
    generate_pydantic_schema,
    model_to_pydantic,
    pydantic_to_model,
)
from tests.models import Article, StrictArticle


class TestTypedModel:
    def test_to_dict_returns_all_fields(self, db: None) -> None:
        article = Article(title="Test Article", body="Test body content", views=42, published=True)
        data = article.to_dict()
        assert data["title"] == "Test Article"
        assert data["views"] == 42

    def test_repr_shows_model_and_pk(self, db: None) -> None:
        article = Article(pk=713, title="Test")
        assert "tests.Article" in repr(article)
        assert "713" in repr(article)

    def test_exclude_from_pydantic(self, db: None) -> None:
        class SecretArticle(NovaModel):
            title = models.CharField(max_length=200)
            secret = models.TextField()

            class Meta:
                app_label = "tests"

            _nova_config = NovaConfig(exclude_from_pydantic=("secret",))

        article = SecretArticle(title="Public", secret="Hidden")
        data = article.to_dict()
        assert "title" in data
        assert "secret" not in data


class TestPydanticBridge:
    def test_generate_schema_has_correct_fields(self) -> None:
        schema = generate_pydantic_schema(Article)
        assert "title" in schema.model_fields
        assert schema.model_fields["title"].is_required()

    def test_generate_schema_charfield_max_length(self) -> None:
        schema = generate_pydantic_schema(Article)
        title_field = schema.model_fields["title"]
        assert title_field.metadata[0].max_length == 200

    def test_model_to_pydantic_valid(self, db: None) -> None:
        article = Article(title="Test", body="Body", views=10)
        schema = model_to_pydantic(article)
        assert schema.title == "Test"
        assert schema.views == 10

    def test_pydantic_to_model_creates_instance(self, db: None) -> None:
        schema = generate_pydantic_schema(Article)
        validated = schema(title="Test", body="Body", views=10)
        article = pydantic_to_model(Article, validated)
        assert article.title == "Test"
        assert article.pk is None

    def test_pydantic_rejects_invalid_type(self) -> None:
        schema = generate_pydantic_schema(Article)
        with pytest.raises(PydanticValidationError):
            schema(title="Test", body="Body", views="not_an_int")

    def test_pydantic_rejects_missing_required(self) -> None:
        schema = generate_pydantic_schema(Article)
        with pytest.raises(PydanticValidationError):
            schema(title="Test")


class TestUnifiedValidation:
    def test_save_with_invalid_data_raises(self, db: None) -> None:
        article = StrictArticle(title="", body="Body")
        with pytest.raises(NovaValidationError):
            article.save()

    def test_save_with_valid_data_passes(self, db: None) -> None:
        article = Article(title="Valid", body="Content")
        article.save()
        assert article.pk is not None


def test_nova_config_retains_explicit_options_and_copies_exclusions():
    excluded = ["title"]
    schema = generate_pydantic_schema(Article)
    config = NovaConfig(
        pydantic_schema=schema,
        cache_enabled=True,
        cache_ttl_seconds=73,
        strict_validation=False,
        exclude_from_pydantic=excluded,
    )
    excluded.append("views")
    assert config.pydantic_schema is schema
    assert config.cache_enabled is True
    assert config.cache_ttl_seconds == 73
    assert config.strict_validation is False
    assert config.exclude_from_pydantic == ("title",)


def test_model_defaults_enable_validation_and_leave_caching_opt_in():
    config = NovaConfig()
    assert config.strict_validation is True
    assert config.cache_enabled is False
    assert config.cache_ttl_seconds == 60


@pytest.mark.django_db
def test_forced_writes_never_fall_back_to_another_operation():
    item = Article.objects.create(title="saved", body="preserve")
    item.title = "edited"
    with pytest.raises(IntegrityError), transaction.atomic():
        item.save(force_insert=True)
    assert Article.objects.get(pk=item.pk).title == "saved"

    Article.objects.filter(pk=item.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        item.save(force_update=True)
    with pytest.raises(DatabaseError, match="update_fields") as caught:
        item.save(update_fields=["title"])
    assert isinstance(caught.value.__cause__, Article.DoesNotExist)
    assert not Article.objects.exists()


@pytest.mark.django_db
def test_partial_write_rolls_back_if_post_save_fails():
    item = Article.objects.create(title="before", body="content")

    def reject(sender, **kwargs):
        raise RuntimeError("rejected after update")

    models.signals.post_save.connect(reject, sender=Article)
    try:
        item.title = "after"
        with pytest.raises(RuntimeError, match="rejected after update"):
            item.save(update_fields=["title"])
    finally:
        models.signals.post_save.disconnect(reject, sender=Article)
    assert Article.objects.get(pk=item.pk).title == "before"


@pytest.mark.django_db
def test_save_attributes_record_database_and_validation_milliseconds():
    save, validation = MagicMock(), MagicMock()
    with (
        patch("nova.typing.models.time") as clock,
        patch("nova.typing.models.nova_span", side_effect=[save, validation]) as spans,
    ):
        clock.perf_counter.side_effect = [1.0, 1.125]
        Article(title="traced", body="example").save()
    write, check = spans.call_args_list
    assert write.kwargs["database"] == "default"
    assert write.kwargs["table"] == Article._meta.db_table
    assert check.kwargs["model"] == Article._meta.label
    validation.__enter__.return_value.set_attribute.assert_any_call("validation.time_ms", 125)
    save.__enter__.return_value.set_attribute.assert_any_call("nova.validation.time_ms", 125)

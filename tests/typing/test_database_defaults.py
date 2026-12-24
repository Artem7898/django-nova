"""Database defaults must be resolved by the write database, not by the DTO."""

import pytest
from asgiref.sync import async_to_sync
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models.expressions import DatabaseDefault
from django.db.models.functions import Now
from pydantic import BaseModel, Field, model_validator

from nova import NovaConfig, NovaModel, TypedField
from nova.core.exceptions import NovaValidationError
from nova.validation.field_compiler import compile_field


class DefaultCounter(NovaModel):
    count = models.IntegerField(db_default=7, validators=[MinValueValidator(1)])
    level = TypedField(models.IntegerField(db_default=4))
    preferred = models.IntegerField(default=2, db_default=3)
    stamp = models.DateTimeField(db_default=Now())

    class Meta:
        app_label = "tests"


class DefaultChild(NovaModel):
    parent = models.ForeignKey(DefaultCounter, db_default=42, on_delete=models.CASCADE)

    class Meta:
        app_label = "tests"


def test_generated_schema_preserves_pending_database_defaults():
    item = DefaultCounter()
    dto = item.to_pydantic()
    assert dto.model_dump(exclude_unset=True) == {"id": None, "preferred": 2}
    assert "count" not in item.to_dict()
    assert isinstance(item.count, DatabaseDefault)
    assert isinstance(DefaultCounter.from_pydantic(dto).count, DatabaseDefault)
    field = compile_field(DefaultCounter._meta.get_field("count"))
    assert field.has_default and not field.required and not field.nullable


@pytest.mark.django_db
@pytest.mark.parametrize("asynchronous", [False, True])
def test_database_assigns_defaults_without_overriding_explicit_values(asynchronous):
    item = DefaultCounter()
    if asynchronous:
        async_to_sync(item.asave)()
    else:
        item.save()
    stored = DefaultCounter.objects.get()
    assert (item.count, item.level, item.preferred) == (7, 4, 2)
    assert item.stamp is not None and item.stamp == stored.stamp
    assert stored.to_pydantic() == item.to_pydantic()
    item.count = 11
    item.save(update_fields=["count"])
    assert DefaultCounter.objects.get().count == 11
    assert DefaultCounter.objects.create(count=13, level=8).level == 8


@pytest.mark.django_db
@pytest.mark.parametrize("value", [None, "invalid", 0])
def test_explicit_values_are_still_validated_before_insert(value, django_assert_num_queries):
    item = DefaultCounter(count=value, level=2, stamp="2026-04-01T12:30:00Z")
    with django_assert_num_queries(0), pytest.raises(NovaValidationError) as exc:
        item.save()
    assert set(exc.value.details) == {"count"}
    assert not DefaultCounter.objects.exists()


@pytest.mark.django_db
def test_resolved_default_must_pass_field_validators(monkeypatch):
    field = DefaultCounter._meta.get_field("count")
    monkeypatch.setattr(field, "validators", [MinValueValidator(8)])
    with pytest.raises(NovaValidationError, match="count=min_value"):
        DefaultCounter.objects.create()
    assert not DefaultCounter.objects.exists()


@pytest.mark.django_db
def test_resolved_default_must_pass_the_explicit_schema(monkeypatch):
    class Positive(BaseModel):
        count: int = Field(default=8, ge=8)

    monkeypatch.setattr(DefaultCounter, "_nova_config", NovaConfig(pydantic_schema=Positive))
    with pytest.raises(NovaValidationError, match="count=greater_than_equal"):
        DefaultCounter.objects.create()
    assert not DefaultCounter.objects.exists()


@pytest.mark.django_db
def test_pending_reference_is_resolved_before_projecting_a_nested_schema(monkeypatch):
    class Parent(BaseModel):
        count: int

    class Child(BaseModel):
        parent: Parent | None = None

    monkeypatch.setattr(DefaultChild, "_nova_config", NovaConfig(pydantic_schema=Child))
    DefaultCounter.objects.create(pk=42)
    item = DefaultChild.objects.create()
    assert item.parent_id == 42
    assert item.to_pydantic().parent.count == 7


@pytest.mark.django_db
def test_save_reloads_defaults_when_only_the_primary_key_is_returned(monkeypatch):
    meta = DefaultCounter._meta
    monkeypatch.setattr(meta, "db_returning_fields", [meta.pk])
    item = DefaultCounter.objects.create()
    assert (item.count, item.level, item.preferred) == (7, 4, 2)
    assert item.stamp == DefaultCounter.objects.get().stamp


@pytest.mark.django_db
@pytest.mark.parametrize("explicit", [False, True])
def test_rechecking_a_database_default_preserves_deferred_fields(explicit):
    row = DefaultCounter.objects.create(count=2, preferred=5)
    rows = DefaultCounter.objects.filter(pk=row.pk)
    item = rows.only("count").get()
    deferred = item.get_deferred_fields()
    item.count = DefaultCounter().count

    item.save(update_fields=["count"] if explicit else None)

    assert item.count == 7
    assert item.get_deferred_fields() == deferred
    rows.update(preferred=9)
    item.count = 3
    item.save()
    assert rows.values_list("count", "preferred").get() == (3, 9)


@pytest.mark.django_db
def test_partial_default_uses_persisted_limit_without_discarding_draft(monkeypatch):
    class Bounded(BaseModel):
        count: int | None = None
        preferred: int

        @model_validator(mode="after")
        def check_limit(self):
            if self.count is not None and self.count > self.preferred:
                raise ValueError("Over limit")
            return self

    monkeypatch.setattr(DefaultCounter, "_nova_config", NovaConfig(pydantic_schema=Bounded))
    item = DefaultCounter.objects.create(count=1, preferred=3)
    item.preferred = 10
    item.count = DefaultCounter().count

    with pytest.raises(NovaValidationError):
        item.save(update_fields=["count"])
    assert DefaultCounter.objects.values_list("count", "preferred").get() == (1, 3)
    assert item.preferred == 10

    DefaultCounter.objects.update(preferred=8)
    item.count = DefaultCounter().count
    item.save(update_fields=["count"])
    assert (item.count, item.preferred) == (7, 10)
    assert DefaultCounter.objects.values_list("count", "preferred").get() == (7, 8)


@pytest.mark.django_db
@pytest.mark.parametrize("key", [None, 42])
def test_retry_after_rejected_default_restores_insert_state(monkeypatch, key):
    field = DefaultCounter._meta.get_field("count")
    monkeypatch.setattr(field, "validators", [MinValueValidator(8)])
    item = DefaultCounter(pk=key, preferred=11)
    pending = item.count, item.level, item.stamp
    with pytest.raises(NovaValidationError, match="count=min_value"):
        item.save()
    assert not DefaultCounter.objects.exists()
    assert item.pk == key
    assert item._state.adding and item._state.db is None
    assert (item.count, item.level, item.stamp) == pending

    # SQLite can reuse the key returned by the rolled back INSERT.
    other = DefaultCounter.objects.create(count=8, preferred=12)
    item.count = 9
    item.save()
    other.refresh_from_db()
    assert (other.count, other.preferred) == (8, 12)
    assert item.pk != other.pk
    assert DefaultCounter.objects.get(pk=item.pk).preferred == 11


@pytest.mark.django_db(transaction=True)
def test_commit_callback_error_does_not_forget_a_successful_insert():
    def failed_notification():
        raise RuntimeError("notification failed")

    def notify_after_commit(sender, using, **kwargs):
        transaction.on_commit(failed_notification, using=using)

    item = DefaultCounter(preferred=11)
    models.signals.post_save.connect(notify_after_commit, sender=DefaultCounter)
    try:
        with pytest.raises(RuntimeError, match="notification failed"):
            item.save()
    finally:
        models.signals.post_save.disconnect(notify_after_commit, sender=DefaultCounter)

    assert item.pk == DefaultCounter.objects.get().pk
    assert not item._state.adding and item._state.db == "default"
    assert (item.count, item.level) == (7, 4)

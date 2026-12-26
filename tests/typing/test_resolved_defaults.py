"""Model rules apply to the actual database default, including late defaults."""

import pytest
from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models.expressions import DatabaseDefault

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class PricedItem(NovaModel):
    amount = models.IntegerField(db_default=100)
    ceiling = models.IntegerField(default=10)
    count = models.IntegerField(db_default=0, validators=[MinValueValidator(1)])

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.count == 999:
            self.count = type(self)().count
        if self.amount == 888:
            self.amount = type(self)().amount
        if not isinstance(self.amount, DatabaseDefault) and self.amount > self.ceiling:
            raise ValidationError({"amount": "private price rule"})


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("asynchronous", [True, False])
def test_late_default_is_checked_and_failed_insert_can_be_retried(
    monkeypatch, strict, asynchronous
):
    monkeypatch.setattr(PricedItem, "_nova_config", NovaConfig(strict_validation=strict))
    item = PricedItem(amount=1, count=999)
    save = async_to_sync(item.asave) if asynchronous else item.save
    with pytest.raises(NovaValidationError) as error:
        save()
    assert error.value.details == {"count": "min_value"}
    assert not PricedItem.objects.exists()
    assert item.pk is None and item._state.adding and item.count == 999

    item.count = 3
    save()
    assert PricedItem.objects.values_list("count", flat=True).get() == 3


@pytest.mark.parametrize("partial", [False, True])
def test_late_default_update_rolls_back_inside_outer_transaction(partial):
    item = PricedItem.objects.create(amount=2, count=3)
    item.count = 999
    with transaction.atomic():
        with pytest.raises(NovaValidationError, match="count=min_value"):
            item.save(update_fields=["count"] if partial else None)
        assert PricedItem.objects.get().count == 3


@pytest.mark.parametrize("late", [False, True])
def test_clean_checks_the_resolved_default_and_keeps_failed_values_private(late):
    item = PricedItem(count=2)
    if late:
        item.amount = 888
    original = item.amount
    with pytest.raises(NovaValidationError) as error:
        item.save()
    assert error.value.details == {"amount": "invalid"}
    assert "private price rule" not in str(error.value)
    assert error.value.__context__ is None
    assert not PricedItem.objects.exists()
    assert item.pk is None and item._state.adding and item.amount == original
    item.ceiling = 120
    item.save()
    assert item.amount == PricedItem.objects.get().amount == 100


def test_cross_column_rule_uses_saved_ceiling_and_preserves_unrelated_draft():
    item = PricedItem.objects.create(amount=1, count=3)
    item.ceiling = 200
    item.amount = PricedItem().amount
    with pytest.raises(NovaValidationError):
        item.save(update_fields=["amount"])
    assert item.ceiling == 200
    assert PricedItem.objects.values_list("amount", "ceiling").get() == (1, 10)


def test_post_write_clean_cannot_silently_change_resolved_values(monkeypatch):
    def normalize(self):
        if not isinstance(self.amount, DatabaseDefault):
            self.amount = 5

    monkeypatch.setattr(PricedItem, "clean", normalize)
    with pytest.raises(NovaValidationError):
        PricedItem.objects.create(count=1)
    assert not PricedItem.objects.exists()


def test_clean_can_replace_a_pending_default_with_a_concrete_value(monkeypatch):
    calls = []

    def replace(self):
        calls.append(self.count)
        if isinstance(self.count, DatabaseDefault):
            self.count = 1

    monkeypatch.setattr(PricedItem, "clean", replace)
    item = PricedItem.objects.create(amount=2)
    assert len(calls) == 1
    assert item.count == PricedItem.objects.get().count == 1

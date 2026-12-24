"""Exercise F() operand types and guard against a changed write target or result."""

from decimal import Decimal

import pytest
from django.db import connection, models
from django.db.models import F, Value
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class MeterReading(NovaModel):
    quantity = models.IntegerField(default=5)
    ratio = models.FloatField(default=0.5)
    amount = models.DecimalField(default=Decimal("2.00"), max_digits=12, decimal_places=2)
    label = models.CharField(default="17", max_length=12)
    updated = models.DateTimeField(auto_now=True, blank=True, null=True)
    # An existing field can share the first candidate SQL alias.
    _nova_config = NovaConfig(exclude_from_pydantic=["_nova_value_0"])
    _nova_value_0 = models.IntegerField(default=42)

    class Meta:
        app_label = "tests"


def test_mixed_numeric_expressions_preserve_types_and_do_not_replay():
    row = MeterReading.objects.create()
    row.quantity = Value(12) - F("quantity")
    row.ratio = F("ratio") + 0.25
    row.amount = F("amount") + Decimal("1.00")

    with CaptureQueriesContext(connection) as queries:
        row.save(update_fields=["quantity", "ratio", "amount"])

    assert sum(q["sql"].startswith("UPDATE ") for q in queries) == 1
    assert (row.quantity, row.ratio, row.amount) == (7, 0.75, Decimal("3.00"))
    assert isinstance(row.amount, Decimal)
    assert MeterReading.objects.get()._nova_value_0 == 42
    row.save()
    assert MeterReading.objects.values_list("quantity", "ratio", "amount").get() == (
        7,
        0.75,
        Decimal("3.00"),
    )


def test_local_primary_key_alias_is_a_numeric_source():
    row = MeterReading.objects.create(pk=72)
    # Avoid an interned string to exercise value equality for the alias.
    row.quantity = F("".join(["p", "k"]))
    row.save(update_fields=["quantity"])
    assert row.quantity == MeterReading.objects.get().quantity == 72


@pytest.mark.parametrize(
    ("field", "expression"),
    [
        ("quantity", F("label")),
        ("label", F("quantity")),
        ("quantity", F("quantity") + Decimal("1.0")),
        ("quantity", F("quantity") + 1.5),
        ("quantity", F("quantity") + True),
        ("ratio", F("ratio") + Decimal("1.0")),
        ("amount", F("amount") + 1.5),
        ("quantity", F(12)),
        ("updated", F("updated")),
    ],
)
def test_incompatible_expression_is_rejected_before_update(field, expression):
    row = MeterReading.objects.create()
    original = getattr(row, field)
    setattr(row, field, expression)

    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as error:
        row.save(update_fields=[field])

    assert error.value.details == {field: "unsupported_expression"}
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert getattr(row, field) is expression
    assert getattr(MeterReading.objects.get(), field) == original


def test_signal_reducing_the_expression_input_rolls_back_the_whole_write():
    row = MeterReading.objects.create()
    row.quantity = expression = F("quantity") + 2

    def reduce_input(sender, **kwargs):
        sender.objects.filter(pk=row.pk).update(quantity=1)

    pre_save.connect(reduce_input, sender=MeterReading)
    try:
        with pytest.raises(NovaValidationError) as error:
            row.save(update_fields=["quantity"])
    finally:
        pre_save.disconnect(reduce_input, sender=MeterReading)

    assert error.value.details == {"quantity": "expression_changed"}
    assert row.quantity is expression
    assert MeterReading.objects.get().quantity == 5


@pytest.mark.parametrize(("field", "delta"), [("quantity", -1), ("pk", -1), ("pk", 1)])
def test_clean_cannot_redirect_a_write_or_reduce_the_expression_result(field, delta, monkeypatch):
    first, row, last = [MeterReading.objects.create(pk=k) for k in (19, 20, 21)]
    row.quantity = expression = F("quantity") + 2

    def change(self):
        setattr(self, field, getattr(self, field) + delta)

    monkeypatch.setattr(MeterReading, "clean", change)
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as error:
        row.save()

    assert error.value.details == {"quantity": "expression_changed"}
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert row.quantity is expression
    assert list(MeterReading.objects.order_by("pk").values_list("pk", "quantity")) == [
        (first.pk, 5),
        (20, 5),
        (last.pk, 5),
    ]

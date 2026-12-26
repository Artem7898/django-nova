"""Compare validated Decimal expressions with the amount the database stores."""

from decimal import Decimal

import pytest
from django.db import connection, models, transaction
from django.db.models import F
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext

from nova import NovaConfig, NovaModel, TypedField
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class DecimalExpressionLedger(NovaModel):
    amount = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.10"))
    rate = models.DecimalField(max_digits=6, decimal_places=3, default=Decimal("1.200"))
    tax = TypedField(models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True))

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        (F("amount") + Decimal("0.20"), "0.30"),
        (F("amount") + 1, "1.10"),
        (F("amount") * F("rate"), "0.12"),
        (F("amount") * Decimal("1.50"), "0.15"),
        (F("amount") - Decimal("0.1000"), "0.00"),
    ],
)
def test_decimal_preview_accepts_representable_results(strict, expression, expected, monkeypatch):
    monkeypatch.setattr(
        DecimalExpressionLedger, "_nova_config", NovaConfig(strict_validation=strict)
    )
    row = DecimalExpressionLedger.objects.create()
    row.amount = expression

    with CaptureQueriesContext(connection) as queries:
        row.save(update_fields=["amount"])

    writes = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
    assert len(writes) == 1 and writes[0].count('"amount"') == 2
    assert row.amount == DecimalExpressionLedger.objects.get().amount == Decimal(expected)
    assert row.amount.as_tuple().exponent == -2
    row.save()
    assert DecimalExpressionLedger.objects.get().amount == Decimal(expected)


def test_decimal_preview_uses_the_target_scale_for_typed_and_null_values():
    row = DecimalExpressionLedger.objects.create()
    row.tax = F("tax") * F("rate")
    row.save()
    assert row.tax is None
    row.tax = F("rate")
    row.save()
    assert row.tax == DecimalExpressionLedger.objects.get().tax == Decimal("1.20")
    assert row.tax.as_tuple().exponent == -2


def test_decimal_update_or_create_distinguishes_insert_and_update():
    options = {
        "defaults": {"amount": F("amount") * Decimal("1.500")},
        "create_defaults": {"amount": Decimal("2.50")},
    }
    row, created = DecimalExpressionLedger.objects.update_or_create(pk=12, **options)
    assert created and row.amount == Decimal("2.50")
    row, created = DecimalExpressionLedger.objects.update_or_create(pk=12, **options)
    assert not created
    assert row.amount == DecimalExpressionLedger.objects.get().amount == Decimal("3.75")


@pytest.mark.parametrize("step", [Decimal("0.005"), Decimal("0.010")])
def test_decimal_overflow_rejects_the_entire_write_and_keeps_the_transaction_usable(step):
    row = DecimalExpressionLedger.objects.create(amount=Decimal("999.99"))
    row.amount = expression = F("amount") + step
    row.rate = Decimal("2.100")

    with transaction.atomic():
        with (
            CaptureQueriesContext(connection) as queries,
            pytest.raises(NovaValidationError) as error,
        ):
            row.save()
        assert set(error.value.details) == {"amount"}
        assert not any(q["sql"].startswith("UPDATE ") for q in queries)
        assert row.amount is expression
        assert DecimalExpressionLedger.objects.values_list("amount", "rate").get() == (
            Decimal("999.99"),
            Decimal("1.200"),
        )
        row.amount = F("amount") - Decimal("0.010")
        row.save(update_fields=["amount"])
    assert DecimalExpressionLedger.objects.get().amount == Decimal("999.98")


def test_mixed_scales_use_original_columns_and_respect_an_outer_rollback():
    row = DecimalExpressionLedger.objects.create()
    with transaction.atomic():
        row.amount = F("rate") * Decimal("2.500")
        row.rate = F("amount") * Decimal("1.110")
        row.save()
        assert (row.amount, row.rate) == (Decimal("3.00"), Decimal("0.111"))
        assert DecimalExpressionLedger.objects.values_list("amount", "rate").get() == (
            row.amount,
            row.rate,
        )
        transaction.set_rollback(True)
    row.refresh_from_db()
    assert (row.amount, row.rate) == (Decimal("0.10"), Decimal("1.200"))


def test_post_validation_change_of_decimal_inputs_rolls_back():
    row = DecimalExpressionLedger.objects.create()
    row.amount = expression = F("amount") * F("rate")

    def change_rate(sender, **kwargs):
        sender.objects.filter(pk=row.pk).update(rate=Decimal("2.000"))

    pre_save.connect(change_rate, sender=DecimalExpressionLedger)
    try:
        with pytest.raises(NovaValidationError, match="expression_changed"):
            row.save(update_fields=["amount"])
    finally:
        pre_save.disconnect(change_rate, sender=DecimalExpressionLedger)
    assert row.amount is expression
    assert DecimalExpressionLedger.objects.values_list("amount", "rate").get() == (
        Decimal("0.10"),
        Decimal("1.200"),
    )


if connection.vendor == "postgresql":

    @pytest.mark.parametrize(
        ("rate", "expected"),
        [("1.005", "1.01"), ("-1.005", "-1.01"), ("1.004", "1.00"), ("999.994", "999.99")],
    )
    def test_postgres_rounds_the_final_preview_like_numeric_assignment(rate, expected, monkeypatch):
        row, control = [
            DecimalExpressionLedger.objects.create(rate=Decimal(rate)) for _ in range(2)
        ]
        expression = (F("rate") + Decimal("0.004")) - Decimal("0.004")
        DecimalExpressionLedger.objects.filter(pk=control.pk).update(amount=expression)
        control.refresh_from_db()
        assert control.amount == Decimal(expected)

        validated = []
        monkeypatch.setattr(
            DecimalExpressionLedger, "clean", lambda self: validated.append(self.amount)
        )
        row.amount = expression
        with CaptureQueriesContext(connection) as queries:
            row.save()

        assert validated == [control.amount]
        assert validated[0].as_tuple().exponent == -2
        assert row.amount == DecimalExpressionLedger.objects.get(pk=row.pk).amount == control.amount
        [write] = [q["sql"] for q in queries if q["sql"].startswith("UPDATE ")]
        assert '"rate" +' in write and "ROUND(" not in write


if connection.vendor == "sqlite":

    @pytest.mark.parametrize("step", [Decimal("0.005"), Decimal("1E-16"), Decimal("-1E-16")])
    def test_sqlite_never_silently_discards_fractional_digits(step):
        row = DecimalExpressionLedger.objects.create()
        row.amount = expression = F("amount") + step
        with (
            CaptureQueriesContext(connection) as queries,
            pytest.raises(NovaValidationError) as error,
        ):
            row.save()
        assert set(error.value.details) == {"amount"}
        assert not any(q["sql"].startswith("UPDATE ") for q in queries)
        assert row.amount is expression
        assert DecimalExpressionLedger.objects.get().amount == Decimal("0.10")

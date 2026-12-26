"""Read back computed fields referenced by explicit schemas inside the write."""

from datetime import date

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, models, transaction
from django.test.utils import CaptureQueriesContext
from pydantic import BaseModel, Field, model_validator
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem import to_drf_serializer

pytestmark = pytest.mark.django_db


class CalculationInput(BaseModel):
    value: int | None = None
    total: int | None = None


class Calculation(NovaModel):
    value = models.IntegerField(db_default=6)
    total = models.GeneratedField(
        expression=models.F("value") * 2, output_field=models.IntegerField(), db_persist=True
    )
    memo = models.CharField(max_length=32, default="stored")
    _nova_config = NovaConfig(pydantic_schema=CalculationInput)

    class Meta:
        app_label = "tests"


class BoundedInput(CalculationInput):
    total: int | None = Field(default=None, le=10)


class BoundedCalculation(Calculation):
    _nova_config = NovaConfig(pydantic_schema=BoundedInput)

    class Meta:
        app_label = "tests"
        proxy = True


@pytest.mark.parametrize("pk", [None, 101])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_generated_limit_rolls_back_and_restores_new_instance(pk, asynchronous):
    row = BoundedCalculation(pk=pk, value=6)
    save = async_to_sync(row.asave) if asynchronous else row.save
    with transaction.atomic():
        with pytest.raises(NovaValidationError) as exc:
            save()
        assert exc.value.details == {"total": "less_than_equal"}
        assert not Calculation.objects.exists()
    assert row.pk == pk and row._state.adding and row._state.db is None
    assert "total" not in vars(row)
    row.value = 4
    save()
    assert row.total == Calculation.objects.get().total == 8


@pytest.mark.parametrize("mode", ["full", "partial", "deferred", "expression"])
def test_generated_limit_rejects_update_and_preserves_unwritten_draft(mode):
    row = BoundedCalculation.objects.create(value=4)
    if mode == "deferred":
        row = BoundedCalculation.objects.only("value").get()
    else:
        row.memo = "draft"
    deferred = row.get_deferred_fields()
    row.value = proposed = models.F("value") + 2 if mode == "expression" else 6
    with pytest.raises(NovaValidationError) as exc:
        row.save(update_fields=["value"] if mode in {"partial", "expression"} else None)
    assert exc.value.details == {"total": "less_than_equal"}
    assert row.get_deferred_fields() == deferred and row.value is proposed
    assert Calculation.objects.values_list("value", "total", "memo").get() == (4, 8, "stored")
    row.value = 5
    row.save(update_fields=["value"])
    assert row.get_deferred_fields() == deferred
    assert row.total == 10
    if mode != "deferred":
        assert row.memo == "draft"
    assert Calculation.objects.values_list("value", "total", "memo").get() == (5, 10, "stored")


def test_generated_field_and_database_default_share_one_readback():
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError):
        BoundedCalculation.objects.create()
    assert sum(q["sql"].startswith("SELECT ") for q in queries) == 1
    assert not Calculation.objects.exists()


def test_cross_column_validator_does_not_compare_with_an_old_total(monkeypatch):
    class Consistent(BoundedInput):
        @model_validator(mode="after")
        def double(self):
            if self.total is not None and self.total != self.value * 2:
                raise ValueError("Inconsistent total")
            return self

    monkeypatch.setattr(BoundedCalculation, "_nova_config", NovaConfig(pydantic_schema=Consistent))
    row = BoundedCalculation.objects.create(value=3)
    row.value = 4
    row.save(update_fields=["value"])
    assert row.to_pydantic().total == 8
    form = to_drf_serializer(BoundedCalculation)(row, data={"value": 5}, partial=True)
    form.is_valid(raise_exception=True)
    assert form.save().total == 10
    assert form.data["total"] == 10


def test_disabled_strict_validation_preserves_the_opt_out(monkeypatch):
    monkeypatch.setattr(
        BoundedCalculation,
        "_nova_config",
        NovaConfig(pydantic_schema=BoundedInput, strict_validation=False),
    )
    row = BoundedCalculation.objects.create(value=6)
    assert Calculation.objects.get(pk=row.pk).total == 12


@pytest.mark.parametrize("method", ["post", "patch"])
def test_drf_rejects_invalid_database_result_even_with_forged_input(method):
    class CalculationView(ModelViewSet):
        queryset = BoundedCalculation.objects.all()
        serializer_class = to_drf_serializer(BoundedCalculation)

    action = "create" if method == "post" else "partial_update"
    args = {} if method == "post" else {"pk": BoundedCalculation.objects.create(value=4).pk}
    request = getattr(APIRequestFactory(), method)("/", {"value": 6, "total": 0}, format="json")
    response = CalculationView.as_view({method: action})(request, **args)
    assert response.status_code == 400
    assert response.data["total"][0].code == "less_than_equal"
    expected = [] if method == "post" else [(4, 8)]
    assert list(Calculation.objects.values_list("value", "total")) == expected


@pytest.mark.parametrize("operation", ["insert", "manual_pk", "update", "partial"])
def test_generated_validation_cannot_be_redirected_by_post_save(operation):
    from django.db.models.signals import post_save

    other = BoundedCalculation.objects.create(value=4)
    inserting = operation in {"insert", "manual_pk"}
    if inserting:
        row = BoundedCalculation(pk=102 if operation == "manual_pk" else None)
    else:
        row = BoundedCalculation.objects.create(value=3)
    key = row.pk
    row.value = 6
    expected = list(Calculation.objects.order_by("pk").values_list("pk", "total"))

    def redirect(sender, instance, **kwargs):
        instance.pk = other.pk

    post_save.connect(redirect, sender=BoundedCalculation)
    try:
        with pytest.raises(NovaValidationError):
            row.save(update_fields=["value"] if operation == "partial" else None)
    finally:
        post_save.disconnect(redirect, sender=BoundedCalculation)

    assert row.pk == key and row._state.adding is inserting
    assert list(Calculation.objects.order_by("pk").values_list("pk", "total")) == expected


class DailyCalculation(NovaModel):
    issued = models.DateField(db_default=date(2026, 3, 5))
    value = models.IntegerField()
    total = models.GeneratedField(
        expression=models.F("value") * 2,
        output_field=models.IntegerField(),
        db_persist=True,
        unique_for_date="issued",
    )
    _nova_config = NovaConfig(pydantic_schema=CalculationInput)

    class Meta:
        app_label = "tests"


def test_generated_date_check_uses_the_computed_value_on_insert_and_update():
    first = DailyCalculation.objects.create(value=1)
    with pytest.raises(NovaValidationError, match="total=unique_for_date"):
        DailyCalculation.objects.create(value=1)
    next_row = DailyCalculation.objects.create(value=2)
    next_row.value = first.value
    with pytest.raises(NovaValidationError, match="total=unique_for_date"):
        next_row.save(update_fields=["value"])
    assert list(DailyCalculation.objects.order_by("value").values_list("total", flat=True)) == [
        2,
        4,
    ]

"""Exercise destination-specific validation through Django's public model hooks."""

from contextlib import nullcontext
from datetime import date

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import connection, models
from django.test.utils import isolate_apps

from nova import NovaModel
from nova.validation.database import clean_field, validation_database

pytestmark = pytest.mark.django_db


class LedgerEntry(NovaModel):
    token = models.CharField(max_length=32, unique=True, null=True, blank=True)
    starts = models.DateField(null=True)
    ends = models.DateField(null=True)
    title = models.CharField(max_length=32, unique_for_date="starts", unique_for_month="ends")
    reference = models.CharField(max_length=32)

    class Meta:
        app_label = "tests"
        constraints = [models.UniqueConstraint(fields=["reference"], name="ledger_reference")]


@pytest.mark.parametrize(("value", "empty_is_null"), [(None, False), ("", True)])
def test_missing_unique_value_needs_no_lookup(
    value, empty_is_null, monkeypatch, django_assert_num_queries
):
    monkeypatch.setattr(connection.features, "interprets_empty_strings_as_nulls", empty_is_null)
    item = LedgerEntry(token=value)
    with validation_database(item, "default"), django_assert_num_queries(0):
        item.validate_unique()


@pytest.mark.parametrize(("value", "empty_is_null"), [("", False), ("used", True)])
def test_present_unique_value_still_conflicts(value, empty_is_null, monkeypatch):
    LedgerEntry.objects.bulk_create([LedgerEntry(token=value)])
    monkeypatch.setattr(connection.features, "interprets_empty_strings_as_nulls", empty_is_null)
    item = LedgerEntry(token=value)
    with validation_database(item, "default"), pytest.raises(ValidationError) as error:
        item.validate_unique()
    assert error.value.error_dict["token"][0].code == "unique"


def test_missing_date_preserves_later_checks_and_error_parameters():
    LedgerEntry.objects.bulk_create([LedgerEntry(title="April", ends=date(2025, 4, 1))])
    item = LedgerEntry(title="April", starts=None, ends=date(2026, 4, 30))
    with validation_database(item, "default"), pytest.raises(ValidationError) as error:
        item.validate_unique()
    (failure,) = error.value.error_dict["title"]
    assert failure.code == "unique_for_date"
    assert failure.params["lookup_type"] == "month"
    assert failure.params["date_field"] == "ends"


def test_constraint_exclusions_reach_the_database_check(django_assert_num_queries):
    LedgerEntry.objects.bulk_create([LedgerEntry(reference="same")])
    item = LedgerEntry(reference="same")
    with validation_database(item, "default"):
        with django_assert_num_queries(0):
            item.validate_constraints(exclude={"reference"})
        with pytest.raises(ValidationError) as error:
            item.validate_constraints()
    assert error.value.error_dict["reference"][0].code == "unique"


@isolate_apps("tests")
def test_custom_constraint_errors_keep_their_declared_locations():
    class ScopedConstraint(models.BaseConstraint):
        def validate(self, model, instance, exclude=None, using="default"):
            raise ValidationError("Duplicate in scope", code="unique")

    class MappedConstraint(models.UniqueConstraint):
        def validate(self, model, instance, exclude=None, using="default"):
            raise ValidationError({"reference": "Invalid reference"})

    class ScopedEntry(LedgerEntry):
        class Meta:
            app_label = "tests"
            proxy = True
            constraints = [
                ScopedConstraint(name="scope"),
                MappedConstraint(name="mapping", fields=["token"]),
            ]

    item = ScopedEntry()
    with validation_database(item, "default"), pytest.raises(ValidationError) as error:
        item.validate_constraints()
    assert error.value.message_dict == {
        NON_FIELD_ERRORS: ["Duplicate in scope"],
        "reference": ["Invalid reference"],
    }


@isolate_apps("tests")
def test_manager_sees_destination_before_building_unique_lookup():
    class RegionalManager(models.Manager):
        def get_queryset(self):
            return super().get_queryset().filter(reference=self._db)

    class RegionalEntry(LedgerEntry):
        objects = RegionalManager()

        class Meta:
            app_label = "tests"
            proxy = True
            unique_together = (("title", "reference"),)

    LedgerEntry.objects.bulk_create([LedgerEntry(title="duplicate", reference="default")])
    item = RegionalEntry(title="duplicate", reference="default")
    with validation_database(item, "default"), pytest.raises(ValidationError) as error:
        item.validate_unique()
    assert error.value.error_dict[NON_FIELD_ERRORS][0].code == "unique_together"


def test_edited_row_checks_unique_value_after_primary_key(django_assert_num_queries):
    LedgerEntry.objects.bulk_create(
        [LedgerEntry(token="a", reference="first"), LedgerEntry(token="b", reference="second")]
    )
    item = LedgerEntry.objects.get(token="a")
    item.token = "b"
    with (
        validation_database(item, "default"),
        django_assert_num_queries(1),
        pytest.raises(ValidationError) as error,
    ):
        item.validate_unique()
    assert error.value.error_dict["token"][0].code == "unique"


if hasattr(models, "CompositePrimaryKey"):

    class PartitionedEntry(NovaModel):
        pk = models.CompositePrimaryKey("owner", "number")
        owner = models.IntegerField()
        number = models.IntegerField()
        token = models.CharField(max_length=32, unique=True)

        class Meta:
            app_label = "tests"

    def test_edit_skips_primary_key_components_but_checks_later_fields(django_assert_num_queries):
        PartitionedEntry.objects.bulk_create(
            [
                PartitionedEntry(owner=1, number=1, token="old"),
                PartitionedEntry(owner=1, number=2, token="duplicate"),
            ]
        )
        item = PartitionedEntry.objects.get(owner=1, number=1)
        item.token = "duplicate"
        with (
            validation_database(item, "default"),
            django_assert_num_queries(1),
            pytest.raises(ValidationError) as error,
        ):
            item.validate_unique()
        assert error.value.error_dict["token"][0].code == "unique"

    def test_cleared_composite_key_no_longer_identifies_the_saved_row():
        PartitionedEntry.objects.bulk_create([PartitionedEntry(owner=1, number=2, token="old")])
        item = PartitionedEntry.objects.get(token="old")
        item.number = None
        with validation_database(item, "default"), pytest.raises(ValidationError) as error:
            item.validate_unique()
        assert error.value.error_dict["token"][0].code == "unique"


@pytest.mark.parametrize("alias", [None, "default"])
@isolate_apps()
def test_field_hooks_receive_original_model_and_value(alias):
    class CustomKey(models.ForeignKey):
        def clean(self, value, model_instance):
            return value, model_instance

    class CustomText(models.CharField):
        def clean(self, value, model_instance):
            return value, model_instance

    class Invoice(models.Model):
        target = CustomKey("self", on_delete=models.CASCADE)
        label = CustomText(max_length=20)

        class Meta:
            app_label = "tests"

    invoice = Invoice()
    with validation_database(invoice, alias) if alias else nullcontext():
        for field, value in [("target", 42), ("label", "paid")]:
            cleaned, source = clean_field(invoice, Invoice._meta.get_field(field), value)
            assert source is invoice
            assert cleaned == value


@isolate_apps()
def test_invalid_reference_preserves_validation_code_and_custom_field_message():
    class Invoice(models.Model):
        target = models.ForeignKey(
            ContentType,
            on_delete=models.CASCADE,
            error_messages={"invalid": "Unknown invoice category"},
        )

        class Meta:
            app_label = "tests"

    invoice = Invoice()
    with validation_database(invoice, "default"), pytest.raises(ValidationError) as error:
        clean_field(invoice, Invoice._meta.get_field("target"), -1)
    assert error.value.code == "invalid"
    assert error.value.messages == ["Unknown invoice category"]

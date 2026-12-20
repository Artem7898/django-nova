"""Save-time uniqueness must be checked against the destination database."""

from datetime import date

import pytest
from asgiref.sync import async_to_sync
from django.core.exceptions import ValidationError
from django.db import connection, connections, models
from django.db.utils import ConnectionHandler
from django.test import override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps

from nova import NovaModel
from nova.async_orm import AsyncNovaManager
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db(transaction=True)
OTHER = "validation_other"


@pytest.fixture
def records():
    with isolate_apps("tests"):

        class RoutedRecord(NovaModel):
            code = models.CharField(max_length=32, unique=True)
            day = models.DateField()
            daily = models.CharField(max_length=32, unique_for_date="day")
            monthly = models.CharField(max_length=32, unique_for_month="day")
            yearly = models.CharField(max_length=32, unique_for_year="day")
            series = models.CharField(max_length=32)
            number = models.IntegerField()
            reference = models.CharField(max_length=32)
            section = models.CharField(max_length=32, blank=True, null=True)
            # Exercise the ordinary Django manager as well as an async entry point.
            objects = models.Manager()
            async_objects = AsyncNovaManager()

            class Meta:
                app_label = "tests"
                unique_together = (("series", "number"),)
                constraints = [
                    models.UniqueConstraint(fields=["reference"], name="routed_unique_reference"),
                    models.UniqueConstraint(
                        fields=["section", "number"], name="routed_section_number"
                    ),
                ]

            def validate_unique(self, exclude=None):
                if self.code == "nested":
                    type(self)(**values("inner")).save(using="default")
                if self.code == "custom_unique":
                    raise ValidationError({"code": "Rejected by application"})
                super().validate_unique(exclude=exclude)

            def validate_constraints(self, exclude=None):
                if self.code == "custom_constraint":
                    raise ValidationError({"code": "Rejected by application"})
                super().validate_constraints(exclude=exclude)

        class RoutedChild(RoutedRecord):
            note = models.CharField(max_length=32)

            class Meta:
                app_label = "tests"

        databases = ConnectionHandler(
            {
                "default": {},
                OTHER: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
            }
        )
        secondary = databases[OTHER]
        connections[OTHER] = secondary
        try:
            for database in (connection, secondary):
                with database.schema_editor() as editor:
                    editor.create_model(RoutedRecord)
                    editor.create_model(RoutedChild)
            try:
                yield RoutedRecord, RoutedChild
            finally:
                with connection.schema_editor() as editor:
                    editor.delete_model(RoutedChild)
                    editor.delete_model(RoutedRecord)
        finally:
            del connections[OTHER]
            secondary.close()


def values(token):
    return {
        "code": token,
        "day": date(2026, 2, 3),
        "daily": token,
        "monthly": token,
        "yearly": token,
        "series": token,
        "number": 1,
        "reference": token,
    }


@pytest.mark.parametrize("asynchronous", [False, True])
def test_conflicts_in_another_database_do_not_block_creates_or_updates(records, asynchronous):
    record, _ = records
    record.objects.create(**values("present"))
    with CaptureQueriesContext(connection) as unexpected:
        item = record(**values("present"))
        if asynchronous:
            async_to_sync(item.asave)(using=OTHER)
        else:
            item.save(using=OTHER)
        # An unchanged unique value must exclude this row on both validation passes.
        item.save(using=OTHER, update_fields=["number"])
    assert not unexpected.captured_queries
    assert record.objects.using(OTHER).get().pk == item.pk


@pytest.mark.parametrize(
    ("field", "day", "expected"),
    [
        ("code", date(2026, 2, 3), {"code": "unique"}),
        ("daily", date(2026, 2, 3), {"daily": "unique_for_date"}),
        ("monthly", date(2025, 2, 5), {"monthly": "unique_for_date"}),
        ("yearly", date(2026, 4, 5), {"yearly": "unique_for_date"}),
        ("series", date(2026, 2, 3), {"non_field_errors": "unique_together"}),
        ("reference", date(2026, 2, 3), {"reference": "unique"}),
    ],
)
def test_target_only_conflict_is_a_validation_error(records, field, day, expected):
    record, _ = records
    rows = record.objects.using(OTHER)
    rows.bulk_create([record(**values("used"))])
    data = values("new") | {field: "used", "day": day}
    with (
        CaptureQueriesContext(connection) as unexpected,
        pytest.raises(NovaValidationError) as error,
    ):
        record(**data).save(using=OTHER)
    assert error.value.details == expected
    assert not unexpected.captured_queries
    assert rows.count() == 1


@pytest.mark.parametrize(("field", "code"), [("code", "unique"), ("daily", "unique_for_date")])
def test_serialization_masks_do_not_hide_uniqueness_conflicts(records, field, code):
    record, _ = records

    class RedactedRecord(record):
        class Meta:
            app_label = "tests"
            proxy = True

        def serializable_value(self, field_name):
            if field_name in {"code", "daily"}:
                return "[redacted]"
            return super().serializable_value(field_name)

    rows = record.objects.using(OTHER)
    rows.bulk_create([record(**values("used"))])
    item = RedactedRecord(**(values("new") | {field: "used"}))
    assert item.serializable_value(field) == "[redacted]"
    with pytest.raises(NovaValidationError) as error:
        item.save(using=OTHER)
    assert error.value.details == {field: code}
    assert rows.count() == 1


def test_async_manager_does_not_persist_a_duplicate_date(records):
    record, _ = records
    rows = record.objects.using(OTHER)
    rows.bulk_create([record(**values("used"))])
    manager = record.async_objects.db_manager(OTHER)

    async def create():
        await manager.acreate(**(values("new") | {"daily": "used"}))

    with pytest.raises(NovaValidationError, match="daily=unique_for_date"):
        async_to_sync(create)()
    assert rows.count() == 1


def test_partial_update_checks_the_stored_date_on_the_correct_database(records):
    record, _ = records
    rows = record.objects.using(OTHER)
    rows.bulk_create([record(**values("first")), record(**values("second"))])
    item = rows.get(code="second")
    item.daily = "first"
    item.day = date(2027, 3, 4)
    with (
        CaptureQueriesContext(connection) as unexpected,
        pytest.raises(NovaValidationError, match="daily=unique_for_date"),
    ):
        async_to_sync(item.asave)(using=OTHER, update_fields=["daily"])
    assert not unexpected.captured_queries
    assert rows.get(pk=item.pk).daily == "second"


def test_inherited_checks_use_the_parent_key(records):
    record, child = records
    item = child(**values("old"), note="initial")
    item.save(using=OTHER)
    item.note = "edited"
    item.save(using=OTHER, update_fields=["note"])
    with pytest.raises(NovaValidationError, match="reference=unique"):
        child(**(values("valid") | {"reference": "old"}), note="duplicate").save(using=OTHER)
    with pytest.raises(NovaValidationError, match="code=unique"):
        child(**(values("new") | {"code": "old"}), note="duplicate").save(using=OTHER)
    assert record.objects.using(OTHER).count() == 1


class WriterRouter:
    def db_for_write(self, model, **hints):
        return OTHER

    def db_for_read(self, model, **hints):
        return "default"


@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_router_selected_write_wins_over_read_route(records):
    record, _ = records
    record.objects.using(OTHER).bulk_create([record(**values("stored"))])
    with pytest.raises(NovaValidationError, match="daily=unique_for_date"):
        record(**(values("other") | {"daily": "stored"})).save()
    # An explicit alias also overrides a write router for constraint validation.
    with CaptureQueriesContext(connections[OTHER]) as unexpected:
        record(**values("stored")).save(using="default")
    assert not unexpected.captured_queries


@pytest.mark.parametrize("token", ["custom_unique", "custom_constraint"])
def test_custom_hooks_and_standalone_validation_keep_their_contracts(records, token):
    record, _ = records
    item = record(**values(token))
    with pytest.raises(NovaValidationError, match="code=invalid"):
        item.save(using=OTHER)
    # After failure, a direct call must retain Django's ordinary database routing.
    item.code = "in_default"
    record.objects.bulk_create([record(**values("in_default"))])
    with pytest.raises(ValidationError):
        item.validate_unique()
    item.reference = "in_default"
    with pytest.raises(ValidationError):
        item.validate_constraints()


def test_nested_save_restores_outer_validation_target(records):
    record, _ = records
    record.objects.using(OTHER).bulk_create([record(**values("other"))])
    with pytest.raises(NovaValidationError, match="daily=unique_for_date"):
        record(**(values("nested") | {"daily": "other"})).save(using=OTHER)
    assert record.objects.get().code == "inner"


def test_partial_update_checks_the_projected_composite_constraint(records):
    record, _ = records
    rows = record.objects.using(OTHER)
    rows.bulk_create(
        [
            record(**values("first"), section="first"),
            record(**values("second"), section="second"),
        ]
    )
    item = rows.get(code="second")
    item.section = "first"
    item.number = 2
    with pytest.raises(NovaValidationError, match="constraint validation") as error:
        item.save(using=OTHER, update_fields=["section"])
    assert error.value.details == {"non_field_errors": "unique_together"}
    assert rows.get(pk=item.pk).section == "second"


if hasattr(models, "CompositePrimaryKey"):

    @isolate_apps("tests")
    def test_composite_primary_key_conflicts_and_updates(records):
        class Pair(NovaModel):
            pk = models.CompositePrimaryKey("owner", "number")
            owner = models.IntegerField()
            number = models.IntegerField()
            label = models.CharField(max_length=32, unique=True)

            class Meta:
                app_label = "tests"

        with connections[OTHER].schema_editor() as editor:
            editor.create_model(Pair)
        item = Pair(owner=1, number=2, label="first")
        with CaptureQueriesContext(connection) as unexpected:
            item.save(using=OTHER)
            item.save(using=OTHER, update_fields=["label"])
            with pytest.raises(NovaValidationError, match="unique_together"):
                Pair(owner=1, number=2, label="other").save(using=OTHER)
        assert not unexpected.captured_queries
        assert Pair.objects.using(OTHER).count() == 1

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


@pytest.fixture
def references(records):
    record, _ = records

    def reject_reserved(value):
        if value == "reserved":
            raise ValidationError("Reserved code", code="invalid_choice")

    class Assignment(NovaModel):
        parent = models.ForeignKey(
            record,
            to_field="code",
            on_delete=models.CASCADE,
            limit_choices_to=lambda: models.Q(number__gt=0),
            validators=[reject_reserved],
        )
        reviewer = models.OneToOneField(
            record, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
        )
        note = models.CharField(max_length=32)

        class Meta:
            app_label = "tests"

    for db in (connection, connections[OTHER]):
        with db.schema_editor() as editor:
            editor.create_model(Assignment)
    try:
        yield record, Assignment
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Assignment)


@pytest.mark.parametrize("asynchronous", [True, False])
def test_foreign_keys_validate_on_explicit_destination(references, asynchronous):
    record, assignment = references
    parent = record.objects.using(OTHER).create(**values("target"))
    item = assignment(parent_id="target", reviewer_id=str(parent.pk), note="initial")
    with CaptureQueriesContext(connection) as unexpected:
        if asynchronous:
            async_to_sync(item.asave)(using=OTHER)
        else:
            item.save(using=OTHER)
        assert item.reviewer_id == parent.pk
        item.note = "changed"
        item.save(using=OTHER, update_fields=["note"])
    assert not unexpected.captured_queries
    assert assignment.objects.using(OTHER).get().note == "changed"


@pytest.mark.parametrize("code", ["missing", "restricted", "reserved"])
def test_foreign_key_rejected_before_writing_to_target(references, code):
    record, assignment = references
    record.objects.create(**values(code))
    if code != "missing":
        record.objects.using(OTHER).create(**(values(code) | {"number": int(code != "restricted")}))

    with (
        CaptureQueriesContext(connection) as unexpected,
        CaptureQueriesContext(connections[OTHER]) as target,
        pytest.raises(NovaValidationError) as error,
    ):
        assignment(parent_id=code, note="new").save(using=OTHER)
    assert error.value.details == {"parent": "invalid_choice" if code == "reserved" else "invalid"}
    assert not unexpected.captured_queries
    assert not any("INSERT" in query["sql"] for query in target)
    assert not assignment.objects.using(OTHER).exists()


@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_foreign_key_uses_write_router_only_during_save(references):
    from nova.validation.unified import validate_model_instance

    record, assignment = references
    record.objects.using(OTHER).create(**values("target"))
    record.objects.using("default").create(**values("primary"))
    item = assignment(parent_id="target", note="valid")
    with CaptureQueriesContext(connection) as unexpected:
        item.save()
    assert not unexpected.captured_queries
    with pytest.raises(NovaValidationError, match="parent=invalid"):
        validate_model_instance(item)
    with CaptureQueriesContext(connections[OTHER]) as unexpected:
        assignment(parent_id="primary", note="explicit").save(using="default")
    assert not unexpected.captured_queries


def test_partial_save_checks_the_stored_reference_in_the_target(references):
    record, assignment = references
    rows = record.objects.using(OTHER)
    rows.create(**values("first"))
    rows.create(**values("second"))
    item = assignment.objects.using(OTHER).create(parent_id="first", note="old")
    rows.filter(code="first").update(number=0)
    item.parent_id = "second"
    item.note = "new"
    with (
        CaptureQueriesContext(connection) as unexpected,
        pytest.raises(NovaValidationError, match="parent=invalid"),
    ):
        item.save(using=OTHER, update_fields=["note"])
    assert not unexpected.captured_queries
    assert assignment.objects.using(OTHER).get().note == "old"


def test_save_supplies_model_and_instance_to_write_router(records):
    record, _ = records
    item = record(**values("new"))

    class InstanceRouter:
        def db_for_write(self, model, **hints):
            return OTHER if model is record and hints.get("instance") is item else "default"

    with override_settings(DATABASE_ROUTERS=[InstanceRouter()]):
        item.save()
    assert record.objects.using(OTHER).get().code == "new"
    assert not record.objects.exists()


@pytest.mark.parametrize("column", ["parent", "parent_id"])
def test_repair_deferred_fk_by_name_or_attname(references, column):
    record, assignment = references
    parents = record.objects.using(OTHER)
    parents.create(**values("old"))
    parents.create(**values("new"))
    rows = assignment.objects.using(OTHER)
    rows.create(parent_id="old", note="original")
    parents.filter(code="old").update(number=0)  # No longer meets limit_choices_to.

    item = rows.only("note").get()
    assert "parent_id" in item.get_deferred_fields()
    item.parent_id = "new"
    item.note = "draft"
    item.save(using=OTHER, update_fields=iter([column]))
    stored = rows.get()
    assert (stored.parent_id, stored.note) == ("new", "original")
    assert item.note == "draft"
    # A generated scalar DTO must not traverse the foreign key.
    with CaptureQueriesContext(connections[OTHER]) as queries:
        payload = stored.to_dict()
    assert not queries.captured_queries
    assert "parent" not in payload
    assert payload["note"] == "original"


@pytest.mark.parametrize("method", ["clean", "validate"])
def test_overridden_foreign_key_hooks_are_preserved(records, method):
    record, _ = records

    def reject(self, value, instance):
        raise ValidationError("Custom field check", code="invalid_choice")

    custom_key = type("CustomKey", (models.ForeignKey,), {method: reject})

    class CustomAssignment(NovaModel):
        parent = custom_key(record, on_delete=models.CASCADE)

        class Meta:
            app_label = "tests"

    with pytest.raises(NovaValidationError, match="parent=invalid_choice"):
        CustomAssignment(parent_id=1).save(using=OTHER)


def test_standalone_validation_uses_the_loaded_database_for_a_foreign_key(references):
    from nova.validation.unified import validate_model_instance

    record, assignment = references
    record.objects.using(OTHER).create(**values("active"))
    assignment.objects.using(OTHER).create(parent_id="active", note="stored")
    item = assignment.objects.using(OTHER).get()
    with CaptureQueriesContext(connection) as unexpected:
        validate_model_instance(item)
        record.objects.using(OTHER).update(number=0)
        with pytest.raises(NovaValidationError, match="parent=invalid"):
            validate_model_instance(item)
    assert not unexpected.captured_queries


def test_foreign_key_limit_uses_the_managers_write_database(records):
    class ScopeManager(models.Manager):
        def get_queryset(self):
            return super().get_queryset().annotate(active_scope=models.Value(self.db))

    class Account(models.Model):
        scope = models.CharField(max_length=32)
        objects = ScopeManager()

        class Meta:
            app_label = "tests"
            base_manager_name = "objects"

    class Invoice(NovaModel):
        account = models.ForeignKey(
            Account, on_delete=models.CASCADE, limit_choices_to={"scope": models.F("active_scope")}
        )

        class Meta:
            app_label = "tests"

    with connections[OTHER].schema_editor() as editor:
        editor.create_model(Account)
        editor.create_model(Invoice)

    local = Account.objects.using(OTHER).create(scope=OTHER)
    foreign = Account.objects.using(OTHER).create(scope="default")
    with CaptureQueriesContext(connection) as unexpected:
        Invoice(account_id=local.pk).save(using=OTHER)
        with pytest.raises(NovaValidationError, match="account=invalid"):
            Invoice(account_id=foreign.pk).save(using=OTHER)
    assert not unexpected.captured_queries
    assert Invoice.objects.using(OTHER).get().account_id == local.pk


@pytest.fixture
def nested_records(references, monkeypatch):
    from typing import Literal

    from pydantic import BaseModel

    from nova import NovaConfig

    record, assignment = references

    class Enabled(BaseModel):
        series: Literal["enabled"]

    class Request(BaseModel):
        parent: Enabled
        reviewer: Enabled | None

    monkeypatch.setattr(assignment, "_nova_config", NovaConfig(pydantic_schema=Request))
    return record, assignment


@pytest.mark.parametrize("asynchronous", [True, False])
@pytest.mark.parametrize("other_state", ["enabled", "blocked"])
@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_nested_validation_reads_from_the_write_target(nested_records, asynchronous, other_state):
    record, assignment = nested_records
    state = "enabled" if other_state == "blocked" else "blocked"
    record.objects.using("default").create(pk=7, **(values("key") | {"series": state}))
    record.objects.using(OTHER).create(pk=7, **(values("key") | {"series": other_state}))
    row = assignment(parent_id="key", reviewer_id=7, note="requested")
    save = async_to_sync(row.asave) if asynchronous else row.save
    with CaptureQueriesContext(connection) as unexpected:
        if other_state == "enabled":
            save(using=OTHER)
            row.note = "changed"
            save(update_fields=["note"])
            assert assignment.objects.using(OTHER).get().note == "changed"
        else:
            with pytest.raises(NovaValidationError) as exc:
                save(using=OTHER)
            assert set(exc.value.details) == {"parent", "reviewer"}
            assert not assignment.objects.using(OTHER).exists()
    assert not unexpected.captured_queries


def test_nested_validation_uses_persisted_values_without_overwriting_the_draft(nested_records):
    record, assignment = nested_records
    owner = record.objects.using(OTHER).create(**(values("key") | {"series": "blocked"}))
    owner.series = "enabled"
    row = assignment(parent=owner, note="requested")
    assert row.to_pydantic().parent.series == "enabled"
    with pytest.raises(NovaValidationError, match="parent=literal_error"):
        row.save(using=OTHER)
    assert row.parent is owner and owner.series == "enabled"
    assert not assignment.objects.using(OTHER).exists()

    owner.save(using=OTHER)
    with CaptureQueriesContext(connection) as unexpected:
        assignment(parent_id="key", note="accepted").save(using=OTHER)
        with pytest.raises(NovaValidationError):
            assignment(parent_id="missing", note="absent").save(using=OTHER)
    assert not unexpected.captured_queries
    assert assignment.objects.using(OTHER).get().note == "accepted"


@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_nested_forward_and_reverse_joins_keep_write_alias(references, monkeypatch):
    from typing import Literal

    from pydantic import BaseModel

    from nova import NovaConfig

    record, assignment = references

    class Review(BaseModel):
        note: Literal["verified"]

    class Reviewer(BaseModel):
        review: Review

    class Request(BaseModel):
        parent: Reviewer

    class Details(models.Model):
        owner = models.OneToOneField(record, related_name="review", on_delete=models.CASCADE)
        note = models.CharField(max_length=30)

        class Meta:
            app_label = "tests"

    with connections[OTHER].schema_editor() as editor:
        editor.create_model(Details)

    monkeypatch.setattr(assignment, "_nova_config", NovaConfig(pydantic_schema=Request))
    owner = record.objects.using(OTHER).create(**values("key"))
    review = Details.objects.using(OTHER).create(owner=owner, note="verified")
    item = assignment(parent=owner, note="requested")
    with CaptureQueriesContext(connection) as unexpected:
        item.save()
        Details.objects.using(OTHER).filter(pk=review.pk).update(note="invalid")
        with pytest.raises(NovaValidationError, match="parent=literal_error"):
            item.save()
    assert not unexpected.captured_queries


@pytest.mark.parametrize("fields", [None, ["note"], ["note", "parent_id"]])
@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_deferred_nested_keys_load_on_the_write_database(nested_records, fields):
    record, assignment = nested_records
    record.objects.using(OTHER).create(pk=7, **(values("key") | {"series": "enabled"}))
    rows = assignment.objects.using(OTHER)
    rows.create(parent_id="key", reviewer_id=7, note="before")
    row = rows.only("note").get()
    assert row.get_deferred_fields() == {"parent_id", "reviewer_id"}
    row.note = "after"
    with (
        CaptureQueriesContext(connection) as unexpected,
        CaptureQueriesContext(connections[OTHER]) as write,
    ):
        row.save(using=OTHER, update_fields=fields)
    assert not unexpected.captured_queries
    assert rows.get().note == "after"
    if fields is None:
        assert row.get_deferred_fields() == {"parent_id", "reviewer_id"}
        [statement] = [query["sql"] for query in write if query["sql"].startswith("UPDATE ")]
        assert "parent_id" not in statement and "reviewer_id" not in statement


@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_deferred_scalars_are_validated_on_the_write_database(records):
    record, _ = records
    rows = record.objects.using(OTHER)
    rows.create(**values("stored"))
    row = rows.only("section").get()
    deferred = row.get_deferred_fields()
    row.section = "revision"
    with CaptureQueriesContext(connection) as unexpected:
        row.save(using=OTHER)
    assert not unexpected.captured_queries
    assert row.get_deferred_fields() == deferred
    assert rows.get().section == "revision"


@pytest.mark.parametrize("invalid_replica", [False, True])
@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_pk_only_save_never_reloads_a_replica_for_a_full_update(records, invalid_replica):
    record, _ = records
    writer = record.objects.using(OTHER)
    writer.create(pk=1, **values("current"))
    replica = record.objects.using("default")
    replica.create(pk=1, **values("stale"))
    if invalid_replica:
        replica.update(code="")

    row = writer.only("pk").get()
    with (
        CaptureQueriesContext(connection) as reads,
        CaptureQueriesContext(connections[OTHER]) as writes,
        pytest.raises(NovaValidationError, match="loaded"),
    ):
        row.save()
    assert not reads.captured_queries
    assert not any(q["sql"].startswith("UPDATE") for q in writes)
    assert writer.get().code == "current"

    row.section = "edited"
    row.save()
    assert writer.values_list("code", "section").get() == ("current", "edited")


@pytest.mark.parametrize("explicit", [False, True])
@override_settings(DATABASE_ROUTERS=[WriterRouter()])
def test_deferred_replica_edit_uses_only_selected_fields_on_the_writer(records, explicit):
    record, _ = records
    writer = record.objects.using(OTHER)
    writer.create(pk=1, **values("current"))
    replica = record.objects.using("default")
    replica.create(pk=1, **values("stale"))
    row = replica.only("section").get()
    row.section = "edited"
    deferred = row.get_deferred_fields()

    with CaptureQueriesContext(connection) as reads:
        row.save(update_fields=["section"] if explicit else None)

    assert not reads.captured_queries
    assert row.get_deferred_fields() == deferred
    assert row._state.db == OTHER
    assert writer.values_list("code", "section").get() == ("current", "edited")
    assert replica.get().code == "stale"


def test_explicit_writer_preserves_deferred_columns_on_transfer(records):
    record, _ = records
    writer = record.objects.using("default")
    replica = record.objects.using(OTHER)
    writer.create(pk=1, **values("current"))
    replica.create(pk=1, **values("stale"))
    row = replica.only("section").get()
    row.section = "edited"

    with (
        CaptureQueriesContext(connections[OTHER]) as reads,
        CaptureQueriesContext(connection) as writes,
    ):
        row.save(using="default")

    assert not reads.captured_queries
    [sql] = [q["sql"] for q in writes if q["sql"].startswith("UPDATE ")]
    assert '"section"' in sql and '"code"' not in sql
    assert writer.values_list("code", "section").get() == ("current", "edited")
    assert replica.values_list("code", "section").get() == ("stale", None)


@pytest.mark.parametrize("column", ["parent", "parent_id"])
def test_rolled_back_update_discards_a_loaded_deferred_fk_and_cache(references, column):
    record, assignment = references
    record.objects.create(**values("first"))
    record.objects.create(**values("second"))
    rows = assignment.objects.all()
    rows.create(parent_id="first", note="old")
    item = rows.only("note").get()
    item.note = "edited"

    def reject(sender, instance, **kwargs):
        assert instance.parent.code == "first"
        raise RuntimeError("abort after UPDATE")

    models.signals.post_save.connect(reject, sender=assignment)
    try:
        with pytest.raises(RuntimeError, match="abort after UPDATE"):
            item.save(update_fields=["note", column])
    finally:
        models.signals.post_save.disconnect(reject, sender=assignment)

    assert rows.get().note == "old"
    assert "parent_id" in item.get_deferred_fields()
    assert not assignment._meta.get_field("parent").is_cached(item)
    assert rows.update(parent_id="second") == 1
    item.save()
    assert rows.values_list("note", "parent_id").get() == ("edited", "second")

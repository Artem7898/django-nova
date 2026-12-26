"""Date-scoped uniqueness must use the actual values written by the database."""

from datetime import UTC, date, datetime

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, connections, models, transaction
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext, isolate_apps, override_settings

from nova import NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db
ISSUED = date(2026, 3, 5)


class JournalIssue(NovaModel):
    issued = models.DateField(db_default=ISSUED)
    number = models.CharField(max_length=16, db_default="auto", unique_for_date="issued")
    monthly = models.CharField(max_length=16, unique_for_month="issued")
    annual = models.CharField(max_length=16, unique_for_year="issued")

    class Meta:
        app_label = "tests"


def codes(token):
    return {"number": token, "monthly": token, "annual": token}


@pytest.mark.parametrize(
    ("field", "other_day"),
    [
        ("number", ISSUED),
        ("monthly", date(2025, 3, 6)),
        ("annual", date(2026, 4, 7)),
    ],
)
@pytest.mark.parametrize("asynchronous", [False, True])
def test_pending_date_uses_the_correct_period_and_rolls_back_conflicts(
    field, other_day, asynchronous
):
    previous = JournalIssue.objects.create(issued=other_day, **codes("used"))
    row = JournalIssue(**(codes("free") | {field: "used"}))
    pending = row.issued
    save = async_to_sync(row.asave) if asynchronous else row.save

    with transaction.atomic():
        with pytest.raises(NovaValidationError) as error:
            save()
        assert error.value.details == {field: "unique_for_date"}
        assert error.value.__context__ is None
        assert JournalIssue.objects.get() == previous
        assert row.pk is None and row._state.adding and row.issued is pending
        setattr(row, field, "available")
        save()

    assert row.issued == ISSUED
    assert JournalIssue.objects.get(pk=row.pk).issued == ISSUED


def test_default_on_both_sides_and_explicit_date_do_not_skip_number_check():
    original = JournalIssue.objects.create(monthly="one", annual="one")
    assert (original.number, original.issued) == ("auto", ISSUED)
    for options in ({}, {"issued": ISSUED}, {"number": "auto"}):
        with pytest.raises(NovaValidationError) as error:
            JournalIssue.objects.create(monthly="two", annual="two", **options)
        assert error.value.details == {"number": "unique_for_date"}
        assert JournalIssue.objects.get() == original


def test_partial_update_uses_stored_number_excludes_self_and_preserves_draft(monkeypatch):
    def validate_unique(self, exclude=None):
        # Excluding a field on the initial draft must not drop it from the
        # checks on the projected row that the UPDATE will actually write.
        if self.number == "unsaved":
            exclude = {"number"}
        models.Model.validate_unique(self, exclude=exclude)

    monkeypatch.setattr(JournalIssue, "validate_unique", validate_unique)
    JournalIssue.objects.create(issued=ISSUED, **codes("used"))
    previous = date(2025, 2, 4)
    row = JournalIssue.objects.create(
        issued=previous, number="used", monthly="month", annual="year"
    )
    row.number = "unsaved"
    row.issued = JournalIssue().issued

    with pytest.raises(NovaValidationError, match="number=unique_for_date"):
        row.save(update_fields=["issued"])

    assert JournalIssue.objects.get(pk=row.pk).issued == previous
    assert row.number == "unsaved"
    row.number = "new"
    row.issued = JournalIssue().issued
    row.save(update_fields=["number", "issued"])
    row.issued = JournalIssue().issued
    row.save(update_fields=["issued"])
    assert JournalIssue.objects.values_list("number", "issued").get(pk=row.pk) == ("new", ISSUED)


@pytest.mark.django_db(transaction=True)
def test_resolved_date_conflict_uses_the_write_alias():
    alias = "journal_writer"
    databases = ConnectionHandler(
        {
            "default": {},
            alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
        }
    )
    secondary = databases[alias]
    connections[alias] = secondary
    try:
        with secondary.schema_editor() as editor:
            editor.create_model(JournalIssue)
        with CaptureQueriesContext(connection) as unexpected:
            first = JournalIssue(**codes("used"))
            first.save(using=alias)
            with pytest.raises(NovaValidationError, match="number=unique_for_date"):
                JournalIssue(number="used", monthly="free", annual="free").save(using=alias)
        assert not unexpected.captured_queries
        assert JournalIssue.objects.using(alias).get() == first
    finally:
        del connections[alias]
        secondary.close()


class TimedIssue(NovaModel):
    issued = models.DateTimeField(db_default=datetime(2026, 1, 1, 1, tzinfo=UTC))
    number = models.CharField(max_length=16, unique_for_date="issued")

    class Meta:
        app_label = "tests"


@override_settings(TIME_ZONE="America/New_York", USE_TZ=True)
@pytest.mark.parametrize("explicit_first", [True, False])
def test_date_checks_use_the_local_day_for_default_and_explicit_timestamps(explicit_first):
    # Both instants are December 31 in New York, although their UTC dates differ.
    previous = {"issued": datetime(2025, 12, 31, 18, tzinfo=UTC)}
    first, second = (previous, {}) if explicit_first else ({}, previous)
    TimedIssue.objects.create(number="same", **first)
    with pytest.raises(NovaValidationError, match="number=unique_for_date"):
        TimedIssue.objects.create(number="same", **second)

    # January 1 local time is a different day despite sharing the default's UTC date.
    TimedIssue.objects.create(number="same", issued=datetime(2026, 1, 1, 6, tzinfo=UTC))
    assert TimedIssue.objects.count() == 2


def test_explicit_period_still_conflicts_before_insert_with_an_unrelated_default():
    JournalIssue.objects.create(issued=ISSUED, **codes("old"))

    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as error:
        JournalIssue.objects.create(issued=ISSUED, monthly="old", annual="new")

    assert error.value.details == {"monthly": "unique_for_date"}
    assert not any(q["sql"].startswith("INSERT") for q in queries)


@isolate_apps("tests")
def test_deferred_date_checks_preserve_exclusions_requested_by_the_model():
    class NumberOptional(JournalIssue):
        class Meta:
            app_label = "tests"
            proxy = True

        def validate_unique(self, exclude=None):
            super().validate_unique(exclude=set(exclude or ()) | {"number"})

    NumberOptional.objects.create(monthly="first", annual="first")
    NumberOptional.objects.create(monthly="second", annual="second")
    with pytest.raises(NovaValidationError, match="annual=unique_for_date"):
        NumberOptional.objects.create(monthly="third", annual="second")
    assert NumberOptional.objects.count() == 2

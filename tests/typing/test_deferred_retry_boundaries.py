"""Failed save hooks and DRF validation must not expand the next ORM update."""

from contextlib import contextmanager

import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.db.models.signals import post_save, pre_save
from django.test.utils import CaptureQueriesContext
from rest_framework.exceptions import ValidationError

from nova.ecosystem import to_drf_serializer
from tests.models import Lab

pytestmark = pytest.mark.django_db


@pytest.fixture
def lab():
    saved = Lab.objects.create(name="original", budget=10)
    return Lab.objects.only("budget").get(pk=saved.pk)


@contextmanager
def read_name(signal, *, reject):
    def inspect(instance, **kwargs):
        assert instance.name == "original"
        if reject:
            raise RuntimeError("rejected by hook")

    signal.connect(inspect, sender=Lab)
    try:
        yield
    finally:
        signal.disconnect(inspect, sender=Lab)


def check_retry(lab):
    deferred = lab.get_deferred_fields()
    assert Lab.objects.filter(pk=lab.pk).update(name="other writer") == 1
    lab.budget = 25
    with CaptureQueriesContext(connection) as queries:
        lab.save()

    assert Lab.objects.values_list("name", "budget").get() == ("other writer", 25)
    assert deferred == {"name"}
    [sql] = [query["sql"] for query in queries if query["sql"].startswith("UPDATE ")]
    assert connection.ops.quote_name("name") not in sql


@pytest.mark.parametrize("signal", [pre_save, post_save], ids=["pre_save", "post_save"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["save", "asave"])
def test_failed_implicit_save_discards_signal_reads(lab, signal, asynchronous):
    save = async_to_sync(lab.asave) if asynchronous else lab.save
    with read_name(signal, reject=True), pytest.raises(RuntimeError, match="rejected by hook"):
        save()

    check_retry(lab)


@pytest.mark.parametrize("raise_exception", [False, True])
def test_invalid_serializer_discards_deferred_reads(lab, raise_exception):
    form = to_drf_serializer(Lab)(lab, data={"budget": -1}, partial=True)
    if raise_exception:
        with pytest.raises(ValidationError):
            form.is_valid(raise_exception=True)
    else:
        assert not form.is_valid()
    assert "budget" in form.errors

    check_retry(lab)


def test_failed_validation_preserves_assignments_made_before_the_call(lab):
    lab.name = "my edit"
    form = to_drf_serializer(Lab)(lab, data={"budget": -1}, partial=True)
    assert not form.is_valid()
    assert not lab.get_deferred_fields()
    assert lab.name == "my edit"


@pytest.mark.parametrize("signal", [pre_save, post_save], ids=["pre_save", "post_save"])
def test_successful_saves_keep_signal_reads(lab, signal):
    lab.budget = 30
    with read_name(signal, reject=False):
        lab.save()
    assert not lab.get_deferred_fields()
    assert Lab.objects.values_list("name", "budget").get() == ("original", 30)


def test_successful_serializer_keeps_validation_reads(lab):
    form = to_drf_serializer(Lab)(lab, data={"budget": 30}, partial=True)
    form.is_valid(raise_exception=True)
    assert not lab.get_deferred_fields()
    Lab.objects.filter(pk=lab.pk).update(name="other writer")
    form.save()
    assert Lab.objects.values_list("name", "budget").get() == ("other writer", 30)

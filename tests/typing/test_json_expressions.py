"""JSON expression validation compares the preview, the candidate and the stored row."""

import pytest
from django.db import connection, models
from django.db.models import F
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext

from nova import NovaModel, TypedField
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class JsonTransfer(NovaModel):
    source = models.JSONField(null=True, blank=True)
    target = models.JSONField(null=True, blank=True)
    wrapped = TypedField(models.JSONField(default=dict, blank=True))
    label = models.CharField(max_length=20, default="before")

    class Meta:
        app_label = "tests"


@pytest.mark.parametrize("field", ["target", "wrapped"])
@pytest.mark.parametrize("replacement", [True, 1.0, 2])
@pytest.mark.parametrize("partial", [True, False])
def test_in_place_clean_cannot_rewrite_a_json_expression(monkeypatch, field, replacement, partial):
    row = JsonTransfer.objects.create(source={"items": [{"n": 1}]}, **{field: {"n": 99}})
    expression = F("source")
    setattr(row, field, expression)
    row.label = "after"

    def change_value(self):
        getattr(self, field)["items"][0]["n"] = replacement

    monkeypatch.setattr(JsonTransfer, "clean", change_value)
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError) as error:
        row.save(update_fields=[field, "label"] if partial else None)

    assert error.value.details == {field: "expression_changed"}
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert getattr(row, field) is expression
    assert JsonTransfer.objects.values_list(field, "label").get() == ({"n": 99}, "before")


@pytest.mark.parametrize(
    ("source", "replacement"),
    [
        (1, True),
        (False, 0),
        (1, 1.0),
        ({"items": [{"n": 1}]}, {"items": [{"n": True}]}),
        ([1, True], [True, 1]),
    ],
)
def test_signal_substitution_rolls_back_the_entire_json_write(source, replacement):
    row = JsonTransfer.objects.create(source=source, target={"original": True})
    row.target = expression = F("source")
    row.label = "after"

    def substitute(instance, **kwargs):
        instance.target = replacement

    pre_save.connect(substitute, sender=JsonTransfer)
    try:
        with (
            CaptureQueriesContext(connection) as queries,
            pytest.raises(NovaValidationError) as error,
        ):
            row.save(update_fields=["target", "label"])
    finally:
        pre_save.disconnect(substitute, sender=JsonTransfer)

    assert error.value.details == {"target": "expression_changed"}
    assert any(q["sql"].startswith("UPDATE ") for q in queries)
    assert row.target is expression
    assert JsonTransfer.objects.values_list("target", "label").get() == (
        {"original": True},
        "before",
    )


def test_equivalent_reordered_json_and_null_can_be_copied(monkeypatch):
    row = JsonTransfer.objects.create(source={"one": 1, "two": [True, 1.0, "1", None]})
    row.target = F("source")

    def reorder(self):
        if self.target is not None:
            self.target = {"two": self.target["two"], "one": self.target["one"]}

    monkeypatch.setattr(JsonTransfer, "clean", reorder)
    row.save(update_fields=["target"])
    assert row.target == JsonTransfer.objects.get().target == row.source
    assert type(row.target["one"]) is int
    assert [type(value) for value in row.target["two"]] == [bool, float, str, type(None)]

    JsonTransfer.objects.filter(pk=row.pk).update(source=None)
    row.target = F("source")
    row.save(update_fields=["target"])
    assert row.target is None
    assert JsonTransfer.objects.get().target is None


if connection.vendor == "postgresql":
    from django.contrib.postgres.fields import ArrayField

    class JsonArrayTransfer(NovaModel):
        source = ArrayField(models.JSONField())
        target = ArrayField(models.JSONField())

        class Meta:
            app_label = "tests"

    def test_postgres_array_of_json_keeps_a_detached_preview(monkeypatch):
        row = JsonArrayTransfer.objects.create(source=[{"n": 1}], target=[{"n": 2}])
        row.target = expression = F("source")

        def change_value(self):
            self.target[0]["n"] = True

        monkeypatch.setattr(JsonArrayTransfer, "clean", change_value)
        with pytest.raises(NovaValidationError) as error:
            row.save()
        assert error.value.details == {"target": "expression_changed"}
        assert row.target is expression
        assert JsonArrayTransfer.objects.get().target == [{"n": 2}]

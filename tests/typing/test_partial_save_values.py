"""Partial writes must not lose in-place changes or share values with the projected row."""

import json
from copy import copy

import pytest
from django.db import connection, models

from nova import NovaModel
from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db


class ListField(models.Field):
    """A mutable, non-JSON Django field for databases without native arrays."""

    def db_type(self, connection):
        return "text"

    def from_db_value(self, value, expression, connection):
        return json.loads(value)

    def get_prep_value(self, value):
        return json.dumps(value)


def list_field():
    if connection.vendor == "postgresql":
        from django.contrib.postgres.fields import ArrayField

        return ArrayField(models.IntegerField())
    return ListField()


class ListMirror(NovaModel):
    quantity = models.IntegerField()
    data = list_field()

    class Meta:
        app_label = "tests"

    def clean(self):
        self.data[0] = self.quantity


class FileMirror(NovaModel):
    quantity = models.IntegerField()
    data = models.FileField()

    class Meta:
        app_label = "tests"

    def clean(self):
        self.data.name = f"{self.quantity}.txt"


@pytest.mark.parametrize("field", ["quantity", "data"])
@pytest.mark.parametrize(
    ("model", "initial", "updated"), [(ListMirror, [1], [2]), (FileMirror, "1.txt", "2.txt")]
)
def test_partial_write_rejects_changed_projection(model, initial, updated, field):
    item = model.objects.create(quantity=1, data=copy(initial))
    item.quantity = 2
    with pytest.raises(NovaValidationError, match="requires a full save"):
        item.save(update_fields=[field])

    # The second clean() saw a different quantity when only data was supplied.
    assert item.data == updated
    if model is FileMirror:
        assert item.data.instance is item
    stored = model.objects.values_list("quantity", "data")
    assert stored.get() == (1, initial)

    item.save(update_fields=["quantity", "data"])
    assert stored.get() == (2, updated)
    item.quantity = 3
    item.save()
    assert stored.get() == (3, [3] if model is ListMirror else "3.txt")


@pytest.mark.parametrize("raises", [True, False])
def test_unsafe_copy_requires_full_save(raises):
    class UnsafeList(list):
        def __deepcopy__(self, memo):
            if raises:
                raise TypeError("private value")
            return self

    item = ListMirror.objects.create(quantity=1, data=[1])
    item.quantity = 2
    item.data = UnsafeList([2])
    with pytest.raises(NovaValidationError, match="requires a full save") as error:
        item.save(update_fields=["quantity", "data"])
    assert error.value.__context__ is None
    assert ListMirror.objects.values_list("quantity", "data").get() == (1, [1])
    item.save()
    assert ListMirror.objects.values_list("quantity", "data").get() == (2, [2])


class JsonMirror(NovaModel):
    quantity = models.IntegerField()
    data = models.JSONField()

    class Meta:
        app_label = "tests"


def test_partial_save_accepts_reordered_json_objects(monkeypatch):
    initial = {"x": 2, "longkey": [{"a": False, "123": 4}]}
    item = JsonMirror.objects.create(quantity=1, data=initial)

    def reorder(self):
        # JSON encodes the integer key as "123" before comparing the two objects.
        self.data = {"longkey": [{123: 4, "a": False}], "x": 2}

    monkeypatch.setattr(JsonMirror, "clean", reorder)
    item.quantity = 2
    item.save(update_fields=["quantity"])
    item.save(update_fields=["data"])
    item.refresh_from_db()
    assert (item.quantity, item.data) == (2, initial)


@pytest.mark.parametrize("replacement", [[2, 1], [True, 2], ["1", 2]])
def test_partial_save_rejects_json_array_or_type_change(monkeypatch, replacement):
    item = JsonMirror.objects.create(quantity=1, data={"items": [1, 2]})

    def change(self):
        self.data["items"] = replacement

    monkeypatch.setattr(JsonMirror, "clean", change)
    item.quantity = 2
    with pytest.raises(NovaValidationError, match="requires a full save"):
        item.save(update_fields=["quantity"])
    item.refresh_from_db()
    assert (item.quantity, item.data) == (1, {"items": [1, 2]})

"""Partial writes must not lose in-place changes or share values with the projected row."""

import json
from copy import copy
from decimal import Decimal

import pytest
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, models
from django.test.utils import CaptureQueriesContext, isolate_apps

from nova import NovaModel, TypedField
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


@pytest.mark.parametrize("include_quantity", [True, False])
def test_partial_upload_preserves_size_and_isolates_cleaned_names(monkeypatch, include_quantity):
    storage = InMemoryStorage()
    field = FileMirror._meta.get_field("data")
    monkeypatch.setattr(field, "storage", storage)
    monkeypatch.setattr(field, "upload_to", "docs")
    item = FileMirror.objects.create(quantity=1, data=SimpleUploadedFile("a.txt", b"a"))
    upload = SimpleUploadedFile("b.txt", b"ab")
    item.quantity = 2
    item.data = upload
    validated = []

    def check_size(value):
        # The new file has no storage path until Django runs pre_save().
        validated.append((value, value.name, value.size))

    monkeypatch.setitem(field.__dict__, "validators", [*field.validators, check_size])
    if include_quantity:
        item.save(update_fields=["quantity", "data"])
        assert storage.open("docs/2.txt").read() == b"ab"
        assert FileMirror.objects.get().data.name == "docs/2.txt"
    else:
        with pytest.raises(NovaValidationError, match="requires a full save"):
            item.save(update_fields=["data"])
        assert item.data.instance is item
        assert item.data.name == "2.txt"
        assert not storage.exists("docs/2.txt")
        assert FileMirror.objects.get().data.name == "docs/1.txt"

    # The draft and the projected row both run field validation. Every
    # in-place rename adds a validation pass on that same FieldFile.
    original = validated[0][0]
    projected = validated[2][0]
    expected = [(original, "b.txt", 2), (original, "2.txt", 2), (projected, "2.txt", 2)]
    if not include_quantity:
        expected.append((projected, "1.txt", 2))
    assert validated == expected
    assert validated[1][0] is original
    assert validated[-1][0] is projected
    assert projected is not original
    assert projected.instance is not item
    assert projected.file is upload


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


class WrappedJsonMirror(NovaModel):
    quantity = models.IntegerField()
    data = TypedField(models.JSONField(encoder=DjangoJSONEncoder))

    class Meta:
        app_label = "tests"


class JsonDefault(NovaModel):
    data = models.JSONField(
        db_default=models.Value({"saved": True}, output_field=models.JSONField())
    )

    class Meta:
        app_label = "tests"


def test_partial_save_checks_json_default_after_database_resolution():
    item = JsonDefault.objects.create(data={"saved": False})
    item.data = JsonDefault().data
    item.save(update_fields=["data"])
    assert item.data == {"saved": True}
    assert JsonDefault.objects.get(pk=item.pk).data == item.data


@pytest.mark.parametrize("model", [JsonMirror, WrappedJsonMirror])
@pytest.mark.parametrize("write", ["insert", "full", "deferred", "clean"])
def test_save_rejects_ambiguous_nested_json_before_sql(monkeypatch, model, write):
    item = model(quantity=1, data={"saved": True})
    if write != "insert":
        item.save()
    if write == "deferred":
        item = model.objects.only("data").get(pk=item.pk)

    payload = {"items": [{1: "PRIVATE", "1": "new"}]}
    if model is WrappedJsonMirror:
        payload["amount"] = Decimal("1.25")  # Requires the configured DjangoJSONEncoder.
    if write == "clean":
        monkeypatch.setattr(model, "clean", lambda self: setattr(self, "data", payload))
    else:
        item.data = payload

    with (
        CaptureQueriesContext(connection) as queries,
        pytest.raises(NovaValidationError, match="duplicate JSON") as exc,
    ):
        item.save()

    assert "PRIVATE" not in str(exc.value)
    assert not any(q["sql"].startswith(("INSERT ", "UPDATE ")) for q in queries)
    if write == "insert":
        assert not model.objects.exists()
    else:
        assert model.objects.get(pk=item.pk).data == {"saved": True}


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


@pytest.mark.parametrize("fields", [["quantity"], ["data"], ["quantity", "data"]])
@pytest.mark.parametrize(("key", "encoded_key"), [(1, "1"), (True, "true"), (None, "null")])
def test_partial_save_refuses_ambiguous_json_keys(monkeypatch, fields, key, encoded_key):
    initial = {"items": [{encoded_key: 0}]}
    item = JsonMirror.objects.create(quantity=1, data=initial)

    def collide(self):
        self.data = {"items": [{key: "PRIVATE", encoded_key: 0}]}

    monkeypatch.setattr(JsonMirror, "clean", collide)
    item.quantity = 2
    with (
        CaptureQueriesContext(connection) as queries,
        pytest.raises(NovaValidationError, match="duplicate JSON") as exc,
    ):
        item.save(update_fields=fields)
    assert "PRIVATE" not in str(exc.value)
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    item.refresh_from_db()
    assert (item.quantity, item.data) == (1, initial)


def test_partial_save_rejects_duplicate_keys_before_deep_copy_can_collapse_them():
    item = JsonMirror.objects.create(quantity=1, data={"saved": True})
    payload = {1: "old", "1": "new"}
    for _ in range(525):
        payload = [payload]
    item.data = payload
    with pytest.raises(NovaValidationError, match="duplicate JSON"):
        item.save(update_fields=["data"])
    item.refresh_from_db()
    assert item.data == {"saved": True}


class ExactEncoder(json.JSONEncoder):
    def encode(self, obj):
        if isinstance(obj, Decimal):
            return format(obj, "f")
        return super().encode(obj)


class ExactDecoder(json.JSONDecoder):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, parse_float=Decimal, **kwargs)


class ExactAmount(NovaModel):
    version = models.IntegerField()
    amount = models.JSONField(encoder=ExactEncoder, decoder=ExactDecoder)

    class Meta:
        app_label = "tests"


def check_exact_amount(model, monkeypatch, *, array):
    first = Decimal("1.00000000000000001")
    second = Decimal("1.00000000000000002")

    def clean(self):
        value = first if self.version == 1 else second
        self.amount = [value] if array else value

    monkeypatch.setattr(model, "clean", clean)
    initial = [first] if array else first
    item = model.objects.create(version=1, amount=initial)
    stored = model.objects.values_list("version", "amount")
    assert stored.get() == (1, initial)
    item.version = 2
    with CaptureQueriesContext(connection) as queries, pytest.raises(NovaValidationError):
        item.save(update_fields=["version"])
    assert not any(q["sql"].startswith("UPDATE ") for q in queries)
    assert stored.get() == (1, initial)
    item.save(update_fields=["version", "amount"])
    assert stored.get() == (2, [second] if array else second)


def test_partial_save_preserves_exact_numbers(monkeypatch):
    check_exact_amount(ExactAmount, monkeypatch, array=False)


if connection.vendor == "postgresql":
    from django.contrib.postgres.fields import ArrayField

    class EventMirror(NovaModel):
        version = models.IntegerField()
        events = ArrayField(models.JSONField())
        matrix = ArrayField(ArrayField(models.JSONField(encoder=DjangoJSONEncoder)))

        class Meta:
            app_label = "tests"

    @pytest.mark.parametrize("nested", [False, True])
    def test_partial_save_checks_json_types_in_postgres_arrays(monkeypatch, nested):
        def clean(self):
            event = self.matrix[0][0] if nested else self.events[0]
            event["ok"] = 1 if self.version == 1 else True

        monkeypatch.setattr(EventMirror, "clean", clean)
        item = EventMirror.objects.create(version=1, events=[{"ok": 1}], matrix=[[{"ok": 1}]])
        # Python equality would also accept 1 for True. Check the stored JSON type.
        key = "matrix__0__0__ok" if nested else "events__0__ok"
        kind = models.Func(key, function="jsonb_typeof", output_field=models.CharField())
        stored = EventMirror.objects.values_list("version", kind)

        item.version = 2
        with pytest.raises(NovaValidationError, match="requires a full save"):
            item.save(update_fields=["version"])
        assert stored.get() == (1, "number")

        item.save()
        assert stored.get() == (2, "boolean")

    def test_nested_array_accepts_equivalent_encoded_json(monkeypatch):
        item = EventMirror.objects.create(
            version=1, events=[{"ok": True}], matrix=[[{"x": 2, "amount": "1.25"}]]
        )

        def clean(self):
            self.matrix[0][0] = {"amount": Decimal("1.25"), "x": 2}

        monkeypatch.setattr(EventMirror, "clean", clean)
        item.version = 2
        item.save(update_fields=["version"])
        item.refresh_from_db()
        assert item.version == 2
        assert item.matrix == [[{"x": 2, "amount": "1.25"}]]

    class ExactArray(NovaModel):
        version = models.IntegerField()
        amount = ArrayField(models.JSONField(encoder=ExactEncoder, decoder=ExactDecoder))

        class Meta:
            app_label = "tests"

    def test_partial_save_preserves_exact_array_numbers(monkeypatch):
        check_exact_amount(ExactArray, monkeypatch, array=True)

    class EventList(ArrayField):
        """A subclass inherits the array storage format and a new internal type name."""

    class EventBatch(NovaModel):
        version = models.IntegerField()
        events = EventList(models.JSONField())

        class Meta:
            app_label = "tests"

        def clean(self):
            self.events[0]["ok"] = 1 if self.version == 1 else True

    def test_partial_save_preserves_json_types_in_array_subclass():
        item = EventBatch.objects.create(version=1, events=[{"ok": 1}])
        kind = models.Func(
            "events__0__ok", function="jsonb_typeof", output_field=models.CharField()
        )
        stored = EventBatch.objects.values_list("version", kind)

        item.version = 2
        with pytest.raises(NovaValidationError):
            item.save(update_fields=["version"])
        assert stored.get() == (1, "number")
        item.save(update_fields=["version", "events"])
        assert stored.get() == (2, "boolean")

    class WrappedArray(NovaModel):
        version = models.IntegerField()
        events = TypedField(ArrayField(models.JSONField()))

        class Meta:
            app_label = "tests"

    class WrappedElement(NovaModel):
        version = models.IntegerField()
        events = ArrayField(TypedField(models.JSONField()))

        class Meta:
            app_label = "tests"

    @pytest.mark.parametrize("model", [WrappedArray, WrappedElement])
    def test_array_and_json_wrappers_round_trip(model):
        initial = [{"ok": 1}, '{"ok": 1}', [1, False]]
        item = model.objects.create(version=1, events=initial)
        item.refresh_from_db()
        assert item.events == initial
        item.version = 2
        item.save(update_fields=["version"])
        item.save(update_fields=["events"])
        table = connection.ops.quote_name(model._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT version, jsonb_typeof(events[1]), jsonb_typeof(events[2]), "
                f"jsonb_typeof(events[3]) FROM {table}"
            )
            assert cursor.fetchone() == (2, "object", "string", "array")
        assert model.objects.values_list("events", flat=True).get() == initial

    @pytest.mark.parametrize("model", [WrappedArray, WrappedElement])
    def test_array_and_json_wrappers_reject_partial_type_change(model, monkeypatch):
        item = model.objects.create(version=1, events=[{"ok": 1}])
        monkeypatch.setattr(model, "clean", EventBatch.clean)
        item.version = 2
        with pytest.raises(NovaValidationError):
            item.save(update_fields=["version"])
        assert model.objects.get().version == 1
        item.save(update_fields=["version", "events"])
        assert model.objects.get().events[0]["ok"] is True


def test_deep_copy_uses_both_field_codecs(monkeypatch):
    class AmountDecoder(json.JSONDecoder):
        def __init__(self, *args, **kwargs):
            def convert(obj):
                return {"amount": Decimal(obj["amount"])}

            super().__init__(*args, object_hook=convert, **kwargs)

    field = JsonMirror._meta.get_field("data")
    monkeypatch.setattr(field, "encoder", DjangoJSONEncoder)
    monkeypatch.setattr(field, "decoder", AmountDecoder)
    payload = {"amount": Decimal("1.25")}
    for _ in range(525):
        payload = [payload]

    item = JsonMirror.objects.create(quantity=1, data=payload)
    observed = []

    def check_amount(self):
        value = self.data
        while isinstance(value, list):
            (value,) = value
        observed.append(value["amount"])

    monkeypatch.setattr(JsonMirror, "clean", check_amount)
    item.save(update_fields=["data"])
    assert observed == [Decimal("1.25"), Decimal("1.25")]


@isolate_apps()
def test_nested_array_snapshot_preserves_types_and_order_without_database():
    from django.contrib.postgres.fields import ArrayField

    class Matrix(NovaModel):
        values = TypedField(ArrayField(ArrayField(TypedField(models.JSONField()))))

        class Meta:
            app_label = "tests"

    item = Matrix(values=[[{"ok": 1, "key": "x"}, "second"]])
    before = item._partial_update_values()
    item.values = (({"key": "x", "ok": 1}, "second"),)
    assert item._partial_update_values() == before
    item.values[0][0]["ok"] = True
    assert item._partial_update_values() != before
    item.values = [["second", {"ok": 1, "key": "x"}]]
    assert item._partial_update_values() != before

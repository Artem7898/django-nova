"""Real serializer/ORM contracts, shared by SQLite and PostgreSQL runs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import uuid4

import pytest

pytest.importorskip("rest_framework", reason="DRF integration requires the drf extra")

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, models
from django.db.utils import ConnectionHandler
from django.test import override_settings
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.settings import api_settings
from rest_framework.test import APIRequestFactory
from rest_framework.viewsets import ModelViewSet

from nova import NovaConfig, NovaModel
from nova.core.exceptions import NovaValidationError
from nova.ecosystem.drf import to_drf_serializer


class InvoiceSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3)
    amount: Decimal = Field(gt=0)
    currency: Literal["USD", "EUR"]
    lower: int
    upper: int
    note: str | None = None
    metadata: dict[str, int] = Field(default_factory=dict)
    status: Literal["draft", "paid"] = "draft"
    created_at: datetime | None = None
    internal_code: str = "server"

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.lower > self.upper:
            raise ValueError("lower must not exceed upper")
        return self


class DrfInvoice(NovaModel):
    title = models.CharField(max_length=80, unique=True)
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    currency = models.CharField(max_length=3, default="USD")
    lower = models.IntegerField(default=1)
    upper = models.IntegerField(default=10)
    note = models.CharField(max_length=100, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=10, choices=[("draft", "Draft"), ("paid", "Paid")], default="draft"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    internal_code = models.CharField(max_length=20, default="server", editable=False)
    secret_note = models.TextField(default="private", blank=True)

    _nova_config = NovaConfig(pydantic_schema=InvoiceSchema)

    class Meta:
        app_label = "tests"

    def clean(self):
        if self.title == "blocked by Django":
            raise DjangoValidationError({"title": "Django clean rejected this title"})


class ProjectedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(exclude=True)
    amount: int


class DrfProjectedRecord(NovaModel):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    code = models.CharField(max_length=30)
    amount = models.IntegerField()
    _nova_config = NovaConfig(pydantic_schema=ProjectedInput)

    class Meta:
        app_label = "tests"


class OwnerSchema(BaseModel):
    id: int | None = None
    name: str


class DrfOwner(NovaModel):
    name = models.CharField(max_length=80, unique=True)
    _nova_config = NovaConfig(pydantic_schema=OwnerSchema)

    class Meta:
        app_label = "tests"


class LinkedSchema(BaseModel):
    title: str
    owner: int


class DrfLinkedRecord(NovaModel):
    title = models.CharField(max_length=80)
    owner = models.ForeignKey(DrfOwner, on_delete=models.CASCADE, related_name="linked")
    _nova_config = NovaConfig(pydantic_schema=LinkedSchema)

    class Meta:
        app_label = "tests"


class LinkedNameSchema(BaseModel):
    title: str
    owner: str


class DrfLinkedByNameRecord(NovaModel):
    title = models.CharField(max_length=80)
    owner = models.ForeignKey(DrfOwner, to_field="name", on_delete=models.CASCADE)
    _nova_config = NovaConfig(pydantic_schema=LinkedNameSchema)

    class Meta:
        app_label = "tests"


class NestedSchema(BaseModel):
    title: str
    owner: OwnerSchema | None = None


class DrfNestedRecord(NovaModel):
    title = models.CharField(max_length=80)
    owner = models.ForeignKey(
        DrfOwner, on_delete=models.SET_NULL, null=True, blank=True, related_name="nested"
    )
    _nova_config = NovaConfig(pydantic_schema=NestedSchema)

    class Meta:
        app_label = "tests"


class FileSchema(BaseModel):
    label: str
    file: str


class DrfFileRecord(NovaModel):
    label = models.CharField(max_length=80)
    file = models.FileField(storage=InMemoryStorage(), upload_to="drf-contracts/")
    _nova_config = NovaConfig(pydantic_schema=FileSchema)

    class Meta:
        app_label = "tests"


pytestmark = pytest.mark.django_db


@pytest.fixture
def replace_default(monkeypatch):
    """Remove cached temporary factories before monkeypatch restores the original."""
    fields = []

    def replace(field, value):
        fields.append(field)
        monkeypatch.setattr(field, "default", value)
        monkeypatch.delitem(field.__dict__, "_get_default", raising=False)

    yield replace
    # If the field was cold, delitem() had no earlier value to restore.
    for field in fields:
        field.__dict__.pop("_get_default", None)


@pytest.fixture
def serializer_cls():
    return to_drf_serializer(DrfInvoice)


@pytest.fixture
def payload():
    return {
        "title": "Valid invoice",
        "amount": "12.50",
        "currency": "USD",
        "lower": 1,
        "upper": 10,
    }


@pytest.fixture
def invoice(payload):
    return DrfInvoice.objects.create(**payload)


def assert_unchanged(instance, before):
    instance.refresh_from_db()
    assert DrfInvoice.objects.filter(pk=instance.pk).values().get() == before
    assert DrfInvoice.objects.count() == 1


def test_create_validates_without_writes_then_persists(serializer_cls, payload):
    serializer = serializer_cls(data=payload)
    assert serializer.is_valid(), serializer.errors
    assert DrfInvoice.objects.count() == 0
    assert isinstance(serializer.validated_data["amount"], Decimal)
    result = serializer.save()
    result.refresh_from_db()
    assert result.amount == Decimal("12.50")
    assert result.title == payload["title"]
    assert serializer.data["id"] == result.pk
    assert serializer.data["amount"] == "12.50"
    assert DrfInvoice.objects.count() == 1


def test_uuid_default_is_retained_only_for_persistence():
    serializer = to_drf_serializer(DrfProjectedRecord)(data={"code": "server", "amount": 1})
    assert serializer.is_valid(), serializer.errors
    generated = serializer.validated_data["id"]
    assert generated is not None
    assert serializer.save().pk == generated


def test_patch_uses_required_input_excluded_from_schema_dump():
    row = DrfProjectedRecord.objects.create(code="old", amount=1)
    assert row.to_pydantic().model_dump() == {"amount": 1}
    serializer = to_drf_serializer(DrfProjectedRecord)(row, data={"amount": 2}, partial=True)
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == {"amount": 2}
    serializer.save()
    row.refresh_from_db()
    assert (row.code, row.amount) == ("old", 2)


def test_validation_alias_does_not_rename_drf_or_django_fields(monkeypatch):
    class AliasedInput(ProjectedInput):
        code: str = Field(alias="reference", exclude=True)

    monkeypatch.setattr(DrfProjectedRecord._nova_config, "pydantic_schema", AliasedInput)
    serializer_cls = to_drf_serializer(DrfProjectedRecord)
    create = serializer_cls(data={"code": "old", "amount": 1})
    assert create.is_valid(), create.errors
    row = create.save()
    patch = serializer_cls(row, data={"amount": 2}, partial=True)
    assert patch.is_valid(), patch.errors
    patch.save()
    row.refresh_from_db()
    assert row.to_pydantic().code == "old"
    assert row.amount == 2


def test_create_applies_django_defaults_before_pydantic_validation(serializer_cls):
    serializer = serializer_cls(data={"title": "Defaults", "amount": "5.00"})
    assert serializer.is_valid(), serializer.errors
    result = serializer.save()
    result.refresh_from_db()
    assert (result.currency, result.lower, result.upper) == ("USD", 1, 10)
    assert result.metadata == {}
    assert result.status == "draft"


def test_callable_default_is_evaluated_once_and_reused_on_save(replace_default, serializer_cls):
    calls = []

    def next_value():
        calls.append(len(calls) + 1)
        return calls[-1]

    field = DrfInvoice._meta.get_field("lower")
    replace_default(field, next_value)
    serializer = serializer_cls(data={"title": "Factory", "amount": "5.00"})
    assert calls == []
    assert serializer.is_valid(), serializer.errors
    assert serializer.is_valid()
    result = serializer.save()
    result.refresh_from_db()
    assert calls == [1]
    assert result.lower == 1


def test_invalid_django_default_is_rejected_before_save(replace_default, serializer_cls):
    field = DrfInvoice._meta.get_field("currency")
    replace_default(field, "GBP")
    serializer = serializer_cls(data={"title": "Bad default", "amount": "5"})
    assert not serializer.is_valid()
    assert "currency" in serializer.errors
    assert DrfInvoice.objects.count() == 0


@pytest.mark.parametrize("partial", [False, True])
def test_updates_do_not_evaluate_or_reset_omitted_defaults(
    replace_default, serializer_cls, invoice, payload, partial
):
    def unexpected_default():
        raise AssertionError("An update must not evaluate a creation default")

    field = DrfInvoice._meta.get_field("lower")
    replace_default(field, unexpected_default)
    data = {"upper": 20} if partial else {**payload, "upper": 20}
    data.pop("lower", None)
    serializer = serializer_cls(invoice, data=data, partial=partial)
    assert serializer.is_valid(), serializer.errors
    assert "lower" not in serializer.validated_data
    serializer.save()
    invoice.refresh_from_db()
    assert invoice.lower == 1


def test_full_update_persists_supplied_fields(serializer_cls, invoice, payload):
    serializer = serializer_cls(invoice, data={**payload, "title": "Updated", "amount": "22"})
    assert serializer.is_valid(), serializer.errors
    result = serializer.save()
    assert result is invoice
    result.refresh_from_db()
    assert result.title == "Updated"
    assert result.amount == Decimal("22.00")
    assert DrfInvoice.objects.count() == 1


def test_partial_update_uses_current_state_and_preserves_omitted_fields(serializer_cls, invoice):
    serializer = serializer_cls(invoice, data={"upper": 20}, partial=True)
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == {"upper": 20}
    result = serializer.save()
    result.refresh_from_db()
    assert result.upper == 20
    assert result.lower == 1
    assert result.amount == Decimal("12.50")
    assert result.currency == "USD"


def test_empty_partial_update_keeps_state(serializer_cls, invoice):
    before = DrfInvoice.objects.values().get(pk=invoice.pk)
    serializer = serializer_cls(invoice, data={}, partial=True)
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == {}
    serializer.save()
    assert_unchanged(invoice, before)


@pytest.mark.parametrize("partial", [False, True])
def test_cross_field_error_does_not_mutate_instance_or_database(
    serializer_cls, invoice, payload, partial
):
    before = DrfInvoice.objects.values().get(pk=invoice.pk)
    data = {"lower": 20} if partial else {**payload, "lower": 20}
    serializer = serializer_cls(invoice, data=data, partial=partial)
    assert not serializer.is_valid()
    with pytest.raises(ValidationError, match="lower must not exceed upper"):
        InvoiceSchema.model_validate({**invoice.to_dict(), **data})
    assert serializer.errors == {"non_field_errors": ["Invalid value (value_error)."]}
    assert serializer.errors["non_field_errors"][0].code == "value_error"
    assert invoice.lower == 1
    assert_unchanged(invoice, before)


def test_custom_non_field_errors_key_is_respected(serializer_cls, payload):
    with override_settings(REST_FRAMEWORK={"NON_FIELD_ERRORS_KEY": "detail"}):
        serializer = serializer_cls(data={**payload, "lower": 20})
        assert not serializer.is_valid()
        assert set(serializer.errors) == {"detail"}
    assert DrfInvoice.objects.count() == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "x"),
        ("title", "x" * 81),
        ("title", ""),
        ("title", None),
        ("amount", "0"),
        ("amount", "-1"),
        ("amount", "not-a-decimal"),
        ("amount", "1.234"),
        ("status", "unknown"),
        ("currency", "GBP"),
        ("metadata", {"count": "not-an-int"}),
    ],
)
def test_invalid_create_returns_field_errors_without_persistence(
    serializer_cls, payload, field, value
):
    serializer = serializer_cls(data={**payload, field: value})
    with pytest.raises(DRFValidationError):
        serializer.is_valid(raise_exception=True)
    assert field in serializer.errors
    assert DrfInvoice.objects.count() == 0


@pytest.mark.parametrize("partial", [False, True])
def test_partial_flag_does_not_make_invalid_values_acceptable(
    serializer_cls, invoice, payload, partial
):
    before = DrfInvoice.objects.values().get(pk=invoice.pk)
    data = {"amount": "-1"} if partial else {**payload, "amount": "-1"}
    serializer = serializer_cls(invoice, data=data, partial=partial)
    assert not serializer.is_valid()
    assert "amount" in serializer.errors
    assert_unchanged(invoice, before)


def test_full_update_still_requires_required_transport_fields(serializer_cls, invoice):
    serializer = serializer_cls(invoice, data={"upper": 20})
    assert not serializer.is_valid()
    assert {"title", "amount"} <= serializer.errors.keys()


@pytest.mark.parametrize("value", [None, ""])
def test_nullable_and_blank_field_roundtrips(serializer_cls, invoice, value):
    serializer = serializer_cls(invoice, data={"note": value}, partial=True)
    assert serializer.is_valid(), serializer.errors
    serializer.save()
    invoice.refresh_from_db()
    assert invoice.note == value


def test_json_roundtrip_and_representation_exclude_persistence_only_fields(serializer_cls, payload):
    serializer = serializer_cls(data={**payload, "metadata": {"count": 7}, "secret_note": "attack"})
    assert serializer.is_valid(), serializer.errors
    result = serializer.save()
    result.refresh_from_db()
    assert result.metadata == {"count": 7}
    assert result.secret_note == "private"
    assert "secret_note" not in serializer.data
    assert "secret_note" not in serializer.validated_data


def test_read_only_fields_ignore_client_values(serializer_cls, invoice):
    created_at = invoice.created_at
    pk = invoice.pk
    serializer = serializer_cls(
        invoice,
        data={"id": pk + 100, "internal_code": "client", "created_at": "1990-01-01T00:00:00Z"},
        partial=True,
    )
    assert all(serializer.fields[name].read_only for name in ("id", "created_at", "internal_code"))
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data == {}
    serializer.save()
    invoice.refresh_from_db()
    assert invoice.pk == pk
    assert invoice.internal_code == "server"
    assert invoice.created_at == created_at


def test_unique_field_rejects_duplicate_and_accepts_same_instance(serializer_cls, invoice, payload):
    duplicate = serializer_cls(data=payload)
    assert not duplicate.is_valid()
    assert "title" in duplicate.errors
    current = serializer_cls(invoice, data={"title": invoice.title}, partial=True)
    assert current.is_valid(), current.errors
    current.save()
    assert DrfInvoice.objects.count() == 1


def test_patch_can_repair_invalid_persisted_state(serializer_cls, invoice):
    # QuerySet.update deliberately bypasses the authoritative save validation.
    DrfInvoice.objects.filter(pk=invoice.pk).update(amount=-1)
    invoice.refresh_from_db()
    serializer = serializer_cls(invoice, data={"amount": "4.00"}, partial=True)
    assert serializer.is_valid(), serializer.errors
    serializer.save()
    invoice.refresh_from_db()
    assert invoice.amount == Decimal("4.00")


@pytest.mark.parametrize("operation", ["create", "update"])
def test_model_clean_remains_authoritative_without_database_changes(
    serializer_cls, payload, operation
):
    instance = DrfInvoice.objects.create(**payload) if operation == "update" else None
    before = list(DrfInvoice.objects.values())
    serializer = serializer_cls(instance, data={**payload, "title": "blocked by Django"})
    assert serializer.is_valid(), serializer.errors
    with pytest.raises(NovaValidationError, match="Django model validation failed"):
        serializer.save()
    assert list(DrfInvoice.objects.values()) == before


@pytest.mark.parametrize("operation", ["create", "update"])
def test_save_kwargs_cannot_bypass_orm_validation(serializer_cls, payload, operation):
    instance = DrfInvoice.objects.create(**payload) if operation == "update" else None
    before = list(DrfInvoice.objects.values())
    serializer = serializer_cls(instance, data=payload)
    assert serializer.is_valid(), serializer.errors
    with pytest.raises(NovaValidationError):
        serializer.save(amount=Decimal("-1"))
    assert list(DrfInvoice.objects.values()) == before


@pytest.mark.parametrize("as_dict", [True, False])
def test_many_validates_all_items_before_saving(serializer_cls, payload, as_dict):
    serializer = serializer_cls(
        data=[payload, {**payload, "title": "Invalid item", "amount": "-1"}], many=True
    )
    with override_settings(REST_FRAMEWORK={"LIST_SERIALIZER_ERRORS_AS_DICT": as_dict}):
        # DRF before 3.18 only supports position-aligned lists.
        supports_dict = hasattr(api_settings, "LIST_SERIALIZER_ERRORS_AS_DICT")
        if supports_dict and not as_dict:
            with pytest.warns(
                (PendingDeprecationWarning, DeprecationWarning),
                match="LIST_SERIALIZER_ERRORS_AS_DICT",
            ):
                assert not serializer.is_valid()
        else:
            assert not serializer.is_valid()

        if supports_dict and as_dict:
            assert isinstance(serializer.errors, dict)
            assert set(serializer.errors) == {1}
        else:
            assert isinstance(serializer.errors, list)
            assert len(serializer.errors) == 2
            assert serializer.errors[0] == {}
        assert "amount" in serializer.errors[1]
    assert DrfInvoice.objects.count() == 0


def test_many_create_and_serialize(serializer_cls, payload):
    serializer = serializer_cls(data=[payload, {**payload, "title": "Second item"}], many=True)
    assert serializer.is_valid(), serializer.errors
    records = serializer.save()
    assert len(records) == DrfInvoice.objects.count() == 2
    assert [row["title"] for row in serializer_cls(records, many=True).data] == [
        "Valid invoice",
        "Second item",
    ]


@pytest.mark.parametrize(
    "model", [DrfLinkedRecord, DrfNestedRecord], ids=["pk-schema", "nested-schema"]
)
def test_foreign_key_create_and_partial_update_keep_django_objects_for_save(model):
    first = DrfOwner.objects.create(name="First")
    second = DrfOwner.objects.create(name="Second")
    serializer_cls = to_drf_serializer(model)
    serializer = serializer_cls(data={"title": "Related", "owner": first.pk})
    assert serializer.is_valid(), serializer.errors
    assert isinstance(serializer.validated_data["owner"], DrfOwner)
    result = serializer.save()
    result.refresh_from_db()
    assert result.owner_id == first.pk
    update = serializer_cls(result, data={"owner": second.pk}, partial=True)
    assert update.is_valid(), update.errors
    update.save()
    result.refresh_from_db()
    assert result.owner_id == second.pk
    assert update.data["owner"] == second.pk
    assert DrfOwner.objects.count() == 2


def test_nullable_foreign_key_can_be_cleared():
    owner = DrfOwner.objects.create(name="Owner")
    record = DrfNestedRecord.objects.create(title="Related", owner=owner)
    serializer = to_drf_serializer(DrfNestedRecord)(record, data={"owner": None}, partial=True)
    assert serializer.is_valid(), serializer.errors
    serializer.save()
    record.refresh_from_db()
    assert record.owner_id is None


def test_invalid_foreign_key_does_not_create_record():
    serializer = to_drf_serializer(DrfLinkedRecord)(data={"title": "Related", "owner": 99999})
    assert not serializer.is_valid()
    assert "owner" in serializer.errors
    assert DrfLinkedRecord.objects.count() == 0


def test_foreign_key_to_field_validates_the_referenced_value():
    owner = DrfOwner.objects.create(name="external-key")
    serializer = to_drf_serializer(DrfLinkedByNameRecord)(
        data={"title": "Natural key", "owner": owner.name}
    )
    assert serializer.is_valid(), serializer.errors
    assert isinstance(serializer.validated_data["owner"], DrfOwner)
    record = serializer.save()
    record.refresh_from_db()
    assert record.owner_id == "external-key"
    assert record.owner.pk == owner.pk


@pytest.mark.parametrize("model", [DrfNestedRecord, DrfLinkedByNameRecord])
@pytest.mark.parametrize("action", ["to_pydantic", "insert", "update", "patch"])
def test_copied_owner_cannot_validate_a_different_stored_key(
    monkeypatch, model, action, django_assert_num_queries
):
    class OwnerInput(BaseModel):
        pk: Literal[7]

    class Input(BaseModel):
        title: str
        owner: OwnerInput

    monkeypatch.setattr(model._nova_config, "pydantic_schema", Input)
    owner = DrfOwner.objects.create(pk=42, name="Original")
    row = model(title="Before", owner=owner)
    key = row.owner_id
    if action in {"update", "patch"}:
        model.objects.bulk_create([row])

    # Django copies the related row but retains the original key on the record.
    owner.pk = 7
    owner.name = "Copy"
    owner.save(force_insert=True)
    assert row.owner_id == key and row.owner.pk == 7

    with django_assert_num_queries(0):
        if action == "patch":
            serializer = to_drf_serializer(model)(row, data={"title": "After"}, partial=True)
            assert not serializer.is_valid()
        else:
            row.title = "After"
            with pytest.raises(NovaValidationError):
                if action == "to_pydantic":
                    row.to_pydantic()
                else:
                    row.save()

    expected = [("Before", key)] if action in {"update", "patch"} else []
    assert list(model.objects.values_list("title", "owner_id")) == expected
    with django_assert_num_queries(0):
        row.owner = owner
        assert row.to_pydantic().owner.pk == 7


def test_nested_validation_keeps_an_unsaved_owner_and_accepts_equivalent_keys(
    django_assert_num_queries,
):
    owner = DrfOwner(name="Original")
    row = DrfNestedRecord(title="New", owner=owner)
    assert row.to_pydantic().owner.name == "Original"
    owner.save()
    assert row.owner_id is None
    assert row.to_pydantic().owner.id == owner.pk
    by_string = DrfNestedRecord(title="New", owner_id=str(owner.pk))
    with django_assert_num_queries(1):
        assert by_string.to_pydantic().owner.id == owner.pk


def test_primary_key_already_declared_by_schema_is_not_duplicated():
    serializer_cls = to_drf_serializer(DrfOwner)
    assert serializer_cls.Meta.fields == ["id", "name"]
    serializer = serializer_cls(data={"id": 12345, "name": "Owner"})
    assert serializer.fields["id"].read_only
    assert serializer.is_valid(), serializer.errors
    result = serializer.save()
    assert result.pk != 12345
    assert serializer.data == {"id": result.pk, "name": "Owner"}


def test_uploaded_file_is_validated_by_name_and_saved_as_file():
    upload = SimpleUploadedFile("payload.txt", b"x" * 4096, content_type="text/plain")
    serializer = to_drf_serializer(DrfFileRecord)(data={"label": "File", "file": upload})
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["file"] is upload
    record = serializer.save()
    try:
        record.refresh_from_db()
        assert record.file.name.endswith("payload.txt")
        assert record.file.size == 4096
        with record.file.open("rb") as stored:
            assert stored.read() == b"x" * 4096
        update = to_drf_serializer(DrfFileRecord)(record, data={"label": "Updated"}, partial=True)
        assert update.is_valid(), update.errors
        update.save()
        record.refresh_from_db()
        assert record.label == "Updated"
        assert record.file.size == 4096
    finally:
        record.file.delete(save=False)


def test_viewset_create_and_patch_use_the_generated_serializer(serializer_cls):
    class InvoiceViewSet(ModelViewSet):
        queryset = DrfInvoice.objects.all()
        serializer_class = serializer_cls

    factory = APIRequestFactory()
    created = InvoiceViewSet.as_view({"post": "create"})(
        factory.post("/invoices/", {"title": "API invoice", "amount": "3.25"}, format="json")
    )
    assert created.status_code == 201, created.data
    created.render()
    pk = created.data["id"]
    updated = InvoiceViewSet.as_view({"patch": "partial_update"})(
        factory.patch(f"/invoices/{pk}/", {"upper": 30}, format="json"), pk=pk
    )
    assert updated.status_code == 200, updated.data
    record = DrfInvoice.objects.get(pk=pk)
    assert record.upper == 30
    assert record.lower == 1
    assert record.amount == Decimal("3.25")


def test_viewset_returns_400_for_invalid_patch_without_persistence(serializer_cls, invoice):
    class InvoiceViewSet(ModelViewSet):
        queryset = DrfInvoice.objects.all()
        serializer_class = serializer_cls

    before = DrfInvoice.objects.values().get(pk=invoice.pk)
    request = APIRequestFactory().patch("/invoices/", {"lower": 100}, format="json")
    response = InvoiceViewSet.as_view({"patch": "partial_update"})(request, pk=invoice.pk)
    assert response.status_code == 400
    assert "non_field_errors" in response.data
    assert_unchanged(invoice, before)


@pytest.mark.parametrize("create", [False, True])
def test_nested_alias_validates_stored_and_supplied_drf_references(monkeypatch, create):
    class AliasOwner(BaseModel):
        name: str = Field(validation_alias="by")

    class AliasRecord(BaseModel):
        title: str
        owner: AliasOwner | None

    person = DrfOwner.objects.create(name="Ada")
    existing = None if create else DrfNestedRecord.objects.create(title="First", owner=person)
    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", AliasRecord)
    serializer = to_drf_serializer(DrfNestedRecord)
    if create:
        request = serializer(data={"title": "Article", "owner": person.pk})
    else:
        request = serializer(existing, data={"title": "Article"}, partial=True)
    assert request.is_valid(), request.errors
    if create:
        assert request.validated_data["owner"] == person
    else:
        assert request.validated_data == {"title": "Article"}
    row = request.save()
    row.refresh_from_db()
    assert (row.title, row.owner_id) == ("Article", person.pk)
    assert row.to_pydantic().owner.name == "Ada"


class AmountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: int = Field(validation_alias="value", ge=0)


class AmountInvoice(InvoiceSchema):
    metadata: AmountInput


@pytest.mark.parametrize("metadata", [{"value": -1, "amount": 20}, {"amount": 20}])
def test_json_aliases_cannot_hide_invalid_keys_during_save(monkeypatch, payload, metadata):
    monkeypatch.setattr(DrfInvoice._nova_config, "pydantic_schema", AmountInvoice)
    data = {**payload, "metadata": metadata}
    with pytest.raises(ValidationError):
        AmountInvoice.model_validate(data)
    with pytest.raises(NovaValidationError):
        DrfInvoice.objects.create(**data)
    assert not DrfInvoice.objects.exists()


def test_json_aliases_do_not_overwrite_drf_input(monkeypatch, payload):
    monkeypatch.setattr(DrfInvoice._nova_config, "pydantic_schema", AmountInvoice)
    serializer = to_drf_serializer(DrfInvoice)
    request = serializer(data={**payload, "metadata": {"value": -1, "amount": 20}})
    assert not request.is_valid()
    assert "metadata" in request.errors

    valid = serializer(data={**payload, "metadata": {"value": 20}})
    assert valid.is_valid(), valid.errors
    row = valid.save()
    row.refresh_from_db()
    assert row.metadata == {"value": 20}
    assert row.to_pydantic().metadata.amount == 20


def test_json_depth_is_independent_of_model_relation_depth(monkeypatch, payload):
    class Node(BaseModel):
        child: Node | None = None

    class NestedInvoice(InvoiceSchema):
        metadata: Node

    monkeypatch.setattr(DrfInvoice._nova_config, "pydantic_schema", NestedInvoice)
    metadata = {}
    for _ in range(40):
        metadata = {"child": metadata}

    request = to_drf_serializer(DrfInvoice)(data={**payload, "metadata": metadata})
    assert request.is_valid(), request.errors
    row = request.save()
    row.refresh_from_db()
    assert row.metadata == metadata
    assert row.to_pydantic().metadata == Node.model_validate(metadata)


def test_nested_alias_keeps_resolved_foreign_key_attributes(monkeypatch):
    class AllowedOwner(BaseModel):
        pk: Literal[7] | None = None
        name: str = Field(validation_alias="by")

    class RestrictedRecord(BaseModel):
        title: str
        owner: AllowedOwner

    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", RestrictedRecord)
    owner = DrfOwner.objects.create(pk=42, name="Reserved")
    request = to_drf_serializer(DrfNestedRecord)(data={"title": "Article", "owner": owner.pk})
    assert not request.is_valid()
    assert request.errors["owner"][0].code == "literal_error"


class RestrictedScalar(BaseModel):
    title: str
    owner: Literal[7] | None


class RestrictedMixed(BaseModel):
    title: str
    owner: Literal[7] | OwnerSchema | None


@pytest.mark.parametrize("schema", [RestrictedScalar, RestrictedMixed])
@pytest.mark.parametrize("action", ["insert", "update", "owner_id", "owner", "patch"])
def test_late_foreign_key_is_checked_before_writing(schema, action, monkeypatch):
    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", schema)
    row = DrfNestedRecord(title="Before")
    if action != "insert":
        row.save()

    owner = DrfOwner(name="Pending")
    row.owner = owner
    owner.pk = 42
    owner.save()
    assert row.owner_id is None and row.owner.pk == 42

    if action == "patch":
        serializer = to_drf_serializer(DrfNestedRecord)(row, data={"title": "After"}, partial=True)
        with pytest.raises(DRFValidationError):
            serializer.is_valid(raise_exception=True)
        assert "owner" in serializer.errors
        assert row.owner_id is None
    else:
        row.title = "After"
        fields = iter(["title", action]) if action in {"owner", "owner_id"} else None
        with pytest.raises(NovaValidationError):
            row.save(update_fields=fields)
    expected = [] if action == "insert" else [("Before", None)]
    assert list(DrfNestedRecord.objects.values_list("title", "owner_id")) == expected


def test_database_allocated_key_cannot_be_saved_as_null(monkeypatch):
    class OnlyNull(BaseModel):
        owner: None

    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", OnlyNull)
    owner = DrfOwner(name="New")
    row = DrfNestedRecord(title="Before", owner=owner)
    owner.save()
    assert row.owner_id is None and owner.pk is not None
    with pytest.raises(NovaValidationError):
        row.save()
    assert not DrfNestedRecord.objects.exists()


@pytest.mark.parametrize("initial", [None, 7])
def test_partial_title_omits_pending_key_and_patch_can_replace_it(initial, monkeypatch):
    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", RestrictedScalar)
    DrfOwner.objects.create(pk=7, name="Valid")
    row = DrfNestedRecord.objects.create(title="Before", owner_id=initial)
    owner = DrfOwner(name="Pending")
    row.owner = owner
    owner.pk = 42
    owner.save()
    row.title = "After"
    row.save(update_fields=["title"])
    assert DrfNestedRecord.objects.values_list("title", "owner_id").get() == ("After", initial)

    replacement = to_drf_serializer(DrfNestedRecord)(row, data={"owner": 7}, partial=True)
    assert replacement.is_valid(), replacement.errors
    replacement.save()
    assert DrfNestedRecord.objects.get().to_pydantic().owner == 7


@pytest.mark.parametrize("action", ["insert", "owner_id", "patch"])
def test_late_allowed_foreign_key_is_persisted(action, monkeypatch, django_assert_num_queries):
    monkeypatch.setattr(DrfNestedRecord._nova_config, "pydantic_schema", RestrictedMixed)
    row = DrfNestedRecord(title="Before")
    if action != "insert":
        row.save()
    owner = DrfOwner(name="Pending")
    row.owner = owner
    owner.pk = 7
    owner.save()
    assert row.owner_id is None
    if action == "patch":
        request = to_drf_serializer(DrfNestedRecord)(row, data={"title": "After"}, partial=True)
        with django_assert_num_queries(0):
            assert request.is_valid(), request.errors
        assert request.validated_data == {"title": "After"} and row.owner_id is None
        request.save()
    else:
        row.save(update_fields=["owner_id"] if action == "owner_id" else None)
    assert row.owner_id == DrfNestedRecord.objects.get().to_pydantic().owner == 7


def test_late_reference_to_non_primary_field_is_checked(monkeypatch):
    class NamedReference(BaseModel):
        title: str
        owner: Literal["new-name"]

    monkeypatch.setattr(DrfLinkedByNameRecord._nova_config, "pydantic_schema", NamedReference)
    owner = DrfOwner(name="")
    row = DrfLinkedByNameRecord(title="Before", owner=owner)
    owner.name = "new-name"
    owner.save()
    assert row.owner_id == ""
    row.save()
    assert DrfLinkedByNameRecord.objects.get().to_pydantic().owner == owner.name


def test_plain_dictionary_does_not_load_unselected_matching_key(
    monkeypatch, django_assert_num_queries
):
    class Identity(BaseModel):
        id: int

    class Reference(BaseModel):
        owner: Identity

    monkeypatch.setattr(DrfLinkedByNameRecord._nova_config, "pydantic_schema", Reference)
    owner = DrfOwner.objects.create(name="Ada")
    DrfLinkedByNameRecord.objects.create(title="Item", owner=owner)
    row = DrfLinkedByNameRecord.objects.select_related("owner").defer("owner__name").get()
    with django_assert_num_queries(0):
        assert row.to_dict() == {"owner": {"id": owner.pk}}
    assert "name" in row.owner.get_deferred_fields()


@pytest.mark.parametrize(
    ("model", "key"),
    [(DrfLinkedRecord, 912), (DrfLinkedByNameRecord, "new")],
)
def test_fk_fields_resolve_on_destination_and_keep_filters(model, key, django_assert_num_queries):
    alias = "nova_drf_fk"
    other = ConnectionHandler(
        {"default": {}, alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )[alias]
    connections[alias] = other
    try:
        with other.schema_editor() as editor:
            editor.create_model(DrfOwner)
            editor.create_model(model)
        first = DrfOwner.objects.using(alias).create(name="first")
        DrfOwner.objects.using(alias).create(pk=912, name="new")
        row = model.objects.using(alias).create(title="Story", owner=first)
        serializer = to_drf_serializer(model)
        patch = serializer(row, data={"owner": key}, partial=True)
        denied = serializer(row, data={"owner": key}, partial=True)
        denied.fields["owner"].queryset = DrfOwner.objects.exclude(name="new")
        with django_assert_num_queries(0):
            assert not denied.is_valid()
            assert denied.errors["owner"][0].code == "does_not_exist"
            patch.is_valid(raise_exception=True)
            assert patch.validated_data["owner"]._state.db == alias
            patch.save()
        row.refresh_from_db(using=alias)
        assert row.owner_id == key
    finally:
        del connections[alias]
        other.close()

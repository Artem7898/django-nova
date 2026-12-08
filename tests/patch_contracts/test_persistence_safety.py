"""Real writes/commits and rollback; no test-wide transaction hides earlier writes."""

from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction

pytest.importorskip("rest_framework", reason="Invoice contract fixture requires the drf extra")

from tests.patch_contracts.cross_adapter_support import (
    DocumentError,
    command_from_values,
)
from tests.patch_contracts.persistence_support import BatchConflictError, BatchInputError

from nova.core.exceptions import NovaValidationError

pytestmark = pytest.mark.django_db(transaction=True)


def rows(domain):
    return list(domain.model.objects.order_by("pk").values())


def test_error_after_sql_save_rolls_back_row_but_not_python_object(
    atomic_service, invoice_domain, saved_invoice
):
    assert not connection.in_atomic_block
    before = rows(invoice_domain)
    effects, observed = [], []

    def fail_after_write(instance):
        assert invoice_domain.model.objects.get(pk=instance.pk).title == "Written then rejected"
        assert connection.in_atomic_block
        assert not effects
        observed.append(instance)
        raise RuntimeError("failure after SQL write")

    service = atomic_service(after_save=fail_after_write, on_commit=effects.append)
    command = command_from_values(
        "update", saved_invoice.pk, {"title": "Written then rejected", "note": None}
    )
    with pytest.raises(RuntimeError, match="failure after SQL write"):
        service.execute(command)
    assert rows(invoice_domain) == before
    assert effects == []
    assert (
        observed[0].title == "Written then rejected"
    )  # Python state is not transactionally restored.
    observed[0].refresh_from_db()
    assert observed[0].title == before[0]["title"]
    assert not connection.in_atomic_block
    assert invoice_domain.default.calls == 0


def test_inner_success_waits_for_outer_commit_and_is_discarded_on_outer_rollback(
    atomic_service, invoice_domain, saved_invoice
):
    before = rows(invoice_domain)
    effects = []
    service = atomic_service(on_commit=effects.append)
    with pytest.raises(RuntimeError, match="outer transaction"), transaction.atomic():
        service.execute(command_from_values("update", saved_invoice.pk, {"amount": "9.00"}))
        assert rows(invoice_domain) == [{**before[0], "amount": Decimal("9.00")}]
        assert effects == []
        raise RuntimeError("outer transaction")
    assert rows(invoice_domain) == before
    assert effects == []


def test_database_error_after_write_rolls_back_and_connection_remains_usable(
    atomic_service, invoice_domain, saved_invoice, batch_receipt_model
):
    before = rows(invoice_domain)
    receipt = batch_receipt_model.objects.create(batch_id="reserved", fingerprint="0" * 64)
    effects = []

    def violate_unique(instance):
        assert invoice_domain.model.objects.get(pk=instance.pk).note is None
        batch_receipt_model.objects.create(batch_id="reserved", fingerprint="1" * 64)

    service = atomic_service(after_save=violate_unique, on_commit=effects.append)
    with pytest.raises(IntegrityError):
        service.execute(command_from_values("update", saved_invoice.pk, {"note": None}))
    assert rows(invoice_domain) == before
    assert list(batch_receipt_model.objects.values_list("pk", flat=True)) == [receipt.pk]
    assert effects == []
    assert not connection.in_atomic_block


def test_successful_batch_commits_all_rows_receipt_and_only_then_callbacks(
    atomic_service, invoice_domain, saved_invoice, invoice_document, batch_receipt_model
):
    before = rows(invoice_domain)[0]
    observations = []

    def committed(event):
        assert not connection.in_atomic_block
        observations.append(
            (event, rows(invoice_domain), list(batch_receipt_model.objects.values()))
        )

    service = atomic_service(on_commit=committed)
    documents = [
        invoice_document(
            "update", saved_invoice.pk, {"title": "Updated in batch", "note": None}, row=1
        ),
        invoice_document(
            "create",
            None,
            {"title": "Created in batch", "amount": "7.5", "settlement_currency": "EUR"},
            row=2,
        ),
    ]
    ids = service.import_batch("mixed-001", documents)
    assert ids[0] == saved_invoice.pk
    assert len(set(ids)) == 2
    after = rows(invoice_domain)
    assert after[0] == {**before, "title": "Updated in batch", "note": None}
    assert after[1] == {
        "id": ids[1],
        "title": "Created in batch",
        "amount": Decimal("7.50"),
        "currency": "EUR",
        "settlement_currency": "EUR",
        "note": "Default memo",
    }
    receipt = batch_receipt_model.objects.get(batch_id="mixed-001")
    assert receipt.result_ids == list(ids)
    assert len(observations) == 3
    assert [entry[0] for entry in observations] == [
        ("invoice", ids[0]),
        ("invoice", ids[1]),
        ("batch", "mixed-001", ids),
    ]
    assert all(
        stored == after and receipts[0]["result_ids"] == list(ids)
        for _, stored, receipts in observations
    )
    assert invoice_domain.default.calls == 1


@pytest.mark.parametrize("position", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("failure", ["schema", "model-clean"])
def test_invalid_batch_item_rolls_back_valid_prefix(
    atomic_service,
    invoice_domain,
    invoice_document,
    batch_receipt_model,
    position,
    operation,
    failure,
):
    targets = [invoice_domain.model.objects.create(**invoice_domain.payload) for _ in range(3)]
    before = rows(invoice_domain)
    effects, writes = [], []

    def record_write(instance):
        assert invoice_domain.model.objects.filter(pk=instance.pk, title=instance.title).exists()
        assert not effects
        writes.append(instance.pk)

    service = atomic_service(after_save=record_write, on_commit=effects.append)
    documents = []
    for index, target in enumerate(targets):
        values = {**invoice_domain.payload, "title": f"Batch item {index}", "note": None}
        if index == position:
            values.update(
                {"amount": "0"} if failure == "schema" else {"title": "Rejected by model clean"}
            )
        documents.append(
            invoice_document(
                operation, target.pk if operation == "update" else None, values, row=index + 1
            )
        )
    from pydantic import ValidationError

    expected_error = ValidationError if failure == "schema" else NovaValidationError
    with pytest.raises(expected_error):
        service.import_batch("invalid-item", documents)
    assert len(writes) == position  # Earlier saves really happened before the failure.
    assert rows(invoice_domain) == before
    assert not batch_receipt_model.objects.exists()
    assert effects == []
    assert invoice_domain.default.calls == 0


@pytest.mark.parametrize("position", [0, 1, 2], ids=["first", "middle", "last"])
def test_failure_after_item_save_rolls_back_complete_batch(
    atomic_service, invoice_domain, saved_invoice, invoice_document, batch_receipt_model, position
):
    before = rows(invoice_domain)
    effects, writes = [], []

    def fail_after_write(instance):
        assert invoice_domain.model.objects.filter(pk=instance.pk).exists()
        writes.append(instance.pk)
        if len(writes) == position + 1:
            raise RuntimeError("post-save batch failure")

    service = atomic_service(after_save=fail_after_write, on_commit=effects.append)
    documents = [invoice_document("update", saved_invoice.pk, {"title": "Changed prefix"}, row=1)]
    documents.extend(
        invoice_document("create", None, invoice_domain.payload, row=i) for i in (2, 3)
    )
    with pytest.raises(RuntimeError, match="post-save batch failure"):
        service.import_batch("failure-after-save", documents)
    assert len(writes) == position + 1
    assert rows(invoice_domain) == before
    assert not batch_receipt_model.objects.exists()
    assert effects == []


def test_receipt_failure_rolls_back_and_same_batch_can_then_retry(
    atomic_service, invoice_domain, invoice_document, batch_receipt_model
):
    effects = []
    documents = [invoice_document("create", None, invoice_domain.payload)]

    def fail_receipt(receipt):
        assert receipt.result_ids
        assert invoice_domain.model.objects.filter(pk=receipt.result_ids[0]).exists()
        assert batch_receipt_model.objects.get(pk=receipt.pk).result_ids == receipt.result_ids
        raise RuntimeError("before batch commit")

    service = atomic_service(after_receipt=fail_receipt, on_commit=effects.append)
    with pytest.raises(RuntimeError, match="before batch commit"):
        service.import_batch("retry-001", documents)
    assert rows(invoice_domain) == []
    assert not batch_receipt_model.objects.exists()
    assert effects == []
    service.after_receipt = None
    ids = service.import_batch("retry-001", documents)
    assert batch_receipt_model.objects.get().result_ids == list(ids)
    assert len(rows(invoice_domain)) == 1
    previous_effects = list(effects)
    assert service.import_batch("retry-001", documents) == ids
    assert effects == previous_effects
    assert len(rows(invoice_domain)) == 1


def test_replay_returns_original_ids_without_defaults_writes_or_callbacks(
    atomic_service, invoice_domain, invoice_document, batch_receipt_model
):
    effects, writes = [], []
    service = atomic_service(on_commit=effects.append, after_save=lambda obj: writes.append(obj.pk))
    documents = [
        invoice_document(
            "create",
            None,
            {"title": "Default batch", "amount": "2.50", "settlement_currency": "EUR"},
        )
    ]
    first = service.import_batch("same-batch", documents)
    state, emitted = rows(invoice_domain), list(effects)
    assert invoice_domain.default.calls == 1
    # A new service instance demonstrates a database-backed receipt, not a Python cache.
    replay = atomic_service(on_commit=effects.append, after_save=lambda obj: writes.append(obj.pk))
    assert replay.import_batch("same-batch", documents) == first
    assert rows(invoice_domain) == state
    assert effects == emitted
    assert writes == list(first)
    assert invoice_domain.default.calls == 1
    assert batch_receipt_model.objects.count() == 1


@pytest.mark.parametrize("change", ["value", "presence", "order", "provenance"])
def test_same_batch_id_with_changed_commands_is_rejected_without_writes(
    atomic_service, invoice_domain, saved_invoice, invoice_document, batch_receipt_model, change
):
    service = atomic_service()
    documents = [
        invoice_document("update", saved_invoice.pk, {"title": "Original batch"}, row=1),
        invoice_document("update", saved_invoice.pk, {"note": None}, row=2),
    ]
    service.import_batch("bound-content", documents)
    before = rows(invoice_domain)
    receipts = list(batch_receipt_model.objects.values())
    changed = list(documents)
    if change == "value":
        changed[0] = invoice_document("update", saved_invoice.pk, {"title": "Other batch"}, row=1)
    elif change == "presence":
        changed[0] = invoice_document(
            "update", saved_invoice.pk, {"title": "Original batch", "note": None}, row=1
        )
    elif change == "order":
        changed.reverse()
    else:
        changed[0] = invoice_document(
            "update",
            saved_invoice.pk,
            {"title": "Original batch"},
            document_id="other-source",
            row=1,
        )
    with pytest.raises(BatchConflictError):
        service.import_batch("bound-content", changed)
    assert rows(invoice_domain) == before
    assert list(batch_receipt_model.objects.values()) == receipts


@pytest.mark.parametrize("failure", ["malformed", "missing-target", "empty"])
def test_unusable_batch_leaves_no_receipt_or_business_writes(
    atomic_service, invoice_domain, invoice_document, batch_receipt_model, failure
):
    service = atomic_service()
    if failure == "malformed":
        documents = [invoice_document("create", None, invoice_domain.payload), "{"]
        expected = DocumentError
    elif failure == "missing-target":
        documents = [
            invoice_document("create", None, invoice_domain.payload),
            invoice_document("update", 999999, {"note": None}, row=2),
        ]
        expected = invoice_domain.model.DoesNotExist
    else:
        documents, expected = [], BatchInputError
    with pytest.raises(expected):
        service.import_batch("bad-input", documents)
    assert rows(invoice_domain) == []
    assert not batch_receipt_model.objects.exists()

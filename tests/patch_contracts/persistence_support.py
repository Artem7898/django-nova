"""Application-owned atomicity/locking example, not a public Nova batch API."""

import hashlib
import json
from decimal import Decimal

from django.db import transaction
from tests.patch_contracts.cross_adapter_support import (
    InvoiceCommand,
    InvoiceService,
    parse_document,
)


class BatchInputError(ValueError):
    pass


class BatchConflictError(ValueError):
    """A committed batch ID cannot be reused for different normalized commands."""


def batch_fingerprint(commands):
    """Bind order, presence, versions, targets and provenance to the retry key."""
    payload = []
    for command in commands:
        payload.append(
            {
                "operation": command.operation,
                "invoice_id": command.invoice_id,
                "values": {
                    name: str(value) if isinstance(value, Decimal) else value
                    for name, value in command.items
                },
                "supplied_fields": sorted(command.supplied_fields),
                "schema_version": command.schema_version,
                "policy_version": command.policy_version,
                "expected_revision": command.expected_revision,
                "source": (
                    {"document_id": command.source.document_id, "row": command.source.row}
                    if command.source is not None
                    else None
                ),
            }
        )
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class AtomicInvoiceService(InvoiceService):
    """Single-database example. All participating writers must use this policy.

    Hooks expose deterministic test boundaries, not production extension points.
    on_commit receives immutable event tuples and is not a durable outbox.
    """

    def __init__(
        self,
        domain,
        receipt_model,
        *,
        after_lock=None,
        after_save=None,
        after_receipt=None,
        on_commit=None,
    ):
        super().__init__(domain)
        self.receipt_model = receipt_model
        self.after_lock = after_lock
        self.after_save = after_save
        self.after_receipt = after_receipt
        self.commit_observer = on_commit

    def _notify_after_commit(self, event):
        if self.commit_observer is not None:
            transaction.on_commit(lambda: self.commit_observer(event))

    def execute(self, command):
        if not isinstance(command, InvoiceCommand):
            raise BatchInputError("Expected a normalized invoice command")
        with transaction.atomic():
            if command.operation == "update":
                # Held through the parent service's fresh read, validation and save.
                instance = self.domain.model.objects.select_for_update().get(pk=command.invoice_id)
                if self.after_lock is not None:
                    self.after_lock(instance)
            result = super().execute(command)
            self._notify_after_commit(("invoice", result.pk))
            if self.after_save is not None:
                self.after_save(result)
            return result

    def import_batch(self, batch_id, documents):
        """All-or-nothing business rows plus durable retry receipt.

        Parse before writing; validate complete domain state under row locks.
        Replays return the original IDs without reapplying or emitting callbacks.
        """
        if (
            not isinstance(batch_id, str)
            or not batch_id
            or len(batch_id) > 80
            or batch_id != batch_id.strip()
        ):
            raise BatchInputError("Expected a nonempty batch ID of at most 80 characters")
        commands = tuple(parse_document(document) for document in documents)
        if not commands:
            raise BatchInputError("An empty batch has no operation to apply")
        fingerprint = batch_fingerprint(commands)
        with transaction.atomic():
            # The unique batch_id coordinates concurrent attempts, including absent receipts.
            receipt, created = self.receipt_model.objects.get_or_create(
                batch_id=batch_id, defaults={"fingerprint": fingerprint}
            )
            receipt = self.receipt_model.objects.select_for_update().get(pk=receipt.pk)
            if not created:
                if receipt.fingerprint != fingerprint:
                    raise BatchConflictError("Batch ID already belongs to different commands")
                return tuple(receipt.result_ids)
            # One lock order for batches targeting the same rows in different input orders.
            target_ids = sorted({c.invoice_id for c in commands if c.operation == "update"})
            locked = list(
                self.domain.model.objects.select_for_update()
                .filter(pk__in=target_ids)
                .order_by("pk")
            )
            if len(locked) != len(target_ids):
                raise self.domain.model.DoesNotExist("A batch update target does not exist")
            results = tuple(self.execute(command).pk for command in commands)
            receipt.result_ids = list(results)
            receipt.save(update_fields=["result_ids"])
            self._notify_after_commit(("batch", batch_id, results))
            if self.after_receipt is not None:
                self.after_receipt(receipt)
            return results

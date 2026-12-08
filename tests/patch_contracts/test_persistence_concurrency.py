"""PostgreSQL-only contention tests using separate backend PIDs and observed locks."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from queue import Queue
from threading import Event
from time import monotonic

import pytest
from django.db import connection, connections
from pydantic import ValidationError

pytest.importorskip("rest_framework", reason="Invoice contract fixture requires the drf extra")

from tests.patch_contracts.cross_adapter_support import command_from_values
from tests.patch_contracts.persistence_support import BatchConflictError

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != "postgresql", reason="Real PostgreSQL row/unique-index locks required"
    ),
]


@dataclass
class Outcome:
    value: object = None
    error: Exception | None = None


def run_contended(first, second, entered, release):
    """Release writer one only after PostgreSQL reports writer two blocked by it."""
    assert not connection.in_atomic_block
    pids = Queue()

    def worker(label, action):
        conn = connections["default"]
        conn.close()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SET statement_timeout = '15s'")
                cursor.execute("SHOW transaction_isolation")
                assert cursor.fetchone()[0] == "read committed"
                cursor.execute("SELECT pg_backend_pid()")
                pids.put((label, cursor.fetchone()[0]))
            try:
                return Outcome(value=action())
            except Exception as exc:
                return Outcome(error=exc)
        finally:
            conn.close()

    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="invoice-writer")
    try:
        future_one = pool.submit(worker, "one", first)
        name, first_pid = pids.get(timeout=10)
        assert name == "one"
        assert entered.wait(10), "First writer did not reach its locked/write boundary"
        future_two = pool.submit(worker, "two", second)
        name, second_pid = pids.get(timeout=10)
        assert name == "two"
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            assert len({first_pid, second_pid, cursor.fetchone()[0]}) == 3
        deadline = monotonic() + 8
        observed_block = False
        while monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_blocking_pids(%s)", [second_pid])
                blockers = cursor.fetchone()[0]
            if first_pid in blockers:
                observed_block = True
                break
            if future_two.done():
                break
            Event().wait(0.01)
        assert observed_block, "Second writer did not wait on the first PostgreSQL transaction"
        release.set()
        return future_one.result(timeout=20), future_two.result(timeout=20)
    finally:
        release.set()
        pool.shutdown(wait=True, cancel_futures=True)


def hold_at_boundary(entered, release):
    def hold(_instance):
        entered.set()
        assert release.wait(12), "Test coordinator did not release the first writer"

    return hold


def rows(domain):
    return list(domain.model.objects.order_by("pk").values())


def test_disjoint_updates_preserve_the_first_committed_change(
    atomic_service, invoice_domain, saved_invoice
):
    before = rows(invoice_domain)[0]
    entered, release = Event(), Event()
    second_observed, effects = [], []
    first = atomic_service(
        after_lock=hold_at_boundary(entered, release),
        on_commit=lambda event: effects.append(("first", event)),
    )
    second = atomic_service(
        after_lock=lambda instance: second_observed.append(instance.amount),
        on_commit=lambda event: effects.append(("second", event)),
    )
    a, b = run_contended(
        lambda: first.execute(command_from_values("update", saved_invoice.pk, {"amount": "20.00"})),
        lambda: second.execute(
            command_from_values("update", saved_invoice.pk, {"title": "Second writer"})
        ),
        entered,
        release,
    )
    assert a.error is None and b.error is None, (a.error, b.error)
    assert second_observed == [Decimal("20.00")]
    assert rows(invoice_domain) == [
        {**before, "amount": Decimal("20.00"), "title": "Second writer"}
    ]
    assert sorted(label for label, _ in effects) == ["first", "second"]
    assert invoice_domain.default.calls == 0


def test_waiting_writer_revalidates_and_rejection_preserves_accepted_writer(
    atomic_service, invoice_domain, saved_invoice
):
    before = rows(invoice_domain)[0]
    entered, release = Event(), Event()
    effects, seen = [], []
    first = atomic_service(
        after_lock=hold_at_boundary(entered, release),
        on_commit=lambda event: effects.append(("first", event)),
    )
    second = atomic_service(
        after_lock=lambda instance: seen.append(instance.currency),
        on_commit=lambda event: effects.append(("second", event)),
    )
    a, b = run_contended(
        lambda: first.execute(
            command_from_values(
                "update", saved_invoice.pk, {"currency": "EUR", "settlement_currency": "EUR"}
            )
        ),
        lambda: second.execute(
            command_from_values(
                "update",
                saved_invoice.pk,
                {"title": "Must not persist", "settlement_currency": "USD"},
            )
        ),
        entered,
        release,
    )
    assert a.error is None, a.error
    assert isinstance(b.error, ValidationError), b.error
    assert "invoice and settlement currencies must match" in str(b.error)
    assert seen == ["EUR"]
    assert rows(invoice_domain) == [{**before, "currency": "EUR", "settlement_currency": "EUR"}]
    assert [label for label, _ in effects] == ["first"]


def test_waiter_uses_restored_row_after_first_writer_rolls_back_its_save(
    atomic_service, invoice_domain, saved_invoice
):
    before = rows(invoice_domain)[0]
    entered, release = Event(), Event()
    effects, writes, seen = [], [], []

    def fail_after_write(instance):
        writes.append(invoice_domain.model.objects.get(pk=instance.pk).amount)
        raise RuntimeError("rejected after SQL")

    first = atomic_service(
        after_lock=hold_at_boundary(entered, release),
        after_save=fail_after_write,
        on_commit=lambda event: effects.append(("first", event)),
    )
    second = atomic_service(
        after_lock=lambda instance: seen.append(instance.amount),
        on_commit=lambda event: effects.append(("second", event)),
    )
    a, b = run_contended(
        lambda: first.execute(command_from_values("update", saved_invoice.pk, {"amount": "20.00"})),
        lambda: second.execute(
            command_from_values("update", saved_invoice.pk, {"title": "Accepted after rollback"})
        ),
        entered,
        release,
    )
    assert isinstance(a.error, RuntimeError) and str(a.error) == "rejected after SQL", a.error
    assert b.error is None, b.error
    assert writes == [Decimal("20.00")]
    assert seen == [before["amount"]]
    assert rows(invoice_domain) == [{**before, "title": "Accepted after rollback"}]
    assert [label for label, _ in effects] == ["second"]


@pytest.mark.parametrize("changed", [False, True], ids=["identical-retry", "conflicting-content"])
def test_concurrent_batch_identity_has_one_committed_application(
    atomic_service, invoice_domain, invoice_document, batch_receipt_model, changed
):
    entered, release = Event(), Event()
    effects, second_writes = [], []
    first = atomic_service(
        after_save=hold_at_boundary(entered, release),
        on_commit=lambda event: effects.append(("first", event)),
    )
    second = atomic_service(
        after_save=lambda obj: second_writes.append(obj.pk),
        on_commit=lambda event: effects.append(("second", event)),
    )
    values = {"title": "One logical batch", "amount": "5.00", "settlement_currency": "EUR"}
    original = [invoice_document("create", None, values)]
    retried = (
        [invoice_document("create", None, {**values, "title": "Different batch"})]
        if changed
        else original
    )
    a, b = run_contended(
        lambda: first.import_batch("concurrent-key", original),
        lambda: second.import_batch("concurrent-key", retried),
        entered,
        release,
    )
    assert a.error is None, a.error
    if changed:
        assert isinstance(b.error, BatchConflictError), b.error
    else:
        assert b.error is None and b.value == a.value, (b.error, b.value)
    assert len(rows(invoice_domain)) == 1
    assert rows(invoice_domain)[0]["title"] == values["title"]
    assert batch_receipt_model.objects.count() == 1
    assert batch_receipt_model.objects.get().result_ids == list(a.value)
    assert second_writes == []
    assert all(label == "first" for label, _ in effects)
    assert len(effects) == 2  # One invoice event and one batch event, after commit.
    assert invoice_domain.default.calls == 1


def test_batches_with_reversed_target_order_preserve_both_sets_of_changes(
    atomic_service, invoice_domain, invoice_document, batch_receipt_model
):
    targets = [invoice_domain.model.objects.create(**invoice_domain.payload) for _ in range(2)]
    before = rows(invoice_domain)
    entered, release = Event(), Event()
    first = atomic_service(after_lock=hold_at_boundary(entered, release))
    second = atomic_service()
    original = [
        invoice_document("update", target.pk, {"note": None}, row=i + 1)
        for i, target in enumerate(targets)
    ]
    reversed_targets = [
        invoice_document("update", target.pk, {"title": "Second batch"}, row=i + 1)
        for i, target in enumerate(reversed(targets))
    ]
    a, b = run_contended(
        lambda: first.import_batch("forward", original),
        lambda: second.import_batch("backward", reversed_targets),
        entered,
        release,
    )
    assert a.error is None and b.error is None, (a.error, b.error)
    assert a.value == tuple(target.pk for target in targets)
    assert b.value == tuple(target.pk for target in reversed(targets))
    assert rows(invoice_domain) == [
        {**row, "note": None, "title": "Second batch"} for row in before
    ]
    assert batch_receipt_model.objects.count() == 2

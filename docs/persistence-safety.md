# Invoice persistence safety

**0.6.6 repository example: application-owned transactions and PostgreSQL locks.**
This stage reuses the fictional invoice model, schema, sparse commands and
normalization from the [cross-adapter suite](cross-adapter-validation.md).
It adds no public batch API, approval mechanism or automatic DRF locking.

## Implementation boundary

`tests/patch_contracts/persistence_support.py` contains `AtomicInvoiceService`.
`InvoiceBatchReceipt` in `conftest.py` belongs only to the test application.
There is no new installed Nova model, migration, dependency, or settings switch.
The existing HTTP fixture still exercises the generated serializer directly;
these concurrency guarantees apply to writers using the new example service.

For a single update, the service enters `transaction.atomic()`, locks the target
with `select_for_update()`, reads the current state, validates the complete
candidate, and saves through the existing domain service and `NovaModel.save()`.
An omitted field stays omitted; it never becomes a defaulted update. The lock
remains held through validation and save until the outermost transaction ends.

For a batch, the service parses all document envelopes before writing, reserves
a unique batch ID, and locks all existing targets in ascending primary-key order.
It then validates and saves commands in their original input order. All invoice
changes and the receipt's ordered result IDs commit in one outer transaction.
A schema error, `Model.clean()` error, missing target, database error, or injected
pre-commit failure leaves no partial batch or applied receipt.

## Retry identity

The receipt fingerprint binds normalized values, supplied fields, operation,
target, schema/policy versions, command order, and document provenance. Equivalent
normalized content has the same identity even if raw JSON whitespace differs.
Explicit null remains distinct from omission. This is a retry policy, not an
authorization check, approval snapshot, or guarantee about an external service.

| Situation | Result |
|---|---|
| New batch ID | Apply all commands and commit the receipt together. |
| Same committed ID and fingerprint | Return the original IDs without reapplying commands, defaults, or callbacks. |
| Same committed ID with different fingerprint | Raise `BatchConflictError`; business rows and receipt remain unchanged. |
| Failed transaction | Roll back both business writes and receipt; a later attempt may apply the batch. |
| Two simultaneous attempts for one ID | The unique database constraint coordinates creation; the waiter observes the committed receipt and either replays or rejects. |

Replay returns historical result IDs, not a snapshot of their current values.
Later modification or deletion of those records is outside this retry contract.
Receipt retention, tenant scoping, authorization, and schema-version migration
need application policies before adopting this pattern in a real service.

## What the tests establish

The 34 new cases use `django_db(transaction=True)` so an enclosing test
transaction does not hide commits. Callbacks observe committed state; injected
failures first verify that the intended SQL writes actually occurred.

| Group | Observations |
|---|---|
| Rollback | Failure after a save, an outer rollback after inner success, and a real unique-constraint error restore every stored business column and discard pending callbacks. |
| Batch validation | Invalid create/update at first, middle and last positions, through both schema and `Model.clean()`, rolls back the valid prefix. |
| Batch write failures | Fail after each item save or after receipt persistence; no partial invoice changes or receipt survive. |
| Successful batch and retry | Updated and created invoices, ordered IDs and receipt become visible together; repeated acceptance adds no writes/default calls/callbacks. |
| Identity conflict | Changed values, omission/null presence, item order or provenance cannot reuse a committed ID. |
| Concurrent updates | A waiter preserves an accepted earlier change, revalidates against that change, or reads the original row after the first writer rolls back. |
| Concurrent batches | Identical/conflicting retries and overlapping batches in reversed target order have the declared result without duplicate application. |

The six contention cases require PostgreSQL and separate backend PIDs, including
a third observer connection. Events hold the first writer at a known boundary.
The observer releases it only after `pg_blocking_pids()` reports the second
writer blocked by the first. Bounded waits and database lock/statement timeouts
turn missing coordination into failures. A short polling interval is not used
as proof that a lock exists. SQLite skips these six cases explicitly.

## Limits

- The example uses one `default` database and PostgreSQL `READ COMMITTED`.
  Cooperating writers must acquire locks before reading and validating. A
  generated DRF serializer or direct ORM caller is not automatically enrolled.
- Sorted batch locks cover the tested overlap; this is not a universal deadlock
  prevention or automatic retry facility. Nested application operations and
  different lock orders require separate analysis.
- `expected_revision` remains unsupported except for `None`. There is no
  optimistic revision check or approval binding. See the remaining
  [approval stages](batch-validation-approval.md#4-batch-approval).
- Rollback restores database rows, not already mutated Python objects, sequences,
  evaluated defaults, cache writes, signals, or external requests. One test proves
  that the returned model needs `refresh_from_db()` to restore its Python fields.
- `on_commit` here observes immutable event tuples after successful commit. It
  is not a durable outbox: a crash can lose notification delivery, and a callback
  exception after commit cannot undo the transaction. No external notifications
  are sent by the tests, and no rejection journal is implemented.
- Bulk ORM shortcuts and arbitrary `QuerySet.update()` bypass this service.
  The suite does not establish safety for such writers or every financial domain.

These boundaries follow Django's documented [transaction semantics](https://docs.djangoproject.com/en/5.2/topics/db/transactions/)
and [row-locking API](https://docs.djangoproject.com/en/5.2/ref/models/querysets/#select-for-update).

## Reproduce

Run from a source checkout, with the development dependencies and DRF extra:

```bash
uv sync --locked --all-extras --dev
docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml \
  up -d --wait postgres \
&& uv run --locked pytest -q -rs --tb=short \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning tests/patch_contracts
```

The focused development run passed **140 cases with no skips** on PostgreSQL
17.12, Python 3.12.16, Django 5.2.16, DRF 3.17.1 and Pydantic 2.13.4. A SQLite
run passed 134 cases and skipped the six PostgreSQL contention cases. These are
overlapping runs, not a sum or a coverage percentage. The repository's Docker/CI
matrix uses PostgreSQL 16 and must pass for the actual release commit as well.

The full development suite passed **2476 tests with no skips** in 258.55 seconds,
with PostgreSQL 17.12, Redis 8.0.2 and Memcached 1.6.38. Pyright, Ruff, formatting,
strict documentation build and the dogfooding demo passed. Wheel/sdist metadata
checks and an isolated wheel import/Django setup smoke check also passed.
These results do not replace the protected-branch CI for the final merge commit.

Separate temporary fault probes made the selected assertions fail when batch
atomicity, deferred callbacks, receipt-content binding or row locking was removed.
No fault-injection mutations are included in the repository patch.

The starting revision was
[`b8f499d`](https://github.com/Artem7898/django-nova/commit/b8f499dc6e6b25e5b6405ed7b18ffb08d58ade2c),
merging [PR #87](https://github.com/Artem7898/django-nova/pull/87).
Its [Run Tests](https://github.com/Artem7898/django-nova/actions/runs/48067417293)
and [Docs & Status](https://github.com/Artem7898/django-nova/actions/runs/48067417388)
completed successfully. Those links establish the baseline, not CI approval
for the new persistence changes.

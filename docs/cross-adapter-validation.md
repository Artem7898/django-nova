# Cross-adapter invoice validation

**0.6.6, test-only application contract.** SQLite and PostgreSQL checks pass.
This work adds no importer,
domain-service API, approval system, or normalization policy to Nova's runtime.

## What is compared

The suite reuses `PatchInvoice`, its Pydantic schema, and its counted creation
default from `tests/patch_contracts/conftest.py`. It does not introduce another
invoice model with different business rules.

| Entry point | Actual execution |
|---|---|
| Document | Decode a fictional single-row JSON document, preserve document ID and row number, construct a sparse command, then call the application service. |
| Domain service | Accept a typed command; load the current row for updates; validate the merged candidate through the real Pydantic schema; persist with `NovaModel.save()`. |
| DRF HTTP | Parse a JSON POST/PATCH with DRF's real `JSONParser`; construct the same command; use Nova's generated `ModelSerializer`, `is_valid()` and `save()`. |

Document import intentionally delegates to the domain service. It is a separate
input boundary, not an independent implementation of business validation. The
HTTP fixture uses the generated serializer directly, so it also tests the DRF
validation bridge and persistence path instead of routing every request through
one mocked service.

## Command and normalization contract

`InvoiceCommand` carries operation (`create`/`update`), record ID, immutable
supplied values, `supplied_fields`, schema version, and policy version. Document
provenance is retained but excluded from domain-command equality. Record IDs are
compared after accounting for independent test rows. `expected_revision` is
explicitly `None`: other revisions are rejected, not silently ignored. There is
no concurrency or approval check in this stage.

| Input | Application-owned policy |
|---|---|
| Missing key | Leave it absent from the command. For an update, retain the stored value. |
| Explicit `null` | Keep the key and `None`. The schema/model decides whether null is allowed. |
| Text | Strip leading/trailing whitespace. Currency strings are also uppercased. |
| Amount | Accept a decimal string at JSON boundaries or a `Decimal` in a typed command; normalize to two decimal places. Reject non-finite values, binary floats, numbers with more than two fractional digits, and values beyond the fixture's 8-digit limit. Do not round away input precision. |
| Unknown business key | Reject with its field path; do not silently drop it. |
| Creation defaults | Materialize once during create validation/persistence. Keep the original command's supplied-field set unchanged. Never evaluate them to fill omitted update values. |

`normalize_values()` implements this declared fixture policy. Its shape and
decimal failures happen before a domain command reaches persistence. They are
reported separately by the matrix's `codec_rejected` flag. Other invalid values
still reach the real Pydantic, DRF, or Django validation boundary.

Nova's generated DRF serializer does **not** itself apply this text/decimal policy,
reject every unknown input key, or persist arbitrary Pydantic transformations.
The test application prepares normalized values before invoking it. The domain
service uses validated schema values for supplied updates and the complete
validated object for creation. The suite does not assert equivalence for arbitrary
Pydantic transforms or all possible Django field types.

## Fictional document format

One document describes one command. It is not a batch import format.

```json
{
  "format": "nova-invoice-document-v1",
  "document_id": "fictional-invoice-001",
  "row": 7,
  "operation": "update",
  "invoice_id": 1,
  "values": {"title": " Updated invoice ", "note": null}
}
```

This becomes a command with `title="Updated invoice"`, `note=None`, and exactly
those two supplied fields. Currency is absent, so existing USD survives an EUR
creation default. Duplicate JSON keys, malformed syntax, invalid document
identity, and unsupported envelopes are rejected before the service. These
transport failures are not presented as schema/domain equivalence results.

## Evidence and limits

The implementation starts from commit
[`0de85bc`](https://github.com/Artem7898/django-nova/commit/0de85bc71a615378f3c0f6c2ac2d527603542d8b),
which merged [PR #86](https://github.com/Artem7898/django-nova/pull/86).
Its [Run Tests](https://github.com/Artem7898/django-nova/actions/runs/47918035104)
and [Docs & Status](https://github.com/Artem7898/django-nova/actions/runs/47918035672)
runs succeeded. Those are baseline results, not CI for this new patch.

`invoice_commands.json` declares 30 scenarios with explicit expected outcomes.
Each scenario executes through all three entry points, compares error categories
and field paths, checks supplied-field sets and provenance, and reads all stored
columns. Expected stored values come from the scenario data, not the normalizer
under test. Single-row rejections must leave the entire database state unchanged,
including valid fields supplied alongside invalid ones.

The scenarios cover creation, sparse/empty updates, null versus blank, decimal
normalization and precision, required and invalid fields, currency agreement,
`Model.clean()` rejection, invalid existing state, and a correcting update. The
invalid state is injected deliberately with `QuerySet.update()` in test setup;
it is not a supported way to bypass application validation. Successful updates
must reach real full-candidate validation at both input and ORM boundaries.

Additional cases repeat updates after switching a USD creation default to EUR,
then perform a control creation that must use EUR once. Other cases check the
document codec without SQL/default evaluation, malformed inputs, command metadata,
and immutable field-presence information.

The comparison uses coarse categories (`invalid_field`, `invalid_state`,
`unknown_field`, and command errors) plus paths, not equal human messages or native
framework error codes. Save-time Nova errors become HTTP 400 only in this test
application's view. Nova's public exception behavior remains unchanged.

Local verification: **60 new cases**, **106 passing PATCH-contract cases** in
total; the combined targeted suite passes **350 cases** on SQLite. These suites
overlap and must not be added. The author subsequently reported **106 passed
in 3.75s on PostgreSQL, with no skips**, closing this acceptance gate. PR #87
merged the suite; its exact green baseline is linked from the
[Persistence Safety guide](persistence-safety.md). The earlier 46-case
PostgreSQL result covers only the preceding Regression Contract.

Deliberate in-process faults are checked separately: dropping explicit null,
filling an omitted update currency from its creation default, bypassing model
validation, and bypassing the DRF validation bridge must make the selected
contract fail. No mutated runtime files are shipped.

This stage establishes tested sequential record-state behavior only. Explicit
rollback after prior writes, all-or-nothing batches and coordinated writers are
covered separately by the [persistence example](persistence-safety.md). Revision
checks, immutable approval snapshots, rejection auditing, authentication and
OCR/LLM extraction remain planned or outside this fixture's scope.

## Reproduce

From the repository root:

```bash
uv sync --locked --all-extras --dev
uv run --locked pytest -q --tb=short -W error::pytest.PytestWarning \
  tests/patch_contracts/test_cross_adapter.py

uv run --locked pytest -q --tb=short -W error::pytest.PytestWarning \
  tests/patch_contracts tests/ecosystem tests/architecture tests/typing \
  tests/query/test_drf_compiler.py tests/docs/test_dogfooding_demo.py
```

PostgreSQL reproduction:

```bash
docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml \
  up -d --wait postgres \
&& uv run --locked pytest -q -rs --tb=short \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning tests/patch_contracts
```

Review the [workstream](batch-validation-approval.md) for the remaining acceptance
gates and the [DRF guide](drf.md) for the library's runtime contract.

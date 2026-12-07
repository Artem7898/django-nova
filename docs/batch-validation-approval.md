# Batch Validation & Approval Contract

**Status: planned workstream; the existing PATCH presence tests are the baseline.**
This page specifies development stages and acceptance criteria. It does not
introduce a public batch-validation API, approval service, document importer,
or financial-processing guarantee.

The goal is to preserve an invoice's meaning from an imported document or API
request through domain validation and persistence. The same normalized command
should receive the same domain decision, with deliberate transaction and approval
rules. [First-party use in AI Agents Platform](adoption.md) supplies application
context; independent validation remains a separate stage.

## Baseline and evidence

The baseline is Nova commit
[`5e7aa64`](https://github.com/Artem7898/django-nova/commit/5e7aa649622f8cda5aabea93b99d58c577d6a5a8),
merged through [PR #83](https://github.com/Artem7898/django-nova/pull/83).
Both [Run Tests](https://github.com/Artem7898/django-nova/actions/runs/47892682321)
and [Docs & Status](https://github.com/Artem7898/django-nova/actions/runs/47892682435)
passed for that SHA. Each new stage must retain its own revision and CI evidence.

The [existing tests](https://github.com/Artem7898/django-nova/tree/5e7aa649622f8cda5aabea93b99d58c577d6a5a8/tests/patch_contracts)
contain 33 cases sharing an invoice fixture. They cover field presence, nullable
values, domain validation, both public DRF import paths, HTTP PATCH, and unchanged
rows after tested rejections. The author reported 275 passing targeted tests and
101 passing PostgreSQL PATCH/DRF tests. These overlapping suites are not a
combined count or evidence that the future stages below are implemented.

Two module import paths for one DRF adapter are not two independently implemented
input adapters. The current fixture starts with an EUR default and explicitly
saves USD; it does not yet replace the default after creation or apply the same
PATCH twice. Single-row rejection tests do not prove batch atomicity, explicit
transaction rollback, or concurrency safety.

## 1. Regression Contract

Extend the existing fixture rather than create a second invoice contract:

1. Start with a counted USD creation default, create and commit an invoice
   using that default, and record its initial call count.
2. Replace the USD creation default with a separately instrumented EUR factory. Keep the
   Django field/default cache and any compiled schema default binding consistent
   with this test configuration; changing metadata alone must not leave a stale
   callable in the test. Restore all changes in fixture cleanup.
3. Apply the same PATCH twice, changing a different field and omitting currency.
4. Read the row again from PostgreSQL after each request and inspect the complete
   candidate passed to the real validators.

Acceptance: both requests succeed; USD and all omitted fields remain unchanged;
the new default factory has zero calls; the updated field has the expected
value after each request. After these assertions, a separate control create must
produce EUR and call the new factory once, proving that the changed default is
active. Repeat the null/omission rejection controls.

Repeated assignment of the same field value establishes the tested record-state
behavior. It does not by itself promise exactly-once audit events, notifications,
or other external effects.

## 2. Cross-Adapter Validation Suite

Use one synthetic invoice application and three explicit test entry points:

| Entry point | Responsibility before the shared domain decision |
|---|---|
| Document import | Parse a declared fixture format, preserve absent fields versus explicit null, and record source row/document identity. Initially use structured fictional data; OCR/LLM extraction is a separate concern. |
| Domain service | Accept a typed create/update command, load the existing record when needed, and apply the same normalization and validation policy. |
| DRF | Decode transport input, preserve the sparse write set, perform HTTP-specific checks, and hand the corresponding command to the shared policy. |

Define the normalized command before asserting agreement: operation kind,
record identity, expected revision, supplied-field set, typed values, and
schema/policy version. Creation defaults belong only to a declared creation
policy. An omitted update field must not become a defaulted write. Explicit
null must remain explicit, and permitted coercions must be documented.

The shared scenario matrix should cover valid create/update, omission, null,
blank strings, decimal normalization and precision, invalid currency, cross-field
rules, invalid existing state, and a corrected update. For equivalent normalized
commands, compare the acceptance decision, stable domain error categories and
field paths, and the persisted business values. HTTP status codes, malformed
document syntax, authentication, and transport error envelopes may differ.

Nova's current generated DRF adapter validates the Pydantic candidate but does
not automatically persist every Pydantic transformation. Decide and test which
normalized values the application service writes; do not infer this from a
successful `model_validate()` call. See the [existing DRF contract](drf.md).

## 3. Persistence Safety

Adopt **all-or-nothing batch persistence** for the first example. A later
best-effort mode would need a separately named and tested contract.

| Scenario | Required observation |
|---|---|
| Rejected single update | Compare every persisted business column, including valid fields supplied alongside the invalid value. |
| Explicit rollback after writes | Inject a failure after an earlier save inside the transaction; verify the original business rows remain and commit-only effects were not published. |
| Batch rejection | Place invalid items at the first, middle, and final positions; also inject a save-time failure after earlier writes. Verify no batch business writes commit. |
| Duplicate/retried batch | Define batch identity and conflict behavior; an accepted retry cannot apply the same logical changes twice. |
| Concurrent updates | Coordinate separate PostgreSQL connections with barriers/events. Select and test row locking or an explicit version-check policy; revalidate against the state used at commit. |

Under concurrency, an accepted writer may legitimately change the row. The
criterion is that the rejected writer contributes no writes and does not erase
the accepted writer's result, not that every participant sees the original row
forever. Use transaction tests with real commit boundaries; SQLite or a
single test transaction cannot establish PostgreSQL locking behavior.

`QuerySet.update()`, `bulk_create()`, and `bulk_update()` bypass `NovaModel.save()`.
Do not use them as a shortcut without an explicit validated persistence path
and database constraints. A rejected `save()` may leave an in-memory instance
mutated even when the database is unchanged; assert those states separately.

## 4. Batch approval

Approval is an application example first. Specify preview, review, and apply
as distinct operations before exposing any reusable library API.

- Preview validates an immutable normalized batch revision without business
  writes. Retain its supplied-field sets, operation kinds, item identities,
  expected record versions, and schema/policy version.
- Bind approval to that revision and an authorized reviewer. A content hash may
  identify the reviewed content but does not grant permission to apply it.
- Define expiry, revocation, permitted review transitions, and idempotency keys.
  Changing payloads, presence information, policy, or target versions invalidates
  the old approval and requires a new preview/review.
- At apply time, recheck authorization, approval state, record versions, and the
  full domain rules inside the chosen transaction/concurrency policy. A previously
  valid preview cannot authorize a stale or otherwise invalid write.
- Commit the business changes and the applied approval/batch state together.
  A concurrent or repeated apply must not produce duplicate changes; failed apply
  must not leave the batch marked as applied.

Acceptance scenarios: valid apply, unauthorized reviewer/apply, modified batch,
stale record version, policy change, expired/revoked approval, duplicate approval,
duplicate apply, concurrent apply, and failure during apply. Record both the
financial row state and the approval/batch state for each case. External effects
need their own delivery and idempotency policy; a database transaction cannot
roll back a previously completed external request.

## 5. Audit example and documentation

Add a demonstration rejection journal to the synthetic application. Capture a
correlation ID, adapter, operation, record/batch revision, schema/policy version,
stable error codes, actor reference, outcome, and timestamp. Keep fixtures
fictional and avoid storing full document bodies, secrets, or unnecessary
personal information.

A rejection event written inside the rejected transaction will roll back with
it. Specify how an event is recorded after rollback or through a separate sink,
including crash windows and audit-write failure. The example must not claim
lossless or tamper-proof auditing without a separate implementation and tests.
Business rows stay unchanged on rejection; the intended audit row may still be
created. An audit failure must never convert rejection into an accepted write.

Provide an English walkthrough with setup, actual commands, input fixtures,
expected outcomes, row-before/row-after comparisons, and audit inspection. Keep
successful runs, rejected runs, and unexecuted scenarios clearly distinguished.
The walkthrough is complete only when another developer can reproduce it.

## 6. Independent review and pilots

Prepare an invitation for AI Lounge participants and Django teams once the
example is reproducible. Outreach and independent runs have not been completed
by this roadmap update. Obtain permission before publishing participant reports
or document samples; prefer redacted or synthetic reproductions.

Record the tested revision, environment, adapter, expected/actual outcome,
reproduction, and limitations for each pilot. Prioritize repeated problems with
document import, field presence, normalization, and approval/persistence
boundaries. Consider a separate public testing API only after independent cases
demonstrate a recurring need and a stable shared contract. First-party application
use alone does not establish that demand.

## Reproduce the existing baseline

Run these commands from a Nova repository checkout with the merged PATCH tests.
They exercise the existing baseline, not the planned importer or approval API.

```bash
uv sync --locked --all-extras --dev
uv run --locked pytest -q --tb=short -W error::pytest.PytestWarning \
  tests/patch_contracts tests/ecosystem tests/architecture tests/typing \
  tests/query/test_drf_compiler.py
```

For the targeted PostgreSQL run:

```bash
docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml \
  up -d --wait postgres \
&& uv run --locked pytest -q --tb=short \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning \
  tests/patch_contracts \
  tests/ecosystem/test_drf_runtime.py \
  tests/ecosystem/test_drf_boundaries.py \
  tests/ecosystem/test_drf_integration.py \
  tests/query/test_drf_compiler.py
```

Use the [testing guide](testing.md) for the full service-backed suite and coverage.
For documentation changes:

```bash
uv run --locked --with-requirements docs/requirements.txt mkdocs build --strict \
&& git diff --check
```

## Release boundary

**0.6.5 is the intended next PyPI release**, prepared separately after selecting
the merged and verified scope. Completed PATCH regressions and documentation
can be described as completed; the remaining milestones stay planned until
their own tests and evidence exist. This workstream does not itself change
runtime behavior, dependency versions, or Nova's Beta status.

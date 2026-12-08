# Batch Validation & Approval Contract

**Status: Regression, Cross-Adapter and Persistence Safety contracts are verified
in the repository's test application, including PostgreSQL. Approval, rejection
audit and independent pilots remain planned.**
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
input adapters. The original 0.6.5 fixture starts with an EUR default and explicitly
saves USD. The 0.6.6 extension adds 13 cases to that same domain, bringing
`tests/patch_contracts` to 46 passing SQLite cases. It replaces the default after
committed creation and repeats PATCH requests. The author subsequently reported
**46 passed in 1.63s on PostgreSQL, with no skips**, using
`tests.example_project.settings_postgres` and warnings-as-errors for
`pytest.PytestWarning`. This is the focused regression suite, not a new full-suite
or coverage measurement. It closes this stage's PostgreSQL acceptance gate.

Single-row rejection tests do not prove batch atomicity, explicit rollback of
earlier writes, or concurrency safety.

## 1. Regression Contract

The 0.6.6 tests extend the existing fixture rather than create a second
invoice contract. The implemented sequence is:

1. Start with a counted USD creation default, create and commit an invoice
   using that default, and record its initial call count.
2. Replace the USD creation default with a separately instrumented EUR factory. Keep the
   Django field/default cache and any compiled schema default binding consistent
   with this test configuration; changing metadata alone must not leave a stale
   callable in the test. Restore all changes in fixture cleanup.
3. Apply the same PATCH twice, changing a different field and omitting currency.
4. Read every stored column again after each request and inspect the complete
   candidate passed to the real validators. Run the same tests on PostgreSQL
   using the command below to verify the required persistence backend.

Acceptance: both requests succeed; USD and all omitted fields remain unchanged;
the new default factory has zero calls; the updated field has the expected
value after each request. After these assertions, a separate control create must
produce EUR and call the new factory once, proving that the changed default is
active. Repeat the null/omission rejection controls.

The HTTP scenarios use `transactional_db`, assert that no outer test transaction
is active, and observe a real `on_commit` callback after the initial POST.
Both public serializer imports run the same scenarios. After switching defaults,
tests cover an omitted note, explicit nullable null, rejected non-nullable null,
field and cross-field failures, and save-time `Model.clean()` rejection. Each
request is repeated and each database state is checked separately.

`invoice_default_switch` changes the Django field's default, clears its cached
`_get_default`, changes the Pydantic field's factory, and rebuilds the compiled
schema. A separate domain test warms both paths, checks nested replacement, and
raises an exception to verify restoration. This mutation is test scaffolding,
not a public API for changing schemas at runtime.

Focused verification:

```bash
uv run --locked pytest -q --tb=short -W error::pytest.PytestWarning tests/patch_contracts

docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml \
  up -d --wait postgres \
&& uv run --locked pytest -q --tb=short \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning tests/patch_contracts
```

The focused PostgreSQL run above completes this acceptance gate. The earlier
101-test PostgreSQL result predates this extension; counts from these overlapping
suites must not be added. Each PR still requires its own CI before merge.

Repeated assignment of the same field value establishes the tested record-state
behavior. It does not by itself promise exactly-once audit events, notifications,
or other external effects.

## 2. Cross-Adapter Validation Suite

The 0.6.6 [Cross-Adapter suite](cross-adapter-validation.md) implements one
synthetic invoice domain and three explicit test entry points. It adds 60 cases,
including 30 scenarios each run through all three paths. The 106-case combined
PATCH suite and 350-case targeted suite pass on SQLite. The author reported
106 passed in 3.75s on PostgreSQL, without skips. PR #87 merged this work;
its green baseline is recorded in the [persistence guide](persistence-safety.md).
These are overlapping counts.

The implementation's declared boundaries are:

| Entry point | Responsibility before the shared domain decision |
|---|---|
| Document import | Parse a declared fixture format, preserve absent fields versus explicit null, and record source row/document identity. Initially use structured fictional data; OCR/LLM extraction is a separate concern. |
| Domain service | Accept a typed create/update command, load the existing record when needed, and apply the same normalization and validation policy. |
| DRF | Decode transport input, preserve the sparse write set, perform HTTP-specific checks, and hand the corresponding command to the shared policy. |

The normalized command specifies operation kind,
record identity, expected revision, supplied-field set, typed values, and
schema/policy version. The current fixture permits only `expected_revision=None`;
revision enforcement is a later persistence/approval concern. Creation defaults belong only to a declared creation
policy. An omitted update field must not become a defaulted write. Explicit
null must remain explicit, and permitted coercions must be documented.

The shared scenario matrix covers valid create/update, omission, null,
blank strings, decimal normalization and precision, invalid currency, cross-field
rules, invalid existing state, and a corrected update. For equivalent normalized
commands, tests compare the acceptance decision, coarse domain error categories and
field paths, and the persisted business values. HTTP status codes, malformed
document syntax, authentication, and transport error envelopes may differ.

Nova's current generated DRF adapter validates the Pydantic candidate but does
not automatically persist every Pydantic transformation. The fixture normalizes
declared values before DRF validation; its service persists validated values only
for supplied update fields. These are application-owned policies, not new Nova
runtime behavior. Document import delegates to that service, while HTTP exercises
the generated serializer and ORM. See the [suite](cross-adapter-validation.md)
and [existing DRF contract](drf.md).

## 3. Persistence Safety

Implemented in the [test-only persistence service and suite](persistence-safety.md):
34 new cases, including six PostgreSQL-only contention cases. The combined
contract suite passes 140 cases on PostgreSQL 17.12 with no skips. The release
commit still needs its own configured PostgreSQL 16 CI run.

The example adopts **all-or-nothing batch persistence**. A later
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

The implementation locks existing rows before reading, merging, validating and
saving. Batch targets are locked in sorted primary-key order. A unique batch ID
and fingerprint bind normalized commands, presence, order and provenance to a
receipt committed with the invoice changes. Identical retries return original
IDs without another application; changed content with the same ID is rejected.
This is an application-owned single-database policy, not approval or an automatic
property of Nova's DRF adapter. `on_commit` observers are not a durable outbox.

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
They exercise repository test fixtures, including the single-document
adapter where present, not a public importer or approval API.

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

The **0.6.6 release scope** includes repeated PATCH, cross-adapter validation,
and the application-owned Persistence Safety example with its tests and docs.
Approval snapshots, rejection auditing and independent pilots remain planned.
The installed Nova runtime gains no public batch-validation or approval API.
Runtime behavior, dependency versions, and **Beta** status remain unchanged
from 0.6.5. The harness is available from the source repository, not the wheel.

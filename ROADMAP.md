# Django Nova Roadmap

This roadmap tracks verified work and remaining validation tasks. It does not
assign release maturity or production readiness from coverage percentages.

For coverage measurements, see [STATUS.md](STATUS.md), generated from
`coverage.xml`. A passing test suite and line coverage describe different aspects
of verification; neither establishes complete API coverage.

## Verification baseline

Baseline reviewed on **2026-12-07**: commit
[`5e7aa64`](https://github.com/Artem7898/django-nova/commit/5e7aa649622f8cda5aabea93b99d58c577d6a5a8),
which merged [PR #83](https://github.com/Artem7898/django-nova/pull/83).
Both [Run Tests](https://github.com/Artem7898/django-nova/actions/runs/47892682321)
and [Docs & Status](https://github.com/Artem7898/django-nova/actions/runs/47892682435)
completed successfully for that exact commit. These are fixed historical links;
each subsequent change still needs its own CI results.

The PATCH contract added 33 cases. The author reported **275 passed** in the
combined targeted suite and **101 passed** in the PostgreSQL PATCH/DRF suite,
with clean Pyright, Ruff, formatting, and whitespace checks. Those suites overlap
and are not full-suite totals. The earlier 720-test snapshot is superseded as
the roadmap's baseline; coverage remains recorded separately in `STATUS.md`.

Nova is already used in the author's `ai-agents-platform` project. The
[adoption record](docs/adoption.md) distinguishes verified source integration
and author-reported application use from independent pilot evidence.

## Verified work

| Area | Confirmed behavior | Limits of this verification |
|---|---|---|
| Field compilation | MRO-based type lookup; fallback to `Any`; Decimal and UUID mappings; decimal digit constraints | Fallback to `Any` does not enforce a specialized field type. Full Django/Pydantic equivalence for all values is not established. |
| Field defaults | Callable defaults are evaluated per Pydantic instance when omitted; generated datetime fields may be omitted | Database-generated defaults and all primary-key configurations need separate contracts. |
| PATCH field presence | A shared invoice fixture distinguishes omission, explicit null, and blank; an unrelated PATCH preserves stored USD when the creation default is EUR; rejected updates leave the tested row unchanged. The 0.6.6 extension adds a committed USD creation, a live default switch, and repeated PATCH controls. | The 46-case sequential regression passes on SQLite and PostgreSQL. Import and persistence have their own contracts below; approval remains planned. |
| Scalar serialization | Schema whitelist; generated-schema exclusions; file names serialized as strings; unrelated M2M fields are not accessed | This does not establish nested M2M or reverse-relation support. |
| Nested foreign keys | Nested schema serialization supports the tested `asave()` scenario with an existing author supplied by ID | Unloaded relations may trigger synchronous SQL. Direct calls from async contexts require separate handling. |
| Validation configuration | `strict_validation=False` skips Pydantic while retaining Django validation; field errors stop later stages | Two lifecycle entry points remain to be compared before consolidation. |
| Query planning | Manager binding and the previously failing `.auto()` integration tests pass | Passing these tests is not a benchmark or proof of optimal query plans for every schema. |
| TypedField | Inner-field initialization, copied basic options, and tested delegation pass | Migration reconstruction and complete conversion/validator delegation need further checks. |
| Public exports | Cache and typed ORM exports resolve correctly; package imports remain lazy | Importing model objects themselves still requires an appropriately initialized Django environment. |
| Cache and tasks | Cache/task tracing tests exist; the reported full suite passes | Backend durability, shutdown semantics, failure recovery, and performance require their own evidence. |

## Batch Validation & Approval Contract

Status: **Regression and Cross-Adapter contracts verified; Persistence Safety
implemented and verified as a test application; approval and audit planned**.
The [detailed contract and acceptance matrix](docs/batch-validation-approval.md)
defines scope, runnable baseline commands, and the evidence required at each step.

| Stage | Status | Acceptance criterion |
|---|---|---|
| Regression Contract | Completed for the tested sequential scenarios | Create and commit an invoice using its USD default, replace the active Django/Pydantic defaults with a counted EUR factory, and repeat the same PATCH twice. Both reads retain USD, updates make zero EUR-default calls, and a subsequent control create uses EUR once. |
| Cross-Adapter Validation Suite | Test-only implementation verified on SQLite and PostgreSQL | 30 scenarios execute through document import, a typed service, and real DRF HTTP. The author reported 106 passing PostgreSQL contract cases; see the [suite and limits](docs/cross-adapter-validation.md). |
| Persistence Safety | Test-only implementation; 140 combined PostgreSQL cases pass, including 34 new cases | Rollback after actual writes, atomic batches and durable retry receipts, and six coordinated PostgreSQL contention cases. See the [application-owned lock policy and limitations](docs/persistence-safety.md). |
| Batch approval | Planned | Approval binds an authorized reviewer to an immutable batch revision and target record versions; stale, modified, revoked, and replayed approvals cannot apply unintended writes. |
| Audit example and documentation | Planned | An English walkthrough and fictional invoice app reproduce accepted/rejected outcomes; a rejection event remains inspectable without persisting rejected invoice changes. |
| Independent review and pilots | Planned | Invite AI Lounge participants and Django teams, collect consented reproducible cases, and consider a public testing API only after independent pilots establish a recurring need. |

- [x] Record the merged PATCH suite and its exact green CI baseline.
- [x] Document first-party use in `ai-agents-platform` with pinned source evidence.
- [x] Extend the regression with a changed default, two identical PATCH requests, and an EUR control create.
- [x] Verify the repeated-PATCH regression on PostgreSQL: the author reported 46 passed in 1.63s, with no skips.
- [x] Add test-only document import and a domain service around one shared sparse command contract.
- [x] Define and test normalization, presence, create/update, and coarse error categories/paths across the three entry points on SQLite.
- [x] Confirm Cross-Adapter on PostgreSQL (author: 106 passed) and record the green PR #87 merge baseline in the persistence guide.
- [x] Test rejected updates, rollback after writes, batch failure positions, replay identity, and coordinated PostgreSQL writers.
- [ ] Specify preview, approval, revalidation, version checks, and idempotent apply behavior.
- [ ] Add a synthetic rejection-audit example and a reproducible English walkthrough.
- [ ] Gather independent pilot evidence before proposing a stable public testing API.

The **0.6.6 release scope** includes the completed repeated-PATCH, Cross-Adapter
and Persistence Safety repository contracts and documentation. These examples
do not add a public importer, batch API or automatic DRF transaction policy.
Approval, rejection audit and independent pilots remain planned. Publication
requires CI for the release commit; Nova retains its **Beta** classifier.

## Remaining work

The earlier unchecked items below retain their historical scope and need
individual review against current code. An unchecked item is not, by itself,
evidence that the capability is absent today.

### Tracing

- [ ] Make tracing decorators keep spans open across awaited coroutine execution.
- [ ] Test exception propagation from async functions inside spans.
- [ ] Define and test behavior when telemetry operations themselves fail.
- [ ] Review existing tracing tests before changing exception behavior.

### Serialization and validation

- [ ] Define nested M2M and reverse-relation serialization contracts.
- [ ] Test query counts and unloaded relations for nested serialization.
- [ ] Test recursive-schema termination and nesting limits.
- [ ] Compare `validation.lifecycle` and `validation.unified`, including their exception contracts.
- [ ] Verify complete TypedField migration, conversion, and validator behavior.
- [ ] Check Decimal edge cases against Django validation before claiming semantic equivalence.

### Documentation and reporting

- [ ] Apply and validate the revised status generator against freshly generated coverage XML.
- [ ] Remove coverage-derived readiness labels and unsupported guarantees from documentation.
- [ ] Document `await engine.start()`, `await engine.stop()`, and decorator enqueue semantics.
- [ ] Document that `@nova_task()` uses the shared engine returned by `get_engine()`.
- [ ] Add sync and async `nova_span()` examples and document current decorator limitations.
- [ ] Verify documentation links and build the documentation site.

### Benchmarks

- [ ] Initialize Django before importing Nova model classes in the pyperf script.
- [ ] Separate model construction, schema validation, and serialization measurements.
- [ ] Avoid interpreting different operations as equivalent overhead baselines.
- [ ] Guard standalone benchmark execution and restore the previous GC state on exit.
- [ ] Publish benchmark environment, commands, and raw results alongside conclusions.

### Ecosystem integrations

- [ ] Review DRF, FastAPI, and GraphQL contracts and current coverage reports individually.
- [ ] Record concrete supported scenarios and limitations for each integration.
- [ ] Assess release readiness using behavior, compatibility, and operational evidence.

No integration is labeled untested solely because an earlier table listed 0%
coverage. Update this roadmap when the relevant implementation and verification
have been reviewed.

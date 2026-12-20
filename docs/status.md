# Project status

[STATUS.md](https://github.com/Artem7898/django-nova/blob/main/STATUS.md) is generated
from a coverage XML snapshot. The README badge and STATUS summary use line
coverage. The terminal report with branch coverage combines lines and branches,
so its percentage can differ.

Coverage is evidence of executed code, not proof of correctness or API stability.
`Miss` counts unexecuted statements, `BrPart` counts partially covered branches,
and pytest's `skipped` count refers to test cases. A full service run and a local
SQLite run may execute different sets of tests.

Use the [verification guide](testing.md) to refresh the report and interpret skips.
Keep the source revision, command, dependency versions, and coverage XML together.

The 0.7.1 release checks used CPython 3.12 with PostgreSQL, Redis and
Memcached. **2,906 tests passed** with no failures or skips. Coverage reached
**92.60%** of lines (4,465 of 4,822) and **83.83%** of branches (1,363 of
1,626). Combined coverage was **90.38%**.

При проверке версии 0.7.1 на CPython 3.12 с PostgreSQL, Redis и Memcached
прошли **2 906 тестов** без ошибок и пропусков. Покрытие строк составило
**92,60%** (4 465 из 4 822), ветвей — **83,83%** (1 363 из 1 626).
Общее покрытие составило **90,38%**.

To reproduce the snapshot, start the three services and run the
[full verification commands](testing.md). These commands also check the
generated status and the README badge.

## Completed stages

- Serialization/GC diagnostic tooling: isolated serialization, lifetime and
  instance-hint controls; process-environment and plugin comparisons; object
  inventories; explicit full-collection probes; and the
  [completed preparation comparison](gc-preparation.md#recorded-results-2026-10-28).
  The final run reproduced different full-collection schedules after nearly
  identical young-generation event counts. These observations do not identify
  the internal trigger mechanism or justify a production GC policy change.
- Documentation and the reproducible dogfooding demo: executable demo tests and
  a successful strict documentation build.
- [Context semantics](context.md): nested restoration, async isolation,
  exceptions, cancellation, and logging failure contracts. The focused suite
  measures 100% combined line-and-branch coverage for `nova.core.context`, above
  the 85% target. This is a module-level result, not whole-project coverage.
- [DRF adapter](drf.md): real serializer/ORM creation and updates, partial updates,
  defaults, field rules, foreign keys, uploads, validation errors, and viewset
  integration. The focused SQLite suite measures 94% combined line-and-branch
  coverage, above the 85% target; the full service run confirms 94%.

## Remaining work order

1. Keep the internal cause of the observed full-GC scheduling difference as an
   open research question. The completed diagnostic stage and its limitations
   are recorded; no production serialization or GC change is inferred.
2. Confirm GraphQL API stability before expanding runtime integration tests.

Update CHANGELOG as each stage closes. Keep new work under `Unreleased` until an
actual release includes it. The targets for Context and DRF complement behavioral
checks; they do not replace them.

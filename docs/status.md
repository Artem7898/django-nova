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

The 0.7.6 release checks used CPython 3.12 with PostgreSQL 16, Redis 7 and
Memcached 1.6. **4,151 tests passed** with no failures or skips. Coverage reached
**97.25%** of lines (6,192 of 6,367) and **91.73%** of branches (2,174 of
2,370). Combined coverage was **95.75%**.

При проверке версии 0.7.6 на CPython 3.12 с PostgreSQL 16, Redis 7 и Memcached 1.6
успешно выполнен **4 151 тест**. Ошибок и пропусков нет. Покрытие строк составило
**97,25%** (6 192 из 6 367), ветвей — **91,73%** (2 174 из 2 370).
Общее покрытие составило **95,75%**.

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
  integration. The many-to-many checks cover submitted integer keys,
  explicit save overrides and unchanged links after a rejected update.

## Remaining work order

1. Keep the internal cause of the observed full-GC scheduling difference as an
   open research question. The completed diagnostic stage and its limitations
   are recorded; no production serialization or GC change is inferred.
2. Confirm GraphQL API stability before expanding runtime integration tests.

Update CHANGELOG as each stage closes. Keep new work under `Unreleased` until an
actual release includes it. The targets for Context and DRF complement behavioral
checks; they do not replace them.

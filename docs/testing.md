# Development and verification

Run commands from the repository root. Start from the committed dependency set:

```bash
uv sync --locked --all-extras --dev
```

## Local checks

```bash
uv run --locked pyright src/nova \
&& uv run --locked ruff check . \
&& uv run --locked ruff format --check . \
&& uv run --locked pytest -q -rs \
&& git diff --check
```

The default Django settings use SQLite. Tests requiring PostgreSQL or explicitly
configured remote services may skip. `-rs` prints their reasons; the existence of
a running container alone does not select an integration fixture.

Pyright respects the repository's exclusions and exceptions. A clean run is not
a claim that every module is checked with unrestricted strict typing.

CI runs SQLite on Python 3.12 and 3.13 and checks formatting with Ruff.
A separate Python 3.12 job runs the isolated example with the lowest resolvable
direct runtime dependencies. That job checks compatibility only. Use the locked
environment for normal development and the latest security patches for deployment.

The PostgreSQL job collects the full suite again using the same Django settings.
It compares every test class and name in JUnit, including parameter IDs and
repeated cases. A filtered run, duplicate in place of a missing test, failure or
skip fails this check. A known failure must run and match an unconditional
`xfail(strict=True, raises=..., reason=...)` by test ID and reason. An
unexpected pass fails the job. The same command verifies `STATUS.md` and the README
badge against the service run's `coverage.xml`. Refresh both from a complete
service run when coverage changes.

В задании PostgreSQL проверка повторно собирает весь набор тестов с теми же
настройками Django. Состав отчёта JUnit должен совпасть по именам классов,
тестов, параметрам и числу повторений. Выборочный запуск, замена пропущенного
теста дубликатом, ошибки и пропуски не проходят проверку. Известный дефект
должен воспроизводиться в тесте с безусловной меткой
`xfail(strict=True, raises=..., reason=...)`. Идентификатор теста и причина
в отчёте должны совпадать с объявленными. Неожиданный успех такого теста
останавливает проверку. Эта же команда
сверяет `STATUS.md` и бейдж README с файлом `coverage.xml`. При изменении
покрытия обновляйте оба файла по результатам полного прогона с сервисами.

## Full service run and coverage

The development checkout uses PostgreSQL on `55432`, Redis on `56379`, and
Memcached on `51211`. The following command needs both compose files and the
development dependencies, including `psycopg`, `redis`, and `pymemcache`:

```bash
docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml \
  up -d --wait postgres redis memcached \
&& NOVA_TEST_REDIS_URL=redis://127.0.0.1:56379/0 \
  NOVA_TEST_MEMCACHED_SERVER=127.0.0.1:51211 \
  uv run --locked pytest -q -rs \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning \
  --tb=short --junitxml=test-results.xml \
  --cov=src/nova \
  --cov-branch \
  --cov-report=term-missing \
  --cov-report=xml:coverage.xml \
&& uv run --locked python scripts/check_service_tests.py test-results.xml \
&& git diff --check
```

Use the disposable test services for this command. Prefixing a command with
environment variables sets them only for that process. Repeat the prefixes for
the next pytest invocation, or export them deliberately in that shell.

If a service or optional dependency is missing, inspect `-rs` before describing
the run as complete. An explicitly configured but unavailable integration service
should be fixed rather than counted as successful coverage. A coverage percentage
does not reveal the number or reason of skipped tests.

After the run, stop the test services:

```bash
docker compose -p nova-orm-tests \
  -f compose.test.yaml -f compose.memcached.test.yaml down
```

## Refresh status from the same snapshot

The PostgreSQL job archives `coverage.xml` under the tested commit SHA with
Redis and Memcached enabled. The SQLite documentation build leaves the
checked-in report and badge unchanged. To check a snapshot, use the service
artifact for the same revision and run both commands before regenerating files.

```bash
uv run --locked python scripts/generate_status.py --check &&
uv run --locked python scripts/update_badge.py --check
```

After the coverage command succeeds, use that XML to update both generated files:

```bash
uv run --locked python scripts/generate_status.py --write \
&& uv run --locked python scripts/generate_status.py --check \
&& uv run --locked python scripts/update_badge.py --write \
&& uv run --locked python scripts/update_badge.py --check
```

`STATUS.md` and the badge use XML line coverage. Coverage.py's terminal combined
line-and-branch figure may differ. `Miss` counts unexecuted statements, `Branch`
counts branch destinations, and `BrPart` counts partially covered branches;
these are not skipped tests. See [coverage.py's branch coverage explanation](https://coverage.readthedocs.io/en/latest/branch.html).

Keep the command, Git revision, dependency versions, and XML with the result.
The status script verifies correspondence to the supplied XML and source
inventory, not source-content freshness. Run coverage again after source changes.

## Demo and documentation

```bash
uv run --locked python -m examples.dogfooding \
&& uv run --locked pytest -q tests/docs/test_dogfooding_demo.py \
&& uv run --locked --with-requirements docs/requirements.txt mkdocs build --strict
```

Documentation dependencies are pinned separately from application dependencies.
`--with-requirements` supplies them for this invocation. MkDocs checks the site
navigation, local page links, and included example source. Strict mode fails on
warnings. For a local preview:

```bash
uv run --locked --with-requirements docs/requirements.txt mkdocs serve
```

See [MkDocs configuration](https://www.mkdocs.org/user-guide/configuration/) and
[uv script dependencies](https://docs.astral.sh/uv/guides/scripts/) for these options.

The documentation workflow builds and uploads the site with read-only repository
access. Only a push to `main` runs the separate **deploy** job with write access.
It downloads the same run's `docs-site` artifact and publishes it without rebuilding.
In **Actions → Docs & Status**, inspect **build** for MkDocs errors and **deploy**
for publication errors. A skipped deployment on a pull request is expected.
Confirm the published URL under **Settings → Pages** after merging.

## Release checks

Publishing a GitHub release reruns the test workflow on the release commit.
Only after those jobs pass does the build job create distributions with the
locked build tools. For a local check, start with an empty `dist/` directory
and the locked development environment. Substitute your release tag below.

```bash
uv run --locked python -m build --no-isolation
uv run --locked python scripts/check_release.py v0.7.4
uv run --locked twine check --strict dist/*
```

The tag, project version, filenames and embedded metadata must agree. The
publication job receives only the checked artifact and requests the OIDC token
for PyPI. Keep the action commit IDs and uv version in all workflows up to date
when refreshing the development toolchain.

## Benchmarks and scripts

The SQLite tables in `benchmarks/results/REPORT-local-sqlite.md` are historical.
The raw data identifies source hashes but has no Git revision. For a new
comparison, run `uv run --locked pytest -q -s benchmarks/queryset_cache_cost.py`
at each clean, pinned revision with the same database, cache servers, versions
and benchmark settings. Set both service variables from the full run and
choose a new `NOVA_BENCH_OUTPUT` JSON file per run. Retain the raw samples and
check the recorded Git SHA, source hashes, `configuration` and `complete` flag
before comparing the same rows, operations and backends.

The default test path is `tests`; workload benchmarks run explicitly:

```bash
NOVA_TEST_REDIS_URL=redis://127.0.0.1:56379/0 \
NOVA_TEST_MEMCACHED_SERVER=127.0.0.1:51211 \
NOVA_MIX_OUTPUT=/tmp/nova-cache-workload.json \
uv run --locked pytest -q -s \
  --ds=tests.example_project.settings_postgres \
  -W error::pytest.PytestWarning --tb=short \
  benchmarks/queryset_cache_workload.py
```

Do not add coverage to latency measurements. Keep timing, full diagnostics, and
GC-only diagnostics in separate processes with the same workload and GC settings.
Report actual hit rate after invalidation and writes per read count, not an
invented requests-per-second workload.

For ordinary scripts, linting and tests serve different purposes. `pytest scripts`
only collects matching test modules; it does not execute every script as a test.
Run script regression tests from `tests`, and use explicit commands for scripts
that generate status, reports, or benchmark results.

### Isolated serializer and GC experiment

Use this experiment to distinguish allocations during deserialization from those
during serialization and result validation. It calls Nova's native
`PickleSerializer` directly. PostgreSQL prepares the same fixture data used by
the cache benchmarks; no cache backend or network client is created. All SQL,
including lazy relation access, is rejected after preparation.

First check the experiment's behavioral contracts:

```bash
uv run --locked pytest -q tests/benchmarks/test_serializer_gc.py \
&& uv run --locked ruff check \
  benchmarks/serializer_gc.py scripts/run_serializer_gc.py \
  tests/benchmarks/test_serializer_gc.py \
&& uv run --locked ruff format --check \
  benchmarks/serializer_gc.py scripts/run_serializer_gc.py \
  tests/benchmarks/test_serializer_gc.py \
&& git diff --check
```

Run the PostgreSQL matrix without coverage, a debugger, profiling or tracemalloc:

```bash
docker compose -p nova-orm-tests -f compose.test.yaml \
  up -d --wait postgres \
&& uv run --locked python scripts/run_serializer_gc.py \
  --settings tests.example_project.settings_postgres \
  --rows 100 --operations 400 --warmups 5 --repeats 4 \
  --output-dir /tmp/nova-serializer-gc
```

The output directory must be new. Choose a different name for subsequent runs;
the launcher never overwrites results. It launches 64 sequential processes:
2 operations × 2 model graphs × validation on/off × 2 experiment modes ×
4 repeats. Execution order is shuffled with a recorded seed. Each process runs
one variant and one repeat, so results from earlier variants cannot accumulate
in that interpreter. Each worker prepares a disposable test database; do not run
another test process against that same database concurrently.

| Dimension | Variants and meaning |
| --- | --- |
| Operation | `loads`: restore the same prebuilt bytes each time; `dumps`: serialize the same already materialized model list each time |
| Model graph | `plain`, `prefetch_related("tags")`; both use the same row counts and fixture values |
| Validation | `loads`: project IDs, titles and loaded tag names; `dumps`: compare bytes with the reference payload, without calling `loads` |
| Mode | `timing`: natural GC and primitive observations; `lifetime`: weak references and explicit `gc.collect(2)`, with no call-latency samples |

Validation-off skips **per-operation** validation. Timing workers still perform
one untimed correctness preflight, then the configured warmups. Loaded results
are deleted after every call; serialized byte results are also deleted. A
`dumps` worker retains its input model graph throughout the loop, as required for
repeated serialization, and checks it again after timing.

Call latency includes only the native `loads` or `dumps` call. Preparation,
validation and result disposal are outside that interval. Validation has its own
timestamps and can influence subsequent natural GC. The GC callback observes
the entire loop, including disposal and gaps between calls. Reports retain every
collection's generation, duration and collected/uncollectable counts, not only
collections intersecting slow calls. Preparation and warmup have separate GC
scopes. These are observed timings; the callback and primitive sample records
still have an allocation cost.

The terminal prints each worker's call mean/p95, validation mean, whole observed
loop duration and collection counts for generations 0/1/2. Validation means are
reported separately from call means. Whole-loop duration includes validation,
disposal and observation overhead; it is not pure serializer time. The manifest
also retains the complete per-generation object counts for each repeat.

Timing mode never calls `gc.collect`, changes thresholds, freezes GC or builds
weak-reference graphs. Lifetime mode runs in its own processes, records live
models and cached relation QuerySets before and after dropping results, and
performs explicit collections. With validation enabled, it keeps the primitive
validation projection alive during the first release check. These lifetime
results distinguish collectible graphs from continued retention at that
checkpoint; they are not latency measurements or proof against every leak.

The output contains `manifest.json` with per-repeat summaries, a JSON report and
a log for every worker. Check `complete: true` in both the manifest and worker
reports. Failure stops the launcher and preserves an incomplete manifest with
the relevant log. The launcher verifies matching source hashes, environment and
GC policy across workers. Keep the entire output directory with the Git revision.

Compare call means, medians, p95/p99 and the four within-process blocks **per
repeat**. Also compare total GC collections and collected objects, not only GC
overlap with call latency. `validation_overlap_ns` is part of
`outside_operation_ns`; do not add them as disjoint durations. GC counts are
process-wide, and collected objects include interpreter/Django temporaries, not
only the weakly observed models. Sparse gen-2 observations need more operations
or repeats before drawing conclusions.

Filter the matrix with `--mode timing`, `--operation loads`, `--scenario plain`
or `--validation off`. To check the launcher quickly without PostgreSQL:

```bash
uv run --locked python scripts/run_serializer_gc.py \
  --settings tests.example_project.settings \
  --rows 2 --operations 12 --warmups 1 --repeats 1 \
  --output-dir /tmp/nova-serializer-smoke
```

This SQLite run checks execution and report structure. Use the full PostgreSQL
matrix on the original measurement host for performance comparisons.

### Controlled instance-hint experiment

The opt-in `--hint-comparison` matrix isolates the back-reference from a cached
tag QuerySet's `_hints["instance"]` to its parent Article. It requires
`--operation loads --scenario prefetch_related`; it does not change the original
64-worker serializer matrix unless explicitly selected.

Both arms perform identical preparation: materialize two independent graphs
from the same database rows, preserve the original, and remove only the instance
hint from the control graph's cached tag QuerySets. The original payload is
checked for byte equality after this edit. All concrete Article/Tag fields,
database aliases, model state and ordered loaded tag memberships must match,
including after both payloads are deserialized. Unexpected or shared hint
structures fail the experiment. Public `tags.all()` reads and every serializer
round trip run under a SQL rejection guard after database materialization.

Preparation returns only the chosen bytes, primitive expectations and proof
metadata. Both graphs and temporary QuerySets leave scope before warmup. No
explicit collection, weak-reference graph, serializer wrapper or GC policy
change is introduced in timing workers. Preparation and warmup collections are
reported separately from the loop. They can affect the natural collector's
starting state; inspect all scopes rather than treating preparation as absent.

Check the experiment before the diagnostic run:

```bash
uv run --locked pytest -q tests/benchmarks \
&& uv run --locked ruff check . \
&& uv run --locked ruff format --check \
  benchmarks/serializer_gc.py benchmarks/serializer_hint_graph.py \
  scripts/run_serializer_gc.py scripts/summarize_serializer_gc.py \
  tests/benchmarks/test_serializer_hint_gc.py \
&& git diff --check
```

Use a new persistent result directory on the original PostgreSQL measurement
host. Redis and Memcached are not used by this isolated serializer experiment:

```bash
set -o pipefail
report_dir="$HOME/nova-reports/serializer-hints-$(date +%Y%m%d-%H%M%S)"
docker compose -p nova-orm-tests -f compose.test.yaml up -d --wait postgres \
&& uv run --locked python scripts/run_serializer_gc.py \
  --settings tests.example_project.settings_postgres \
  --operation loads --scenario prefetch_related --hint-comparison \
  --rows 100 --operations 400 --warmups 5 --repeats 4 \
  --output-dir "$report_dir" \
&& uv run --locked python scripts/summarize_serializer_gc.py \
  "$report_dir" --slow-ms 20 --json "$report_dir/analysis.json" \
  | tee "$report_dir/analysis.txt"
```

This launches 32 sequential fresh processes: original/control × validation
off/on × timing/lifetime × four repeats. The analyzer requires complete pairs
and identical semantic proof for each pair. Old reports without a hint variant
remain supported. Use `--settings tests.example_project.settings` for SQLite
verification, not as a substitute for the PostgreSQL measurement.

Compare per repeat, with validation modes kept separate:

- All generation 0/1/2 counts, collected/uncollectable objects and GC durations,
  including events outside slow calls. With equal operation counts, compare
  gen-2 collections per 400 operations, not just raw counts across unequal runs.
- `loads` mean/p99 and calls over 20 ms, plus their gen-2 overlap. A small number
  of pauses can disappear from p99; retain slow counts and the raw intervals.
- The additional `loads+validation+disposal` interval and entire loop duration.
  Breaking a cycle can move deallocation cost into reference-counted disposal
  immediately after `del result`. Faster `loads` alone would miss that cost.
  GC's `other` bucket includes disposal and observer work; it is not added to
  the call/validation buckets a second time.
- Lifetime graph nodes, cyclic components, downstream models and weakref
  survival before/after the separate explicit collection. Equal model values
  alone would not establish that object ownership is comparable.

Lifetime and timing are separate processes. Graph edges are a projection of
known ORM caches, not the complete interpreter reference graph; collection
counts are process-wide. A control that loses the observed cycles and reduces
GC pauses supports a contribution from this edge under this workload, without
proving that all allocations or all production GC delays come from it.

**Diagnostic only:** Django uses instance hints for database routing. Equal
already-loaded reads do not establish safety for routing, cache misses, writes
or arbitrary related managers. No production serializer/cache code is changed.

## Serializer process environment

The next isolated comparison runs identical prefetched payloads and measurement
code in adjacent minimal Django and pytest processes, reversing their order by
repeat. See [Serializer process environment](serializer-environment.md) for the
matrix, previous-payload verification and empty generation-2 pause analysis.

## GC object inventories

Inspect startup and post-warmup heap composition in separate terminal diagnostic
workers. See [GC object inventories](gc-inventory.md) for generation/type tables,
observer boundaries, reference validation and the 40-process comparison.

## Pytest plugin profiles

Compare the current autoloaded third-party plugins with explicit pytest-django
in adjacent fresh processes. See [Pytest plugin profiles](pytest-plugin-profile.md)
for verified plugin registration, separate timing/inventory workers and the
72-process matrix using the preceding experiment's fixed payloads.

## Explicit full-GC probes

Separate the duration of one full collection from automatic collection frequency.
See [Explicit full-GC probes](full-gc-probe.md) for the 16-process comparison,
untimed preparation, measured `gc.collect(2)`, GC state restoration and separate
empty/nonempty summaries. The existing `loads()` latency experiment is unchanged.

## Preparatory collection and automatic GC

Compare the same automatic read loop after warmup with no explicit collection
or one `gc.collect(2)`. See [Preparatory collection](gc-preparation.md) for
adjacent pairs within each profile, the 32-process matrix, full GC accounting
and zero-based event positions. Preparation stays outside read latency.

## Runtime security baseline

The lock covers Django 5.2.20, sqlparse 0.6.1, optional integrations and
development tools. CI uses the same uv version as the lock. When upgrading uv,
check that the pinned setup-uv action includes checksums for that release.
Run `uv sync --locked --all-extras --dev` after pulling the changes.
Use `uv audit --locked --no-dev` for the runtime including extras and
`uv audit --locked` for the full dependency set. An application installing
the wheel resolves its own dependencies and needs its own security updates.

В lock-файле зафиксированы Django 5.2.20, sqlparse 0.6.1, дополнительные
интеграции и инструменты разработки. В CI используется та же версия uv.
При обновлении uv проверьте наличие контрольных сумм в закреплённой версии
setup-uv. После обновления репозитория выполните
`uv sync --locked --all-extras --dev`. Команда `uv audit --locked --no-dev`
проверяет зависимости приложения со всеми дополнениями, а `uv audit --locked`
включает инструменты разработки. Приложения, установившие wheel, обновляют
собственные зависимости отдельно.

## Local diagnostics

The status, badge and type-check hooks use `uv run --locked`. Keep a fresh
coverage report for the status checks. Git ignores root-level `*.prof`,
`*.log`, `schemas.txt` and `bench-models-v3.json`. The text file is a local
directory listing. To list the files under version control and generate a
fresh model-construction benchmark, run these commands at the project root.
Choose a new output name if the pyperf file already exists.

Локальные файлы профилирования и журналы в корне, список каталогов
`schemas.txt` и результат pyperf `bench-models-v3.json` исключены из Git.
Команды ниже создают список отслеживаемых файлов и запускают измерение
времени создания моделей. Выполняйте их в корне проекта. Если файл
результатов pyperf уже существует, выберите новое имя.

```bash
git ls-files > schemas.txt
uv run --locked python scripts/pyperf_bench.py -o bench-models-v3.json
```

Store reproducible benchmark evidence with its methodology under
`benchmarks/results/`. The root-only rules leave this directory visible.
Воспроизводимые результаты вместе с методикой храните в `benchmarks/results/`.
Правила для корня проекта не скрывают файлы в этом каталоге.

## Test order and field defaults

When replacing Django model defaults in tests, restore the cached default
factory as well as the field value. Run the factory and standard-default
cases in both orders to catch state shared between tests.

При подмене значений по умолчанию в тестах Django восстанавливайте и само
поле, и закэшированную фабрику. Запускайте тесты с фабрикой и со стандартным
значением в обоих порядках, чтобы обнаружить зависимость от предыдущего теста.

## Mutation testing

Use a fresh, disposable export of the commit. Cosmic Ray rewrites the target files
during execution. Use Python 3.12 on Linux. These tools are optional and stay
outside the application dependency set.

```bash
work=$(mktemp -d)
git archive HEAD | tar -x -C "$work"
cd "$work"
uv sync --python 3.12 --locked --all-extras --dev
uv pip install --python .venv/bin/python mutmut==3.10.0
.venv/bin/mutmut run --max-children 2
.venv/bin/mutmut results
```

For Cosmic Ray start with a separate fresh export and the same sync command.
Run from the root of that export. Use unique session files for a new run.

```bash
set -e
for name in redis relations signals; do
    config="scripts/mutations/$name.toml"
    uvx --from cosmic-ray==8.9.0 cosmic-ray init "$config" "$name.sqlite"
    uvx --from cosmic-ray==8.9.0 cosmic-ray baseline "$config" --session-file "$name-baseline.sqlite"
    uvx --from cosmic-ray==8.9.0 cosmic-ray exec "$config" "$name.sqlite"
    uvx --from cosmic-ray==8.9.0 cr-report "$name.sqlite"
done
```

The default mutmut run covers ten modules, including model saves, remote
row decoding and task decorators. Cosmic Ray covers five modules in three
groups. Two modules overlap. Keep separate results for each tool and each
module. Treat the expanded mutmut selection as a new baseline. For a
comparison with older runs, compare the seven original modules separately.
A full service run is still required for PostgreSQL and remote cache behavior.

Check the unmodified suite first. Report timeouts, syntax errors and startup
failures separately from changes detected by failing assertions. Count a
survivor as equivalent only after checking the changed code. The score for
completed tests is detected changes divided by detected changes plus survivors.
The two tools use different operators. Compare each with its own previous run
and record the commit, module selection and number of generated changes.

### PostgreSQL array checks

SQLite cannot exercise the storage format of PostgreSQL arrays. In another
fresh export, repeat the sync and mutmut installation above. Make sure port
55432 is available. Run one worker so that mutations never share a test
database. The following commands start and remove a temporary PostgreSQL
server for this check.

```bash
set -e
compose=(docker compose -p nova-partial-check -f compose.test.yaml)
trap '"${compose[@]}" down' EXIT
"${compose[@]}" up -d --wait postgres
export DJANGO_SETTINGS_MODULE=tests.example_project.settings_postgres
.venv/bin/python -m pytest -q tests/typing/test_partial_save_values.py
.venv/bin/mutmut run --max-children 1 'nova.typing.models.x__partial_snapshot*'
```

Keep this result separate from the ten-module run. The same mutation can
survive on SQLite and fail on PostgreSQL. Adding both counts would include
that change twice.

## Мутационное тестирование

Для каждого инструмента создайте отдельную временную копию коммита через
`git archive` и установите зависимости командой `uv sync` из примера выше.
Cosmic Ray во время работы меняет содержимое исследуемых файлов. Запускайте
команды из корня копии на Linux с Python 3.12. Для каждой новой проверки
Cosmic Ray используйте новые имена файлов сессий.

Сначала проверьте тесты без мутаций. Конфигурация mutmut охватывает десять
модулей, включая сохранение моделей, восстановление строк из удалённого
кэша и декораторы задач. Cosmic Ray проверяет пять модулей в трёх группах.
Два модуля входят в оба набора. Сохраняйте результаты по каждому инструменту
и модулю отдельно. Для расширенной выборки mutmut установите новую точку
отсчёта. При сравнении с прежними запусками выделяйте исходные семь модулей.
Для проверки PostgreSQL и удалённого кэша выполните полный прогон с сервисами.

Учитывайте
тайм-ауты, синтаксические ошибки и сбои запуска отдельно от срабатываний
тестов. Для завершённых тестов делите число обнаруженных изменений на сумму
обнаруженных и выживших. Эквивалентность каждой выжившей мутации требует
проверки кода. Инструменты вносят разные изменения, поэтому для сравнения
сохраняйте коммит, список модулей и число мутаций по каждому инструменту.

### Проверка массивов PostgreSQL

SQLite не воспроизводит формат хранения массивов PostgreSQL. Подготовьте
ещё одну чистую копию, повторите установку зависимостей и mutmut, затем
выполните команды из раздела [PostgreSQL array checks](#postgresql-array-checks).
Потребуются свободный порт 55432 и Docker Compose. Команды поднимают
временный сервер PostgreSQL и удаляют его при выходе. Используйте один
процесс, чтобы параллельные проверки не обращались к одной тестовой базе.

Учитывайте результат отдельно от прогона десяти модулей. Один и тот же
вариант кода может пройти тесты на SQLite и вызвать ошибку на PostgreSQL.
При сложении результатов он попадёт в статистику дважды.

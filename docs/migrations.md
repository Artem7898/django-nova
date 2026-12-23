# Migrations

Use ordinary Django migrations for model changes. `TypedField` has dedicated
tests for reconstruction, schema changes, reversal, and ORM round trips on SQLite
and PostgreSQL. The [demo](quickstart.md) includes a small real migration.

New tables and field alterations use the wrapped scalar field's Django type
for database checks, including the nonnegative constraint on
`TypedField(models.PositiveIntegerField())`. Upgrading Nova alone cannot repair
an existing table. Inspect its constraints and negative values, resolve any
invalid rows and add the missing check in an explicit application migration.
Review the SQL on each backend before deployment.

Names in `nova.db.zero_downtime` do not guarantee a lock-free deployment.
Migration behavior depends on PostgreSQL, the operation, transaction boundaries,
and concurrent traffic.

`CreateIndexConcurrently` emits PostgreSQL `CREATE INDEX CONCURRENTLY`.
Use an optional schema prefix for the table (`schema.table`) and supply the index
name and each column as individual identifiers. Nova quotes them and preserves
case. Use a reviewed Django migration for expressions or sort directions. PostgreSQL
does not allow that command inside a transaction block, so its migration must be
non-atomic. Its current reverse SQL is an ordinary `DROP INDEX`; reverse behavior
must be reviewed independently. Consult the
[PostgreSQL CREATE INDEX reference](https://www.postgresql.org/docs/16/sql-createindex.html).

`AddFieldConcurrently` is experimental. It delegates to Django's `AddField`
and schema editor on every backend. Use a nullable field or supply `default`
or `db_default`. Django applies its normal rules for filling existing rows,
nullability, constraints, and reversal. PostgreSQL still takes a table lock.
Review existing columns created with earlier versions against their migration
state and use a corrective migration if needed. See the
[PostgreSQL ALTER TABLE reference](https://www.postgresql.org/docs/16/sql-altertable.html).

Test forward and reverse operations on a disposable PostgreSQL database before
using a migration on application data. A successful SQLite test does not verify
PostgreSQL locking behavior.

See the [database API](api/db.md).

## Upgrading existing tables and indexes

For an older `TypedField(models.PositiveIntegerField())` table, inspect the
actual checks before upgrading. Installing Nova leaves missing checks absent.
An explicit `AddConstraint` for a named nonnegative check can raise
`IntegrityError` if negative rows remain. Repair them according to your data
policy first. Rehearse reversal on a copy. Removing the named check can leave
an implicit check after SQLite rebuilds the table, while PostgreSQL can return
to having no check. Inspect the resulting schema on both paths.

Older `CreateIndexConcurrently` migrations emitted unquoted identifiers, so
PostgreSQL stored `ArticleIDX` as `articleidx`. Before upgrading, check
`pg_indexes` for both spellings and verify the schema, table, columns and
ownership. Confirm that the table and column names match their stored case.
Avoid concurrent DDL during migration and rollback.

On live PostgreSQL, Django migration execution checks both spellings of a
plain ASCII index name. Explicitly quoted names are exact. Nova reuses a
single matching plain B-tree index, drops that index on reversal and preserves
case on a fresh creation. A conflicting definition, an invalid index or both
spellings together stop the migration for manual review. An identical index
created outside Nova cannot be distinguished by its definition. Review it
before rollback. Static SQL from `sqlmigrate`, `.sql` or `.reverse_sql` uses
the quoted name and cannot perform this catalog check.

`CreateIndexConcurrently` accepts the `RunSQL` options `state_operations`,
`hints` and `elidable` in that order or by keyword. Django's migration writer
now preserves them. Check older generated files against the intended model
state and router decisions. An upgrade cannot restore options missing from
a saved file. Review the loaded migration, including `atomic = False`, before
deployment. Reconcile any drift in applied migrations with a new migration.

### Обновление существующих таблиц и индексов

Проверьте ограничения старых таблиц с `TypedField(models.PositiveIntegerField())`.
Установка Nova сама по себе не добавляет отсутствующий `CHECK`. Отрицательные
значения могут вызвать `IntegrityError` при добавлении именованного ограничения
через `AddConstraint`. Сначала исправьте данные по правилам приложения.
Проверьте откат на копии базы. После удаления именованного ограничения
в SQLite может остаться неявная проверка из-за пересоздания таблицы, а в
PostgreSQL таблица может снова оказаться без проверки. Сверьте итоговую схему.

Раньше `CreateIndexConcurrently` передавал имена без кавычек, и PostgreSQL
сохранял `ArticleIDX` как `articleidx`. Перед обновлением найдите оба варианта
в `pg_indexes`, проверьте схему, таблицу, состав индекса и его принадлежность
миграции. Сверьте регистр имён таблицы и столбцов с каталогом. Исключите
параллельные изменения схемы во время применения и отката миграции.

При выполнении миграции Django в PostgreSQL Nova проверяет оба варианта
простого имени индекса из символов ASCII. Для имён в явных кавычках поиск
точный. Если найден один подходящий обычный B-tree индекс, миграция
использует его, при откате удаляет, а при новом создании сохраняет регистр.
Если определение отличается, индекс недействителен или найдены оба имени,
миграция останавливается для ручной проверки. По определению невозможно
отличить идентичный индекс, созданный вручную. Проверьте его до отката.
Статический SQL из `sqlmigrate`, `.sql` и `.reverse_sql` использует имя в
кавычках без сверки с каталогом.

В `CreateIndexConcurrently` можно передать параметры `RunSQL` по имени или
по порядку — `state_operations`, `hints`, `elidable`. Django теперь сохраняет
их при генерации файла миграции. Сверьте старые файлы с ожидаемым состоянием
моделей и решениями роутеров. Обновление библиотеки не восстановит пропущенные
параметры в файлах. До развёртывания загрузите миграцию и проверьте параметры,
включая `atomic = False`. Если миграция уже применена, исправьте расхождения
отдельной миграцией.

## Database routing

`nova.db.router.NovaDatabaseRouter` accepts Django's relation and migration
hints, including historical models. It leaves both decisions to subsequent
routers and Django's default rules.

Writes to instances loaded from `NOVA_REPLICA_DB_ALIAS` are routed to
`NOVA_PRIMARY_DB_ALIAS` (default `"default"`). A custom primary also handles
new instances and unbound writes. Place more specific routers first when
using multiple database groups. Instances bound to unrelated aliases retain
Django's routing behavior. Explicit `using=` takes precedence.

`AsyncNovaManager.db_manager(alias, hints=...)` carries the selected alias
and router hints into the queryset for both reads and writes, including
`aget()` and `acreate()`.

## Chunked data migrations

Use a module-level callback so Django's migration writer can serialize it.
Pass both names from the historical model. Existing calls without names still
target `app.Model`. The batch size must be positive and the primary key must be
stable and sortable. Use the schema editor's alias for writes in the callback.

```python
from django.db import migrations
from nova.db import chunked_migration


def mark_ready(apps, schema_editor, *, pks):
    record = apps.get_model("jobs", "Record")
    rows = record.objects.using(schema_editor.connection.alias)
    rows.filter(pk__in=pks).update(ready=True)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("jobs", "0001_initial")]
    operations = [
        chunked_migration(mark_ready, 500, app_label="jobs", model_name="Record")
    ]
```

Each callback runs in an atomic block on the selected database. A non-atomic
migration allows completed batches to commit independently. Make the callback
safe to repeat after an interruption. Reversal is a no-op.

## Replica reads

Use `with queryset.using_replica():` around evaluation of reads that can tolerate
replication lag. Nested scopes restore the previous choice. A write through
the router cancels outstanding replica requests in the current context.
Requests are local to the execution context. New tasks inherit a copy of the
creating context, so enter the scope only where replica reads are intended.

The lag monitor must refresh `nova:replica_lag` in Redis using
`report_replica_lag(milliseconds)`. After the configured check interval, an
expired, missing, invalid or excessive lag measurement sends reads to the
primary, including reads with a replica-bound instance hint.

### Settings during application startup

Django Nova refreshes its shared settings when Django initializes the Nova app.
Importing cache helpers or the database router before Django loads the settings
module no longer pins default database aliases or disables the Redis system check.
Configure the databases and run `django.setup()` before accessing the ORM.

### Настройки при запуске приложения

При инициализации приложения Nova обновляет общие настройки на месте.
Импорт функций кэша или маршрутизатора до загрузки настроек Django больше
не закрепляет стандартные имена БД и не отключает системную проверку Redis.
До обращения к ORM настройте базы данных и выполните `django.setup()`.

## Column collation / Правила сравнения столбцов

**EN**  `TypedField` preserves the inner field’s `db_collation` for new columns, alterations and PostgreSQL index selection. Upgrading the package alone cannot repair existing DDL. Inspect the real column and indexes, identify and resolve duplicates under the target collation before rebuilding any unique index, and test rollback on a copy. Where migration state already says the desired collation, use a reviewed corrective migration, e.g. `SeparateDatabaseAndState` to align state with the actual column followed by `AlterField`. SQLite `nocase` and PostgreSQL `C` have different semantics. Choose a collation installed on your server.

**RU**  `TypedField` сохраняет `db_collation` внутреннего поля при создании и изменении столбца, а также при выборе индекса PostgreSQL. Обновление пакета не исправит существующую схему. Проверьте столбец и индексы в самой БД, найдите и устраните дубли по целевым правилам сравнения до перестроения уникального индекса. Проверьте откат на копии. Если в истории миграций уже указано нужное правило, подготовьте отдельную миграцию. Например, выровняйте состояние с фактическим столбцом через `SeparateDatabaseAndState`, затем примените `AlterField`. В SQLite `nocase` и PostgreSQL `C` сравнение различается. Выберите правило, доступное на вашем сервере.

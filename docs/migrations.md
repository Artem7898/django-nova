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

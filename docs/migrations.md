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

`CreateIndexConcurrently` emits PostgreSQL `CREATE INDEX CONCURRENTLY`. PostgreSQL
does not allow that command inside a transaction block, so its migration must be
non-atomic. Its current reverse SQL is an ordinary `DROP INDEX`; reverse behavior
must be reviewed independently. Consult the
[PostgreSQL CREATE INDEX reference](https://www.postgresql.org/docs/16/sql-createindex.html).

`AddFieldConcurrently` is experimental. Its PostgreSQL path issues an `ALTER TABLE
ADD COLUMN` statement directly. That statement takes a table lock, and the helper
does not reproduce the complete field-definition behavior of Django's schema
editor. Prefer standard Django migrations when you need those guarantees. See the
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

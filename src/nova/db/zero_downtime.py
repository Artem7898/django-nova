"""
Experimental PostgreSQL migration helpers.

These names do not imply lock-free execution. Review emitted SQL, transaction
requirements, field options, and reverse operations before use.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.operations.base import Operation
from django.db.migrations.operations.fields import AddField
from django.db.models.fields import NOT_PROVIDED

logger = logging.getLogger(__name__)


if TYPE_CHECKING:
    # django-stubs leaves the two Field parameters unspecified on AddField.
    class _AddField(AddField):
        def __init__(
            self,
            model_name: str,
            name: str,
            field: models.Field[Any, Any],
            preserve_default: bool = True,
        ) -> None: ...

else:
    _AddField = AddField


class AddFieldConcurrently(_AddField):
    """Use Django's AddField and its normal table locking requirements."""

    def __init__(
        self,
        model_name: str,
        name: str,
        field: models.Field[Any, Any],
        preserve_default: bool = True,
    ) -> None:
        super().__init__(model_name, name, field, preserve_default)
        # Fail fast: check constraints at migration definition time, not execution time
        if not field.null and field.default is NOT_PROVIDED and field.db_default is NOT_PROVIDED:
            raise ValueError(
                "zero-downtime AddField requires null=True or a default value. "
                "Adding a non-nullable column without a default on a large table "
                "requires an exclusive lock and causes table rewrite."
            )

    def database_forwards(
        self, app_label: str, schema_editor: Any, from_state: Any, to_state: Any
    ) -> None:
        postgres = schema_editor.connection.vendor == "postgresql"
        if not postgres:
            logger.warning(
                "AddFieldConcurrently is PostgreSQL only. Falling back to standard AddField."
            )
        super().database_forwards(app_label, schema_editor, from_state, to_state)
        if postgres:
            logger.info("Processed AddField for %s using Django's schema editor", self.name)


def _quote_identifier(name: str) -> str:
    """Quote a single PostgreSQL identifier, including literal double quotes."""
    if not name or "\x00" in name:
        raise ValueError("Expected a non-empty PostgreSQL identifier without NUL")
    if re.fullmatch(r'"(?:[^"]|"")+"', name):
        return name
    return '"' + name.replace('"', '""') + '"'


def _identifier_value(name: str) -> str:
    """Return the catalog spelling of a possibly already quoted identifier."""
    return _quote_identifier(name)[1:-1].replace('""', '"')


# Compare the full definition. Checking column names alone would also accept
# unique, partial, descending or expression indexes with different semantics.
_INDEX_CANDIDATES = """
    SELECT pg_catalog.quote_ident(ns.nspname) || '.' || pg_catalog.quote_ident(idx.relname),
           i.indrelid = t.oid AND i.indisvalid AND i.indisready AND i.indislive
           AND pg_catalog.pg_get_indexdef(i.indexrelid) =
               'CREATE INDEX ' || pg_catalog.quote_ident(idx.relname) ||
               ' ON ' || pg_catalog.quote_ident(ns.nspname) || '.' ||
               pg_catalog.quote_ident(t.relname) || ' USING btree (' ||
               pg_catalog.array_to_string(ARRAY(
                   SELECT pg_catalog.quote_ident(col) FROM pg_catalog.unnest(%s::text[]) col
               ), ', ') || ')'
    FROM pg_catalog.pg_class t
    JOIN pg_catalog.pg_namespace ns ON ns.oid = t.relnamespace
    JOIN pg_catalog.pg_class idx ON idx.relnamespace = ns.oid
    LEFT JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
    WHERE t.oid = pg_catalog.to_regclass(%s) AND idx.relname IN (%s, %s)
"""


class CreateIndexConcurrently(migrations.RunSQL):
    """
    Emit PostgreSQL CREATE INDEX CONCURRENTLY in a non-atomic migration.

    PostgreSQL disallows the forward command inside a transaction block.
    The reverse command is an ordinary DROP INDEX; inspect its locking
    behavior separately. This helper is PostgreSQL-specific.
    """

    def __init__(
        self,
        table: str,
        index_name: str,
        columns: list[str],
        state_operations: Sequence[Operation] | None = None,
        hints: Mapping[str, Any] | None = None,
        elidable: bool = False,
    ) -> None:
        if not columns:
            raise ValueError("At least one column is required")
        schema, _, relation = table.rpartition(".")
        if "." in schema or table.startswith("."):
            raise ValueError("Use table or schema.table")
        namespace = _quote_identifier(schema) + "." if schema else ""
        index = _quote_identifier(index_name)
        cols = ", ".join(_quote_identifier(column) for column in columns)
        self._table = namespace + _quote_identifier(relation)
        self._columns = [_identifier_value(column) for column in columns]
        self._name = _identifier_value(index_name)
        # Only plain identifiers used to be folded by PostgreSQL. In particular,
        # an explicitly quoted name always refers to exactly one spelling.
        self._legacy_name = (
            index_name.lower()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", index_name)
            else self._name
        )
        sql = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index} ON {self._table} ({cols})"
        reverse_sql = f"DROP INDEX IF EXISTS {namespace}{index}"
        # Django's migration writer maps serialized arguments by parameter name.
        super().__init__(sql, reverse_sql, state_operations, hints, elidable)

    def _run_sql(self, schema_editor: BaseDatabaseSchemaEditor, sqls: str) -> None:
        """RunSQL calls this for both directions after consulting migration routers."""
        connection = schema_editor.connection
        if connection.vendor == "postgresql" and not schema_editor.collect_sql:
            with connection.cursor() as cursor:
                cursor.execute(
                    _INDEX_CANDIDATES,
                    [self._columns, self._table, self._name, self._legacy_name],
                )
                candidates: list[tuple[str, bool]] = cursor.fetchall()
            if len(candidates) > 1:
                raise ValueError(
                    f"Index {self._name!r} on {self._table} is ambiguous. Review both names."
                )
            if candidates:
                qualified_name, matches = candidates[0]
                if not matches:
                    raise ValueError(
                        f"Index {qualified_name} conflicts with the migration for {self._table}."
                    )
                if sqls == self.sql:
                    return
                sqls = f"DROP INDEX IF EXISTS {qualified_name}"
            elif sqls == self.reverse_sql:
                return
        schema_editor.execute(sqls, params=None)

    # RunSQL serializes SQL strings, but this constructor takes identifiers.
    deconstruct = Operation.deconstruct

"""
Experimental PostgreSQL migration helpers.

These names do not imply lock-free execution. Review emitted SQL, transaction
requirements, field options, and reverse operations before use.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from django.db import migrations, models
from django.db.migrations.operations.base import Operation
from django.db.migrations.operations.fields import AddField
from django.db.models.fields import NOT_PROVIDED

logger = logging.getLogger(__name__)


class AddFieldConcurrently(AddField):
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


class CreateIndexConcurrently(migrations.RunSQL):
    """
    Emit PostgreSQL CREATE INDEX CONCURRENTLY in a non-atomic migration.

    PostgreSQL disallows the forward command inside a transaction block.
    The reverse command is an ordinary DROP INDEX; inspect its locking
    behavior separately. This helper is PostgreSQL-specific.
    """

    def __init__(
        self, table: str, index_name: str, columns: list[str], *args: Any, **kwargs: Any
    ) -> None:
        if not columns:
            raise ValueError("At least one column is required")
        schema, _, relation = table.rpartition(".")
        if "." in schema or table.startswith("."):
            raise ValueError("Use table or schema.table")
        namespace = _quote_identifier(schema) + "." if schema else ""
        index = _quote_identifier(index_name)
        cols = ", ".join(_quote_identifier(column) for column in columns)
        sql = (
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index} "
            f"ON {namespace}{_quote_identifier(relation)} ({cols})"
        )
        reverse_sql = f"DROP INDEX IF EXISTS {namespace}{index}"
        super().__init__(sql, reverse_sql, *args, **kwargs)

    # RunSQL serializes SQL strings, but this constructor takes identifiers.
    deconstruct = Operation.deconstruct

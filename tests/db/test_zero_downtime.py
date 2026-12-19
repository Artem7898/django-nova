"""Tests for zero-downtime migration operations."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection, migrations, models
from django.db.migrations.operations.fields import AddField
from django.db.migrations.state import ProjectState
from django.db.models import IntegerField
from django.db.models.fields import NOT_PROVIDED
from django.db.utils import ConnectionHandler

from nova.db.zero_downtime import (
    AddFieldConcurrently,
    CreateIndexConcurrently,
)


def postgres_operation():
    """Render a real PostgreSQL schema editor against historical Django states."""
    db = ConnectionHandler(
        {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "test"}}
    )["default"]
    editor = db.schema_editor(collect_sql=True, atomic=False)
    before = ProjectState()
    migrations.CreateModel(
        name="TestModel",
        fields=[("id", models.AutoField(primary_key=True))],
        options={"db_table": "test_model"},
    ).state_forwards("test_app", before)
    operation = AddFieldConcurrently(
        model_name="TestModel",
        name="value",
        field=make_field(),
    )
    after = before.clone()
    operation.state_forwards("test_app", after)
    return operation, editor, before, after


class FakeConnection:
    """Minimal database connection for schema-editor tests."""

    def __init__(self, vendor: str) -> None:
        self.vendor = vendor


class FakeSchemaEditor:
    """Minimal schema editor required by database_forwards."""

    def __init__(self, vendor: str) -> None:
        self.connection = FakeConnection(vendor)


def make_field(
    *,
    null: bool = True,
    default: Any = NOT_PROVIDED,
) -> IntegerField:
    """Create a field suitable for migration-operation tests."""
    field = IntegerField(null=null, default=default)
    field.set_attributes_from_name("value")
    return field


class TestAddFieldConcurrently:
    """Tests for AddFieldConcurrently."""

    def test_is_add_field_subclass(self) -> None:
        field = make_field(null=True)

        operation = AddFieldConcurrently(
            model_name="TestModel",
            name="value",
            field=field,
        )

        assert isinstance(operation, AddField)

    def test_accepts_nullable_field_without_default(self) -> None:
        field = make_field(null=True)

        operation = AddFieldConcurrently(
            model_name="TestModel",
            name="value",
            field=field,
        )

        assert operation.field is field

    def test_accepts_non_nullable_field_with_default(self) -> None:
        field = make_field(null=False, default=0)

        operation = AddFieldConcurrently(
            model_name="TestModel",
            name="value",
            field=field,
        )

        assert operation.field is field

    def test_rejects_non_nullable_field_without_default(self) -> None:
        field = make_field(null=False)

        with pytest.raises(
            ValueError,
            match="zero-downtime AddField requires null=True or a default value",
        ):
            AddFieldConcurrently(
                model_name="TestModel",
                name="value",
                field=field,
            )

    def test_database_forwards_executes_sql_on_postgresql(self) -> None:
        operation, editor, before, after = postgres_operation()
        with editor:
            operation.database_forwards("test_app", editor, before, after)
        assert editor.collected_sql == ['ALTER TABLE "test_model" ADD COLUMN "value" integer NULL;']

    def test_database_forwards_uses_field_database_type(self) -> None:
        operation, editor, before, after = postgres_operation()
        field = after.apps.get_model("test_app", "TestModel")._meta.get_field("value")
        with editor, patch.object(field, "db_type", return_value="custom_type") as db_type:
            operation.database_forwards("test_app", editor, before, after)
        db_type.assert_called_with(connection=editor.connection)
        assert editor.collected_sql == [
            'ALTER TABLE "test_model" ADD COLUMN "value" custom_type NULL;'
        ]

    def test_database_forwards_falls_back_for_non_postgresql(
        self,
    ) -> None:
        field = make_field(null=True)
        schema_editor = FakeSchemaEditor("sqlite")
        from_state = MagicMock()
        to_state = MagicMock()

        operation = AddFieldConcurrently(
            model_name="TestModel",
            name="value",
            field=field,
        )

        with patch.object(
            AddField,
            "database_forwards",
            autospec=True,
        ) as parent_database_forwards:
            operation.database_forwards(
                "test_app",
                schema_editor,
                from_state,
                to_state,
            )

        parent_database_forwards.assert_called_once_with(
            operation,
            "test_app",
            schema_editor,
            from_state,
            to_state,
        )

    def test_database_forwards_logs_postgresql_success(self) -> None:
        operation, editor, before, after = postgres_operation()
        with editor, patch("nova.db.zero_downtime.logger") as logger:
            operation.database_forwards("test_app", editor, before, after)
        assert editor.collected_sql == ['ALTER TABLE "test_model" ADD COLUMN "value" integer NULL;']
        logger.info.assert_called_once_with(
            "Processed AddField for %s using Django's schema editor",
            "value",
        )

    def test_database_forwards_logs_non_postgresql_fallback(self) -> None:
        field = make_field(null=True)
        schema_editor = FakeSchemaEditor("sqlite")

        operation = AddFieldConcurrently(
            model_name="TestModel",
            name="value",
            field=field,
        )

        with (
            patch.object(
                AddField,
                "database_forwards",
                autospec=True,
            ),
            patch("nova.db.zero_downtime.logger") as logger,
        ):
            operation.database_forwards(
                "test_app",
                schema_editor,
                MagicMock(),
                MagicMock(),
            )

        logger.warning.assert_called_once_with(
            "AddFieldConcurrently is PostgreSQL only. Falling back to standard AddField."
        )


class TestCreateIndexConcurrently:
    """Tests for CreateIndexConcurrently."""

    def test_is_run_sql_subclass(self) -> None:
        operation = CreateIndexConcurrently(
            table="test_model",
            index_name="test_model_value_idx",
            columns=["value"],
        )

        assert isinstance(operation, migrations.RunSQL)

    def test_generates_create_index_sql(self) -> None:
        operation = CreateIndexConcurrently(
            table="test_model",
            index_name="test_model_value_idx",
            columns=["value"],
        )

        assert operation.sql == (
            'CREATE INDEX CONCURRENTLY IF NOT EXISTS "test_model_value_idx" ON "test_model" ("value")'
        )

    def test_generates_sql_for_multiple_columns(self) -> None:
        operation = CreateIndexConcurrently(
            table="test_model",
            index_name="test_model_a_b_idx",
            columns=["field_a", "field_b"],
        )

        assert operation.sql == (
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            '"test_model_a_b_idx" ON "test_model" ("field_a", "field_b")'
        )

    def test_generates_reverse_sql(self) -> None:
        operation = CreateIndexConcurrently(
            table="test_model",
            index_name="test_model_value_idx",
            columns=["value"],
        )

        assert operation.reverse_sql == 'DROP INDEX IF EXISTS "test_model_value_idx"'

    def test_preserves_run_sql_kwargs(self) -> None:
        operation = CreateIndexConcurrently(
            table="test_model",
            index_name="test_model_value_idx",
            columns=["value"],
            hints={"postgresql": "custom"},
        )

        assert operation.hints == {"postgresql": "custom"}

    def test_preserves_extra_positional_arguments(self) -> None:
        state_operations = MagicMock()

        operation = CreateIndexConcurrently(
            "test_model",
            "test_model_value_idx",
            ["value"],
            state_operations,
        )

        assert operation.state_operations == state_operations


def test_concurrent_index_quotes_identifiers_in_both_directions() -> None:
    operation = CreateIndexConcurrently(
        "analytics.Report Rows", 'Daily "Totals"', ["select", "Mixed Case"]
    )
    assert operation.sql == (
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "Daily ""Totals""" '
        'ON "analytics"."Report Rows" ("select", "Mixed Case")'
    )
    assert operation.reverse_sql == 'DROP INDEX IF EXISTS "analytics"."Daily ""Totals"""'


def test_concurrent_index_deconstruct_recreates_operation() -> None:
    operation = CreateIndexConcurrently("report", "report_idx", ["title"], hints={"owner": "test"})
    _, args, kwargs = operation.deconstruct()
    restored = CreateIndexConcurrently(*args, **kwargs)
    assert restored.sql == operation.sql
    assert restored.reverse_sql == operation.reverse_sql
    assert restored.hints == operation.hints


@pytest.mark.django_db(transaction=True)
def test_schema_editor_preserves_default_not_null_and_reversal() -> None:
    app = "ddl_example"
    table = "Nova DDL Example"
    column = "select"
    before = ProjectState()
    migrations.CreateModel(
        name="Record",
        fields=[("id", models.AutoField(primary_key=True))],
        options={"db_table": table},
    ).state_forwards(app, before)
    model = before.apps.get_model(app, "Record")
    operation = AddFieldConcurrently(
        model_name="record",
        name="score",
        field=models.IntegerField(default=7, db_column=column),
    )
    after = before.clone()
    operation.state_forwards(app, after)

    def columns():
        with connection.cursor() as cursor:
            infos = connection.introspection.get_table_description(cursor, table)
        return {info.name: info for info in infos}

    with connection.schema_editor() as editor:
        editor.create_model(model)
    try:
        model.objects.create()
        with connection.schema_editor() as editor:
            operation.database_forwards(app, editor, before, after)
        assert after.apps.get_model(app, "Record").objects.get().score == 7
        assert not columns()[column].null_ok

        if connection.vendor == "postgresql":
            index_name = "Nova DDL Index"
            index = CreateIndexConcurrently(table, index_name, [column])
            with connection.schema_editor(atomic=False) as editor:
                index.database_forwards(app, editor, after, after)
            with connection.cursor() as cursor:
                indexes = connection.introspection.get_constraints(cursor, table)
            assert indexes[index_name]["columns"] == [column]
            with connection.schema_editor(atomic=False) as editor:
                index.database_backwards(app, editor, after, after)
            with connection.cursor() as cursor:
                assert index_name not in connection.introspection.get_constraints(cursor, table)

        with connection.schema_editor() as editor:
            operation.database_backwards(app, editor, after, before)
        assert column not in columns()
        assert model.objects.count() == 1
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(model)


def test_postgres_db_default_satisfies_add_field_guard() -> None:
    field = models.IntegerField(db_default=7)
    operation = AddFieldConcurrently(model_name="record", name="score", field=field)
    assert operation.field.db_default == 7


def test_concurrent_index_preserves_already_quoted_names() -> None:
    operation = CreateIndexConcurrently('"my schema"."Order"', '"Daily Index"', ['"select"'])
    assert operation.sql == (
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "Daily Index" ON "my schema"."Order" ("select")'
    )
    assert operation.reverse_sql == 'DROP INDEX IF EXISTS "my schema"."Daily Index"'


@pytest.mark.parametrize("columns", [[], [""], ["bad\x00name"]])
def test_concurrent_index_rejects_invalid_columns(columns) -> None:
    with pytest.raises(ValueError):
        CreateIndexConcurrently("record", "record_idx", columns)

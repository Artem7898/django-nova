"""Tests for zero-downtime migration operations."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection, migrations, models
from django.db.migrations.operations.fields import AddField
from django.db.migrations.state import ProjectState
from django.db.migrations.writer import MigrationWriter
from django.db.models import IntegerField
from django.db.models.fields import NOT_PROVIDED
from django.db.utils import ConnectionHandler

from nova.db.zero_downtime import (
    AddFieldConcurrently,
    CreateIndexConcurrently,
)


def postgres_operation():
    """Render a real PostgreSQL schema editor against historical Django states."""
    if connection.vendor == "postgresql":
        db = connection
    else:
        db = ConnectionHandler(
            {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "test"}}
        )["default"]

        # Django 5.0 calls psycopg even for an empty parameter list. During
        # SQLite runs, keep the PostgreSQL editor offline for plain DDL only.
        def compose_sql(sql, params):
            assert not params
            return sql

        db.ops.compose_sql = compose_sql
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

    @pytest.mark.django_db
    def test_database_forwards_executes_sql_on_postgresql(self) -> None:
        operation, editor, before, after = postgres_operation()
        with editor:
            operation.database_forwards("test_app", editor, before, after)
        assert editor.collected_sql == ['ALTER TABLE "test_model" ADD COLUMN "value" integer NULL;']

    @pytest.mark.django_db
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

    @pytest.mark.django_db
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
    original = field.db_default
    operation = AddFieldConcurrently(model_name="record", name="score", field=field)
    assert operation.field.db_default is original
    # Django 5.0 stores literal database defaults as Value expressions.
    if isinstance(original, models.Value):
        assert operation.field.db_default.value == 7
    else:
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


def index_migration(table: str, name: str) -> migrations.Migration:
    migration = migrations.Migration("0002_title_index", "ddl_example")
    migration.atomic = False
    migration.operations = [CreateIndexConcurrently(table, name, ["title", "rank"])]
    return migration


@pytest.mark.django_db(transaction=True)
def test_migrate_legacy_unquoted_index_and_reapply() -> None:
    migration = index_migration("nova_article", "ArticleIDX")
    _, editor, _, _ = postgres_operation()
    with editor:
        migration.apply(ProjectState(), editor, collect_sql=True)
        migration.unapply(ProjectState(), editor, collect_sql=True)
    assert 'INDEX CONCURRENTLY IF NOT EXISTS "ArticleIDX"' in "\n".join(editor.collected_sql)
    assert 'DROP INDEX IF EXISTS "ArticleIDX";' in editor.collected_sql

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor, connection.schema_editor(atomic=False) as editor:

            def indexes():
                return set(connection.introspection.get_constraints(cursor, "nova_article"))

            cursor.execute("CREATE TABLE nova_article (title text, rank integer)")
            try:
                # Older migrations emitted identifiers without quotes.
                cursor.execute("CREATE INDEX CONCURRENTLY ArticleIDX ON nova_article (title, rank)")
                assert indexes() == {"articleidx"}
                migration.unapply(ProjectState(), editor)
                assert indexes() == set()
                migration.apply(ProjectState(), editor)
                assert indexes() == {"ArticleIDX"}
                migration.unapply(ProjectState(), editor)
                assert indexes() == set()
                cursor.execute("CREATE INDEX ArticleIDX ON nova_article (title, rank)")
                migration.apply(ProjectState(), editor)
                assert indexes() == {"articleidx"}
                # An explicitly quoted name was never folded by PostgreSQL.
                quoted = index_migration("nova_article", '"ArticleIDX"')
                quoted.unapply(ProjectState(), editor)
                assert indexes() == {"articleidx"}
                quoted.apply(ProjectState(), editor)
                assert indexes() == {"articleidx", "ArticleIDX"}
                for action in (migration.apply, migration.unapply):
                    with pytest.raises(ValueError, match="ambiguous"):
                        action(ProjectState(), editor)
                    assert indexes() == {"articleidx", "ArticleIDX"}
            finally:
                cursor.execute("DROP TABLE nova_article")


@pytest.mark.django_db(transaction=True)
def test_legacy_index_checks_definition_and_schema() -> None:
    migration = index_migration('"Nova Schema".nova_article', "ArticleIDX")
    _, editor, _, _ = postgres_operation()
    with editor:
        migration.unapply(ProjectState(), editor, collect_sql=True)
    assert 'DROP INDEX IF EXISTS "Nova Schema"."ArticleIDX";' in editor.collected_sql

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor, connection.schema_editor(atomic=False) as editor:
            cursor.execute('CREATE SCHEMA "Nova Schema"')
            try:
                cursor.execute('CREATE TABLE "Nova Schema".nova_article (title text, rank integer)')
                cursor.execute('CREATE TABLE "Nova Schema".another (title text, rank integer)')
                for ddl in (
                    'CREATE INDEX articleidx ON "Nova Schema".another (title, rank)',
                    'CREATE INDEX articleidx ON "Nova Schema".nova_article (rank, title)',
                    'CREATE UNIQUE INDEX articleidx ON "Nova Schema".nova_article (title, rank)',
                    'CREATE INDEX articleidx ON "Nova Schema".nova_article (title, rank DESC)',
                    'CREATE INDEX articleidx ON "Nova Schema".nova_article (title, rank) WHERE rank > 0',
                    'CREATE INDEX "ArticleIDX" ON "Nova Schema".another (title, rank)',
                ):
                    cursor.execute(ddl)
                    for action in (migration.apply, migration.unapply):
                        with pytest.raises(ValueError, match="conflict"):
                            action(ProjectState(), editor)
                        cursor.execute(
                            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'Nova Schema'"
                        )
                        assert len(cursor.fetchall()) == 1
                    cursor.execute('DROP INDEX IF EXISTS "Nova Schema".articleidx')
                    cursor.execute('DROP INDEX IF EXISTS "Nova Schema"."ArticleIDX"')
                cursor.execute(
                    'CREATE INDEX articleidx ON "Nova Schema".nova_article (title, rank)'
                )
                migration.unapply(ProjectState(), editor)
                cursor.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = 'Nova Schema'")
                assert cursor.fetchall() == []
            finally:
                cursor.execute('DROP SCHEMA "Nova Schema" CASCADE')


@pytest.mark.parametrize("positional", [False, True])
def test_index_migration_writer_restores_run_sql_options(positional: bool) -> None:
    app = "ddl_example"
    state = ProjectState()
    migrations.CreateModel(
        name="Article",
        fields=[("id", models.AutoField(primary_key=True)), ("title", models.TextField())],
        options={"db_table": "nova_article"},
    ).state_forwards(app, state)
    index = models.Index(fields=["title"], name="ArticleIDX")
    state_operations = [migrations.AddIndex("article", index)]
    hints = {"model_name": "article", "region": "west"}
    if positional:
        operation = CreateIndexConcurrently(
            "nova_article", "ArticleIDX", ["title"], state_operations, hints, True
        )
    else:
        operation = CreateIndexConcurrently(
            table="nova_article",
            index_name="ArticleIDX",
            columns=["title"],
            state_operations=state_operations,
            hints=hints,
            elidable=True,
        )
    migration = migrations.Migration("0002_title_index", app)
    migration.operations = [operation]
    source = MigrationWriter(migration).as_string()
    namespace: dict[str, Any] = {}
    exec(compile(source, "0002_title_index.py", "exec"), namespace)
    (restored,) = namespace["Migration"].operations
    assert isinstance(restored, CreateIndexConcurrently)
    assert restored.sql == operation.sql
    assert restored.reverse_sql == operation.reverse_sql
    assert restored.hints == hints
    assert restored.elidable is True
    after = state.clone()
    restored.state_forwards(app, after)
    assert after.models[app, "article"].options["indexes"] == [index]

    _, editor, _, _ = postgres_operation()
    with editor, patch("django.db.router.allow_migrate", return_value=False) as allow:
        restored.database_forwards(app, editor, state, after)
        allow.assert_called_once_with("default", app, **hints)
        allow.reset_mock()
        restored.database_backwards(app, editor, after, state)
        allow.assert_called_once_with("default", app, **hints)
    assert editor.collected_sql == []

"""Tests for chunked data migrations."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.db import connections, migrations, models
from django.db.migrations import RunPython
from django.db.migrations.state import ProjectState
from django.db.migrations.writer import MigrationWriter
from django.db.utils import ConnectionHandler

from nova.db.splitter import chunked_migration


class FakeQuerySet:
    """Minimal QuerySet-like object for unit testing migration batching."""

    def __init__(self, batches: list[list[int]]) -> None:
        self._batches = list(batches)
        self._current_index = 0

    def exists(self) -> bool:
        """Return whether another batch is available."""
        return self._current_index < len(self._batches)

    def values_list(self, field: str, flat: bool = False) -> FakeQuerySet:
        """Return this queryset for chained values_list()."""
        assert field == "pk"
        assert flat is True
        return self

    def __getitem__(self, value: slice) -> list[int]:
        """Return the next configured batch, respecting the slice."""
        if not isinstance(value, slice):
            raise TypeError("FakeQuerySet only supports slicing")

        if not self.exists():
            return []
        batch = self._batches[self._current_index]
        return batch[: value.stop]

    def filter(self, **kwargs: int) -> FakeQuerySet:
        """Advance to the next batch using the last processed PK."""
        assert "pk__gt" in kwargs
        self._current_index += 1
        return self

    def order_by(self, field: str) -> FakeQuerySet:
        """Return this queryset for chained order_by()."""
        assert field == "pk"
        return self


class FakeManager:
    """Minimal model manager exposing using(alias)."""

    def __init__(self, queryset: FakeQuerySet) -> None:
        self.queryset = queryset

    def using(self, alias: str) -> FakeQuerySet:
        """Return the configured fake queryset."""
        return self.queryset


class FakeModel:
    """Minimal model exposing a Django-like objects manager."""

    def __init__(self, queryset: FakeQuerySet) -> None:
        self._base_manager = FakeManager(queryset)


class FakeApps:
    """Minimal apps registry exposing get_model()."""

    def __init__(self, model: FakeModel) -> None:
        self.model = model

    def get_model(self, app_label: str, model_name: str) -> FakeModel:
        """Return the configured fake model."""
        assert app_label == "app"
        assert model_name == "Model"
        return self.model


def make_apps(batches: list[list[int]]) -> FakeApps:
    """Build a fake Django apps registry for migration tests."""
    return FakeApps(FakeModel(FakeQuerySet(batches)))


class TestChunkedMigration:
    """Tests for chunked_migration()."""

    def test_returns_run_python_operation(self) -> None:
        func = MagicMock()

        operation = chunked_migration(func)

        assert isinstance(operation, RunPython)
        assert operation.reverse_code is RunPython.noop

    def test_does_not_call_function_for_empty_queryset(self) -> None:
        apps = make_apps([])
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func)

        with patch("nova.db.splitter.transaction.atomic"):
            operation.code(apps, schema_editor)

        func.assert_not_called()

    def test_processes_single_batch(self) -> None:
        apps = make_apps([[1, 2, 3]])
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=3)

        with patch("nova.db.splitter.transaction.atomic") as atomic:
            operation.code(apps, schema_editor)

        assert func.call_count == 1
        func.assert_called_once_with(
            apps,
            schema_editor,
            pks=[1, 2, 3],
        )
        atomic.assert_called_once_with(using=schema_editor.connection.alias)

    def test_processes_multiple_batches(self) -> None:
        apps = make_apps(
            [
                [1, 2],
                [3, 4],
                [5],
            ]
        )
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=2)

        with patch("nova.db.splitter.transaction.atomic"):
            operation.code(apps, schema_editor)

        assert func.call_count == 3
        assert func.call_args_list == [
            ((apps, schema_editor), {"pks": [1, 2]}),
            ((apps, schema_editor), {"pks": [3, 4]}),
            ((apps, schema_editor), {"pks": [5]}),
        ]

    def test_uses_configured_batch_size(self) -> None:
        apps = make_apps([[10, 20, 30, 40]])
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=2)

        with patch("nova.db.splitter.transaction.atomic"):
            operation.code(apps, schema_editor)

        func.assert_called_once_with(
            apps,
            schema_editor,
            pks=[10, 20],
        )

    def test_respects_batch_size_across_multiple_batches(self) -> None:
        apps = make_apps(
            [
                [1, 2, 3, 4, 5],
                [6, 7],
            ]
        )
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=2)

        with patch("nova.db.splitter.transaction.atomic"):
            operation.code(apps, schema_editor)

        assert [call.kwargs["pks"] for call in func.call_args_list] == [
            [1, 2],
            [6, 7],
        ]

    def test_wraps_each_batch_in_atomic_transaction(self) -> None:
        apps = make_apps(
            [
                [1, 2],
                [3],
            ]
        )
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=2)

        with patch("nova.db.splitter.transaction.atomic") as atomic:
            atomic.return_value.__enter__ = MagicMock()
            atomic.return_value.__exit__ = MagicMock(return_value=False)

            operation.code(apps, schema_editor)

        assert atomic.call_count == 2

    def test_filters_next_batch_by_last_processed_pk(self) -> None:
        queryset = FakeQuerySet(
            [
                [10, 20],
                [30],
                [40],
            ]
        )
        apps = FakeApps(FakeModel(queryset))
        schema_editor = MagicMock()
        func = MagicMock()

        with patch.object(queryset, "filter", wraps=queryset.filter) as filter_method:
            operation = chunked_migration(func, batch_size=2)

            with patch("nova.db.splitter.transaction.atomic"):
                operation.code(apps, schema_editor)

        assert [call_args.kwargs for call_args in filter_method.call_args_list] == [
            {"pk__gt": 20},
            {"pk__gt": 30},
            {"pk__gt": 40},
        ]

    def test_logs_processed_batch(self, caplog) -> None:
        apps = make_apps(
            [
                [101, 102],
                [103],
            ]
        )
        schema_editor = MagicMock()
        func = MagicMock()

        operation = chunked_migration(func, batch_size=2)

        with (
            caplog.at_level("INFO", logger="nova.db.splitter"),
            patch("nova.db.splitter.transaction.atomic"),
        ):
            operation.code(apps, schema_editor)

        messages = [record.getMessage() for record in caplog.records]

        assert messages == ["Processed batch of 2", "Processed batch of 1"]
        assert [call.kwargs["pks"] for call in func.call_args_list] == [[101, 102], [103]]

    def test_propagates_function_exception(self) -> None:
        apps = make_apps([[1, 2]])
        schema_editor = MagicMock()
        func = MagicMock(side_effect=RuntimeError("migration failed"))

        operation = chunked_migration(func, batch_size=2)

        with (
            patch("nova.db.splitter.transaction.atomic"),
            __import__("pytest").raises(RuntimeError, match="migration failed"),
        ):
            operation.code(apps, schema_editor)

    def test_does_not_process_batches_after_function_failure(self) -> None:
        apps = make_apps(
            [
                [1, 2],
                [3, 4],
            ]
        )
        schema_editor = MagicMock()
        func = MagicMock(side_effect=RuntimeError("migration failed"))

        operation = chunked_migration(func, batch_size=2)

        with (
            patch("nova.db.splitter.transaction.atomic"),
            __import__("pytest").raises(RuntimeError, match="migration failed"),
        ):
            operation.code(apps, schema_editor)

        func.assert_called_once_with(
            apps,
            schema_editor,
            pks=[1, 2],
        )


def mark_processed(apps, schema_editor, *, pks):
    alias = schema_editor.connection.alias
    assert connections[alias].in_atomic_block
    record = apps.get_model("jobs", "Record")
    record.objects.using(alias).filter(pk__in=pks).update(batch=pks[0])


def test_chunked_callback_can_be_serialized() -> None:
    operation = chunked_migration(mark_processed)
    code, imports = MigrationWriter.serialize(operation.code)
    assert "mark_processed" in code
    assert "import nova.db.splitter" in imports


@pytest.mark.parametrize("size", [0, -1])
def test_chunked_migration_rejects_nonpositive_size(size) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        chunked_migration(mark_processed, size)


@pytest.mark.django_db(transaction=True)
def test_chunked_migration_historical_model_on_schema_alias(tmp_path) -> None:
    operation = chunked_migration(mark_processed, 2, app_label="jobs", model_name="Record")
    state = ProjectState()
    migrations.CreateModel(
        name="Record",
        fields=[
            ("id", models.AutoField(primary_key=True)),
            ("batch", models.IntegerField(null=True)),
        ],
    ).state_forwards("jobs", state)
    record = state.apps.get_model("jobs", "Record")
    alias = "chunked_migration_test"
    databases = ConnectionHandler(
        {
            "default": {},
            alias: {"ENGINE": "django.db.backends.sqlite3", "NAME": tmp_path / "jobs.sqlite3"},
        }
    )
    connection = databases[alias]
    connections[alias] = connection
    try:
        with connection.schema_editor() as editor:
            editor.create_model(record)
        rows = record.objects.using(alias)
        rows.bulk_create([record(pk=pk) for pk in (1, 4, 6)])
        with connection.schema_editor(atomic=False) as editor:
            operation.database_forwards("jobs", editor, state, state)
        assert list(rows.order_by("pk").values_list("batch", flat=True)) == [1, 1, 6]
    finally:
        del connections[alias]
        connection.close()


def test_text_primary_key_stays_out_of_migration_logs(caplog):
    marker = "synthetic-text-key"
    apps = make_apps([[marker]])
    callback = MagicMock()
    editor = MagicMock()
    with (
        caplog.at_level("INFO", logger="nova.db.splitter"),
        patch("nova.db.splitter.transaction.atomic"),
    ):
        chunked_migration(callback).code(apps, editor)
    callback.assert_called_once_with(apps, editor, pks=[marker])
    assert marker not in caplog.text
    assert marker not in repr([record.args for record in caplog.records])
    assert "Processed batch of 1" in caplog.text

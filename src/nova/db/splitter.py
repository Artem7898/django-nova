"""Chunked RunPython operations for historical Django models."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from typing import Any

from django.db import transaction
from django.db.migrations import RunPython

logger = logging.getLogger(__name__)


def _process_batches(
    apps: Any,
    schema_editor: Any,
    *,
    func: Callable[..., None],
    batch_size: int,
    app_label: str,
    model_name: str,
) -> None:
    alias = schema_editor.connection.alias
    model = apps.get_model(app_label, model_name)
    rows = model._base_manager.using(alias).order_by("pk")
    remaining = rows
    while pks := list(remaining.values_list("pk", flat=True)[:batch_size]):
        with transaction.atomic(using=alias):
            func(apps, schema_editor, pks=pks)
        remaining = rows.filter(pk__gt=pks[-1])
        logger.info("Processed batch of %d, last pk: %s", batch_size, pks[-1])


def chunked_migration(
    func: Callable[..., None],
    batch_size: int = 1000,
    *,
    app_label: str = "app",
    model_name: str = "Model",
) -> RunPython:
    """Call func(apps, schema_editor, pks=...) for each batch in primary-key order.

    Supply the historical model explicitly for new migrations. Keep the old
    app.Model default for existing migration definitions.
    """
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    callback = partial(
        _process_batches,
        func=func,
        batch_size=batch_size,
        app_label=app_label,
        model_name=model_name,
    )
    return RunPython(callback, reverse_code=RunPython.noop)

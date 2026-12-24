"""Validate relationship keys and scope proposed links to one model write."""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

from django.core.exceptions import ValidationError
from django.db import models

from nova.typing.django import get_model_field
from nova.typing.fields import TypedField


@dataclass(slots=True)
class PendingLinks:
    values: dict[str, list[models.Model]]
    owner: models.Model | None


_pending: ContextVar[PendingLinks | None] = ContextVar("nova_pending_links", default=None)


@contextmanager
def propose_links(
    values: dict[str, list[models.Model]], owner: models.Model | None = None
) -> Generator[PendingLinks]:
    """Carry proposed links across DRF's separate row and through-table writes."""
    links = PendingLinks(values, owner)
    token = _pending.set(links)
    try:
        yield links
    finally:
        # A copied context must not keep a completed request's target alive.
        links.owner = None
        links.values.clear()
        _pending.reset(token)


def bind_links(instance: models.Model, links: PendingLinks) -> None:
    """Bind a create proposal only to the object made by the default manager."""
    current = _pending.get()
    if current is None or links is not current or links.owner is not None:
        raise TypeError("Expected a pending relation write.")
    links.owner = instance


def proposed_links(instance: models.Model) -> PendingLinks | None:
    links = _pending.get()
    return links if links is not None and links.owner is instance else None


def is_integer_key_field(field: Any) -> bool:
    """Follow relational primary keys and TypedField codecs to the stored type."""
    while True:
        if isinstance(field, models.ForeignKey):
            field = cast(Any, field).target_field
        elif isinstance(field, TypedField):
            column: Any = field.get_col("")
            field = column.output_field
        else:
            return isinstance(field, models.IntegerField)


def integer_key(value: object) -> int:
    """Accept integer tokens and exact whole numbers before lookup or deduplication."""
    if isinstance(value, str):
        token = value.strip()
        if not re.fullmatch(r"[+-]?[0-9]+", token):
            raise ValidationError("Expected an integer key.", code="invalid_pk_value")
        # Bound conversion before either Python or a database driver can overflow.
        if len(token.lstrip("+-0")) > 19:
            raise ValidationError("Integer key out of range.", code="invalid_choice")
        number = int(token.lstrip("+-0") or "0")
        value = -number if token.startswith("-") else number
    elif isinstance(value, float):
        # Beyond this range two adjacent integer IDs can become the same float.
        if not value.is_integer() or abs(value) >= 2**53:
            raise ValidationError("Expected an integer key.", code="invalid_choice")
    elif isinstance(value, Decimal):
        # Do not round through float or expand a huge exponent into a Python int.
        if not value.is_finite() or value != value.to_integral_value():
            raise ValidationError("Expected an integer key.", code="invalid_choice")
    elif isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("Expected an integer key.", code="invalid_choice")
    if not -(2**63) <= value < 2**63:
        raise ValidationError("Integer key out of range.", code="invalid_choice")
    return int(value)


def stored_links(instance: models.Model, name: str, alias: str) -> list[models.Model]:
    """Read the actual selection, independent of filtered or stale prefetches."""
    field = get_model_field(type(instance), name)
    if field is None:
        raise ValueError("Unknown relationship.")
    targets = field.related_model._default_manager.db_manager(alias)
    return list(targets.using(alias).filter(**{field.related_query_name(): instance}))


@contextmanager
def project_links(instance: models.Model, projected: models.Model) -> Generator[None]:
    """Validate the proposed links on the corresponding partial-update row."""
    links = proposed_links(instance)
    if links is None:
        yield
    else:
        # propose_links clears its own selection map when the context closes.
        with propose_links(links.values.copy(), projected):
            yield

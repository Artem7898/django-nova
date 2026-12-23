"""Validate integer relationship keys before Django can coerce them."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, cast

from django.core.exceptions import ValidationError
from django.db import models

from nova.typing.fields import TypedField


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

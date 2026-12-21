"""Validate integer relationship keys before Django can coerce them."""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError


def integer_key(value: object) -> int:
    """Accept integer tokens, rejecting floats and bool before lookup or deduplication."""
    if isinstance(value, str):
        token = value.strip()
        if not re.fullmatch(r"[+-]?[0-9]+", token):
            raise ValidationError("Expected an integer key.", code="invalid_pk_value")
        # Bound conversion before either Python or a database driver can overflow.
        if len(token.lstrip("+-0")) > 19:
            raise ValidationError("Integer key out of range.", code="invalid_choice")
        number = int(token.lstrip("+-0") or "0")
        value = -number if token.startswith("-") else number
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("Expected an integer key.", code="invalid_choice")
    if not -(2**63) <= value < 2**63:
        raise ValidationError("Integer key out of range.", code="invalid_choice")
    return value

"""Precision and range checks independent of a database's primary key width."""

from decimal import Decimal, localcontext

import pytest
from django.core.exceptions import ValidationError

from nova.validation._m2m import integer_key


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (float(2**53 - 1), 2**53 - 1),
        (-float(2**53 - 1), 1 - 2**53),
        (2**53 + 1, 2**53 + 1),
        (Decimal(2**53 + 1), 2**53 + 1),
        (Decimal(-(2**63)), -(2**63)),
        (Decimal(2**63 - 1), 2**63 - 1),
        (Decimal("-7.000"), -7),
        (Decimal("7E+2"), 700),
        (str(-(2**63)), -(2**63)),
        (str(2**63 - 1), 2**63 - 1),
        ("-0007", -7),
        ("+000", 0),
        ("+" + "0" * 5000 + "1", 1),
    ],
)
def test_integer_key_is_exact_even_with_low_decimal_precision(value, expected):
    with localcontext() as context:
        context.prec = 3
        key = integer_key(value)
    assert type(key) is int
    assert key == expected


@pytest.mark.parametrize(
    "value",
    [
        float(2**53 + 1),
        -float(2**53 + 1),
        float(2**53 + 2),
        -float(2**53 + 2),
        float("inf"),
        float("-inf"),
        -1.5,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("1e-999999"),
        Decimal("-7.0000000000000000000000000001"),
        False,
    ],
)
def test_integer_key_rejects_unsafe_numbers(value):
    with pytest.raises(ValidationError) as exc:
        integer_key(value)
    assert exc.value.code == "invalid_choice"
    assert exc.value.messages == ["Expected an integer key."]


@pytest.mark.parametrize(
    "value",
    [
        Decimal("1e999999"),
        Decimal(2**63),
        Decimal(-(2**63) - 1),
        2**63,
        -(2**63) - 1,
        str(2**63),
        "1" + "0" * 19,
    ],
)
def test_integer_key_rejects_overflow(value):
    with pytest.raises(ValidationError) as exc:
        integer_key(value)
    assert exc.value.code == "invalid_choice"
    assert exc.value.messages == ["Integer key out of range."]


@pytest.mark.parametrize(
    "token", ["1.0", "1e0", "1_0", "", " ", "\N{FULLWIDTH DIGIT ONE}\N{FULLWIDTH DIGIT TWO}"]
)
def test_integer_key_preserves_invalid_token_errors(token):
    with pytest.raises(ValidationError) as exc:
        integer_key(token)
    assert exc.value.code == "invalid_pk_value"
    assert exc.value.messages == ["Expected an integer key."]

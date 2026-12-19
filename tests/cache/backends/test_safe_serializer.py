"""The default wire format is data only, including when the writer is untrusted."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID

import pytest

from nova.cache.backends import serializers


def test_safe_roundtrip_retains_nested_types_and_tag_like_user_values():
    codec = serializers.SafeSerializer()
    data = {
        "types": (
            b"\x00\xff",
            Decimal("-1.2300"),
            date(2026, 12, 1),
            datetime(2026, 12, 1, 1, 2, 3, 4, UTC, fold=1),
            time(23, 5, 6, 7, timezone(timedelta(hours=-4)), fold=1),
            timedelta(days=-7, microseconds=1),
            UUID(int=42),
        ),
        "tag": ["bytes", "Zm9v"],
        "nested": [None, False, 0, 2.5, {"tuple": ["Нова", {}]}],
    }
    loaded = codec.loads(codec.dumps(data))
    assert loaded == data
    assert type(loaded["types"]) is tuple
    assert tuple(map(type, loaded["types"])) == tuple(map(type, data["types"]))
    assert loaded["types"][1].as_tuple() == data["types"][1].as_tuple()
    assert loaded["types"][3].fold == loaded["types"][4].fold == 1
    assert codec.loads(codec.dumps(None)) is None


def test_old_payloads_are_rejected_without_deserialization():
    old = serializers.PickleSerializer().dumps([1, 2])
    legacy_json = serializers.JSONSerializer().dumps([1, 2])
    codec = serializers.SafeSerializer()
    with patch("pickle.loads", side_effect=AssertionError("pickle used")) as decoder:
        for raw in (old, legacy_json, b"nova:safe:v0:null", b"nova:safe:v1:" + old):
            with pytest.raises(serializers.InvalidCachePayloadError):
                codec.loads(raw)
        decoder.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"null null",
        b"NaN",
        b"1e1000",
        b"{}",
        b"[]",
        b'["os.system","anything"]',
        b'["bytes","!"]',
        b'["decimal","NaN"]',
        b'["decimal",""]',
        b'["uuid",1234]',
        b'["datetime",["2026-01-02T00:00:00",2]]',
        b'["time",["12:30:00",true]]',
        b'["timedelta",true]',
        b'["timedelta",12345678901234567890123]',
        b'["tuple","foo"]',
        b'["list",[["unknown",null]]]',
        b'["dict",[["k",0],["k",1]]]',
        b'["dict",[[true,42]]]',
        b'["dict",[["k",1,2]]]',
        b'["list",[' * 1000 + b"null" + b"]]" * 1000,
    ],
)
def test_bad_payload_is_a_distinct_error_not_a_cached_none(body):
    with pytest.raises(serializers.InvalidCachePayloadError):
        serializers.SafeSerializer().loads(b"nova:safe:v1:" + body)


@pytest.mark.parametrize(
    "value", [object(), {1: "x"}, {"bad": [object()]}, {1}, float("nan"), Decimal("Infinity")]
)
def test_no_implicit_coercion(value):
    with pytest.raises(TypeError):
        serializers.SafeSerializer().dumps(value)

"""
Serialization strategies for cache backends.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import pickle
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, cast
from uuid import UUID

logger = logging.getLogger(__name__)


class CacheSerializer(Protocol):
    """
    Contract for cache payload serializers.
    """

    def dumps(self, value: Any) -> bytes: ...

    def loads(self, value: bytes) -> Any: ...


class PickleSerializer:
    """
    Explicit opt-in for trusted stores containing arbitrary Python objects.

    Use only on stores where every writer is trusted to execute Python code.
    Implements graceful degradation: corrupted data returns None
    instead of crashing the application.
    """

    def dumps(self, value: Any) -> bytes:
        return pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)

    def loads(self, value: bytes) -> Any:
        try:
            return pickle.loads(value)
        except Exception:
            logger.warning(
                "Failed to deserialize cache payload, treating as cache miss.",
                exc_info=True,
            )
            return None


def _check_json(value: object) -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in cast("list[object]", value):
            _check_json(item)
        return
    if type(value) is dict:
        for key, item in cast("dict[object, object]", value).items():
            if type(key) is not str:
                raise TypeError("JSON cache objects require string keys")
            _check_json(item)
        return
    raise TypeError("Expected a finite JSON value")


class JSONSerializer:
    """Data-only JSON storage. No pickle fallback, type hooks or implicit coercion."""

    _prefix = b"nova:json:v1:"

    def dumps(self, value: Any) -> bytes:
        _check_json(value)
        return self._prefix + json.dumps(value, allow_nan=False).encode("utf-8")

    def loads(self, value: bytes) -> Any:
        if not value.startswith(self._prefix):
            return None
        try:
            data: object = json.loads(value[len(self._prefix) :])
            _check_json(data)
        except (TypeError, ValueError, RecursionError):
            return None
        return data


class InvalidCachePayloadError(ValueError):
    """The value is unreadable or belongs to another wire format."""


def _is_scalar(value: object) -> bool:
    return (
        value is None
        or type(value) in (str, bool, int)
        or (type(value) is float and math.isfinite(value))
    )


def _encode(value: object, depth: int = 0) -> object:
    if depth > 64:
        raise ValueError("Cache payload is too deeply nested")
    if _is_scalar(value):
        return value
    # Every container has an explicit tag, so user data can never mimic a tag.
    if type(value) in (list, tuple):
        items = cast("list[object] | tuple[object, ...]", value)
        return [type(value).__name__, [_encode(item, depth + 1) for item in items]]
    if type(value) is dict:
        pairs: list[list[object]] = []
        for key, item in cast("dict[object, object]", value).items():
            if type(key) is not str:
                raise TypeError("Safe cache objects require string keys")
            pairs.append([key, _encode(item, depth + 1)])
        return ["dict", pairs]
    if type(value) is bytes:
        return ["bytes", base64.b64encode(value).decode("ascii")]
    if type(value) is Decimal and value.is_finite():
        return ["decimal", str(value)]
    if type(value) is UUID:
        return ["uuid", value.hex]
    if type(value) is date:
        return ["date", value.isoformat()]
    if type(value) is datetime or type(value) is time:
        return [type(value).__name__, [value.isoformat(), value.fold]]
    if type(value) is timedelta:
        return ["timedelta", value // timedelta(microseconds=1)]
    raise TypeError("Unsupported safe cache value")


def _decode(node: object, depth: int = 0) -> object:
    if depth > 64:
        raise ValueError
    if _is_scalar(node):
        return node
    if type(node) is not list:
        raise ValueError
    tag, body = cast("list[object]", node)
    if type(tag) is not str:
        raise ValueError
    if type(body) is list:
        items = cast("list[object]", body)
        if tag in ("list", "tuple"):
            decoded = [_decode(item, depth + 1) for item in items]
            return decoded if tag == "list" else tuple(decoded)
        if tag == "dict":
            result: dict[str, object] = {}
            for pair in items:
                if type(pair) is not list:
                    raise ValueError
                key, item = cast("list[object]", pair)
                if type(key) is not str or key in result:
                    raise ValueError
                result[key] = _decode(item, depth + 1)
            return result
        if tag in ("datetime", "time"):
            text, fold = items
            if type(text) is not str or type(fold) is not int or fold not in (0, 1):
                raise ValueError
            clock = datetime.fromisoformat(text) if tag == "datetime" else time.fromisoformat(text)
            return clock.replace(fold=fold)
    elif tag == "timedelta" and type(body) is int:
        return timedelta(microseconds=body)
    elif type(body) is str:
        if tag == "bytes":
            return base64.b64decode(body, validate=True)
        if tag == "decimal":
            number = Decimal(body)
            if number.is_finite():
                return number
        if tag == "uuid":
            return UUID(body)
        if tag == "date":
            return date.fromisoformat(body)
    raise ValueError


class SafeSerializer:
    """Versioned data-only cache values. Datetimes preserve the UTC offset and fold."""

    _prefix = b"nova:safe:v1:"

    def dumps(self, value: object) -> bytes:
        data = json.dumps(_encode(value), allow_nan=False, separators=(",", ":"))
        return self._prefix + data.encode("utf-8")

    def loads(self, value: bytes) -> object:
        if type(value) is not bytes or not value.startswith(self._prefix):
            raise InvalidCachePayloadError("Unknown cache format")
        try:
            return _decode(json.loads(value[len(self._prefix) :].decode("utf-8")))
        except (ValueError, InvalidOperation, OverflowError, RecursionError):
            raise InvalidCachePayloadError("Malformed cache data") from None

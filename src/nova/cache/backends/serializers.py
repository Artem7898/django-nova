"""
Serialization strategies for cache backends.
"""

from __future__ import annotations

import json
import logging
import math
import pickle
from typing import Any, Protocol, cast

logger = logging.getLogger(__name__)


class CacheSerializer(Protocol):
    """
    Contract for cache payload serializers.
    """

    def dumps(self, value: Any) -> bytes: ...

    def loads(self, value: bytes) -> Any: ...


class PickleSerializer:
    """
    Default serializer for arbitrary Python objects.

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

"""
Decorators for task registration.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Coroutine
from inspect import Parameter, signature
from typing import Any

from nova.tasks.engine import get_engine

TaskFunc = Callable[..., Coroutine[Any, Any, Any]]


_SCHEDULE_KEYS = frozenset({"delay", "max_retries", "retry_delay"})
_METHOD_KEYS = frozenset({"func", "self"})


def _handler_keys(func: TaskFunc) -> set[str]:
    """Find handler keywords that would collide with submit() parameters."""
    try:
        parameters = signature(func).parameters.values()
    except Exception:
        # Builtins and custom __signature__ descriptors can fail inspection.
        # Without explicit parameters, keep all scheduling options on the queue.
        if not callable(func):
            raise
        return set(_METHOD_KEYS)

    keys: set[str] = set()
    for param in parameters:
        if param.kind is Parameter.VAR_KEYWORD:
            keys.update(_METHOD_KEYS)
        elif param.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            keys.add(param.name)
    return keys & (_METHOD_KEYS | _SCHEDULE_KEYS)


def nova_task(name: str | None = None) -> Callable[[TaskFunc], TaskFunc]:
    """
    Marks an async function as a Nova background task.
    """

    def decorator(func: TaskFunc) -> TaskFunc:
        handler_keys = _handler_keys(func)

        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> str:
            engine = get_engine()
            if handler_keys.isdisjoint(kwargs):
                return engine.submit(func, *args, **kwargs)

            # Bind the payload together so **kwargs retains the caller's order.
            options = {
                key: kwargs.pop(key)
                for key in _SCHEDULE_KEYS
                if key in kwargs and key not in handler_keys
            }
            target = functools.update_wrapper(functools.partial(func, **kwargs), func)
            return engine.submit(target, *args, **options)

        # Safe attribute access for strict type checkers (Callable has no __name__)
        wrapper._nova_task_name = name or getattr(func, "__name__", "unknown")  # type: ignore
        wrapper._is_nova_task = True  # type: ignore
        return wrapper  # type: ignore

    return decorator

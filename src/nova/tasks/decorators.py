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


def nova_task(name: str | None = None) -> Callable[[TaskFunc], TaskFunc]:
    """
    Marks an async function as a Nova background task.
    """

    def decorator(func: TaskFunc) -> TaskFunc:
        # Bind only explicit handler keywords that submit() would consume.
        # A **kwargs catch-all still allows scheduling options.
        handler_keys = {
            param.name
            for param in signature(func).parameters.values()
            if param.kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
            and param.name in {"delay", "max_retries", "retry_delay", "func", "self"}
        }

        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> str:
            engine = get_engine()
            if bound := {key: kwargs.pop(key) for key in handler_keys if key in kwargs}:
                target = functools.update_wrapper(functools.partial(func, **bound), func)
                return engine.submit(target, *args, **kwargs)
            return engine.submit(func, *args, **kwargs)

        # Safe attribute access for strict type checkers (Callable has no __name__)
        wrapper._nova_task_name = name or getattr(func, "__name__", "unknown")  # type: ignore
        wrapper._is_nova_task = True  # type: ignore
        return wrapper  # type: ignore

    return decorator

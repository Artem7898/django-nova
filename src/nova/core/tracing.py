# NOVA_TRACING_V2
"""Distributed tracing layer for Django Nova using OpenTelemetry.

The tracing layer is intentionally optional:

- OpenTelemetry may be unavailable.
- Ordinary telemetry exceptions do not replace business results or errors.
- When OpenTelemetry is unavailable, ``nova_span()`` yields ``None``.
- Public APIs remain strongly typed without leaking OpenTelemetry's
  optional dependency into the rest of Nova.
"""

from __future__ import annotations

import functools
import inspect
from asyncio import CancelledError
from collections.abc import Awaitable, Callable, Generator
from contextlib import AbstractContextManager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, ParamSpec, TypeVar, cast

from django.conf import settings

if TYPE_CHECKING:
    from opentelemetry import trace as trace
    from opentelemetry.trace import Span, Tracer

P = ParamSpec("P")
R = TypeVar("R")

SpanAttribute = str | int | float | bool
SpanValue = SpanAttribute | None


# ---------------------------------------------------------------------------
# Optional OpenTelemetry boundary
# ---------------------------------------------------------------------------

try:
    from opentelemetry import trace
    from opentelemetry.trace import Status as OtelStatus
    from opentelemetry.trace import StatusCode as OtelStatusCode

    _otel_available = True
except ImportError:
    trace = None
    OtelStatus = None
    OtelStatusCode = None
    _otel_available = False


OTEL_AVAILABLE: bool = _otel_available


def get_tracer(name: str = "nova") -> Tracer | None:
    """
    Return an OpenTelemetry tracer when available.

    The optional dependency is isolated inside this function. Nova callers
    only see ``Tracer | None`` and never need to know how OpenTelemetry
    was imported.
    """
    if not OTEL_AVAILABLE or trace is None:
        return None

    # Resolve the switch at call time, including for previously decorated functions.
    if not settings.configured or not getattr(settings, "NOVA_TRACING_ENABLED", True):
        return None

    try:
        return trace.get_tracer(name)
    except Exception:
        return None


def _error_category(exc: Exception) -> str:
    """Report only known categories, even for dynamically named subclasses."""
    for category in (TimeoutError, OSError, ValueError, TypeError, LookupError, RuntimeError):
        if issubclass(type(exc), category):
            return category.__name__
    return "Exception"


@dataclass(slots=True)
class _SpanOutcome:
    # Child tasks can outlive this scope. Avoid retaining the provider's span.
    object_id: int
    failed: bool = False


_active_spans: ContextVar[tuple[_SpanOutcome, ...]] = ContextVar("nova_active_spans", default=())


def set_span_error(span: Span | None, category: str) -> None:
    """Report a sanitized error category, including failures handled inside a span."""
    if span is not None and OtelStatus is not None and OtelStatusCode is not None:
        # The public Span API supports writing status but need not expose it.
        for outcome in reversed(_active_spans.get()):
            if outcome.object_id == id(span):
                outcome.failed = True
                break
        with suppress(Exception):
            span.set_status(OtelStatus(OtelStatusCode.ERROR, category))


@contextmanager
def nova_span(
    name: str,
    **attributes: SpanValue,
) -> Generator[Span | None, None, None]:
    """Trace an operation without letting ordinary telemetry errors escape.

    Failed setup falls back to yielding None. Recording and teardown are
    best-effort. Business exceptions are always re-raised, even when the
    provider context manager requests suppression or fails during exit.
    Cancellation and other BaseException subclasses from the body propagate.

    This boundary guards Nova's telemetry calls, not direct span method calls
    made by application code. Provider BaseException signals are not suppressed.
    """
    span_context: AbstractContextManager[Span] | None = None
    span: Span | None = None

    try:
        tracer = get_tracer(name)
        if tracer is not None:
            otel_attributes: dict[str, SpanAttribute] = {
                key: value for key, value in attributes.items() if value is not None
            }
            span_context = tracer.start_as_current_span(
                name,
                attributes=otel_attributes,
            )
            span = span_context.__enter__()
    except Exception:
        # Do not enclose the business yield in this fallback handler:
        # otherwise a body exception could cause a second execution.
        span_context = None

    if span_context is None:
        yield None
        return

    outcome = _SpanOutcome(id(span))
    token = _active_spans.set((*_active_spans.get(), outcome))
    try:
        yield span
    except BaseException as exc:
        if span is not None and isinstance(exc, Exception):
            category = _error_category(exc)
            with suppress(Exception):
                span.record_exception(RuntimeError(category))
            set_span_error(span, category)

        with suppress(Exception):
            # Providers can automatically record any exception passed to exit.
            if isinstance(exc, CancelledError):
                span_context.__exit__(CancelledError, CancelledError(), None)
            else:
                span_context.__exit__(None, None, None)
        raise
    else:
        with suppress(Exception):
            if (
                not outcome.failed
                and span is not None
                and OtelStatus is not None
                and OtelStatusCode is not None
            ):
                # Also preserve errors set directly by callers on readable SDK spans.
                status = getattr(span, "status", None)
                if getattr(status, "status_code", None) is not OtelStatusCode.ERROR:
                    span.set_status(OtelStatus(OtelStatusCode.OK))
        with suppress(Exception):
            span_context.__exit__(None, None, None)
    finally:
        # Async generators may be closed in a different context. Its bindings
        # belong to the closing task and cannot be reset with the original token.
        with suppress(ValueError):
            _active_spans.reset(token)


# ---------------------------------------------------------------------------
# Typed decorators
# ---------------------------------------------------------------------------


def _trace_decorator(
    component: str,
    action: str,
    **extra_attrs: SpanAttribute,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Build a strongly typed tracing decorator."""

    def decorator(
        func: Callable[P, R],
    ) -> Callable[P, R]:
        if not OTEL_AVAILABLE:
            return func

        span_name = f"{component}.{action}"
        attributes: dict[str, SpanAttribute] = {
            "nova.component": component,
            f"nova.{component}.action": action,
        }
        attributes.update(extra_attrs)

        if inspect.iscoroutinefunction(func):
            async_func = cast(Callable[P, Awaitable[object]], func)

            @functools.wraps(func)
            async def async_wrapper(
                *args: P.args,
                **kwargs: P.kwargs,
            ) -> object:
                with nova_span(span_name, **attributes):
                    return await async_func(*args, **kwargs)

            # Runtime detection selects the coroutine branch; preserve the
            # original callable's parameter and return types for callers.
            return cast(Callable[P, R], async_wrapper)

        @functools.wraps(func)
        def wrapper(
            *args: P.args,
            **kwargs: P.kwargs,
        ) -> R:
            with nova_span(span_name, **attributes):
                return func(*args, **kwargs)

        return wrapper

    return decorator


def trace_model(
    operation: str = "execute",
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to trace Django model operations."""
    return _trace_decorator(
        component="model",
        action=operation,
    )


def trace_cache(
    operation: str = "get",
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to trace cache operations."""
    return _trace_decorator(
        component="cache",
        action=operation,
    )


def trace_task(
    operation: str = "run",
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to trace background task execution."""
    return _trace_decorator(
        component="task",
        action=operation,
    )


def trace_validation(
    schema_name: str = "unknown",
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator to trace Pydantic validation."""
    return _trace_decorator(
        component="validation",
        action="validate",
        schema=schema_name,
    )


__all__ = [
    "OTEL_AVAILABLE",
    "get_tracer",
    "nova_span",
    "trace_cache",
    "trace_model",
    "trace_task",
    "trace_validation",
]

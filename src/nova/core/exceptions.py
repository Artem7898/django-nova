"""
Nova exception hierarchy.

Design principle: All Nova exceptions wrap Django exceptions
with additional context for debugging and logging.
"""

from __future__ import annotations

from collections.abc import Collection

from django.core.exceptions import ValidationError as DjangoValidationError

_DJANGO_ERROR_CODES = frozenset(
    {
        "blank",
        "invalid",
        "invalid_choice",
        "max_decimal_places",
        "max_digits",
        "max_length",
        "max_value",
        "max_whole_digits",
        "min_length",
        "min_value",
        "null",
        "required",
        "unique",
        "unique_for_date",
        "unique_together",
    }
)


def django_validation_code(code: object) -> str:
    """Keep only standard codes that cannot contain input from custom validators."""
    return code if type(code) is str and code in _DJANGO_ERROR_CODES else "invalid"


def django_validation_details(
    exc: Exception, *, fields: Collection[str] = (), fallback: str = "non_field_errors"
) -> dict[str, str]:
    """Project validation errors onto trusted metadata without formatting messages."""
    if not isinstance(exc, DjangoValidationError):
        return {fallback: "invalid"}
    errors = exc.error_dict if hasattr(exc, "error_dict") else {fallback: exc.error_list}
    details: dict[str, str] = {}
    for name, failures in errors.items():
        key = name if type(name) is str and name in fields else fallback
        code = failures[0].code if failures else None
        details.setdefault(key, django_validation_code(code))
    return details or {fallback: "invalid"}


class NovaError(Exception):
    """Base exception for all Nova errors."""

    def __init__(self, message: str, *, details: dict[str, str] | None = None) -> None:
        self.details = details or {}
        super().__init__(message)

    def __str__(self) -> str:
        base = super().__str__()
        if self.details:
            details_str = ", ".join(f"{k}={v}" for k, v in self.details.items())
            return f"{base} [{details_str}]"
        return base


class NovaValidationError(NovaError):
    """Raised when unified validation fails."""

    @classmethod
    def from_django(cls, exc: Exception) -> NovaValidationError:
        """Convert Django ValidationError to Nova ValidationError."""
        return cls(
            "Django validation failed.",
            details={"source": "django", **django_validation_details(exc)},
        )


class NovaCacheError(NovaError):
    """Raised on cache operation failure."""

    def __init__(self, message: str, *, cache_key: str | None = None) -> None:
        details: dict[str, str] = {}
        if cache_key:
            details["cache_key"] = cache_key[:16]
        super().__init__(message, details=details)


class NovaConfigurationError(NovaError):
    """Raised on incorrect Nova configuration."""

    def __init__(self, message: str, *, setting: str | None = None) -> None:
        details: dict[str, str] = {}
        if setting:
            details["setting"] = setting
        super().__init__(message, details=details)


class NovaAsyncError(NovaError):
    """Raised on async operation failure."""

    def __init__(self, message: str, *, operation: str | None = None) -> None:
        details: dict[str, str] = {}
        if operation:
            details["operation"] = operation
        super().__init__(message, details=details)


class NovaRateLimitError(NovaError):
    """Raised when a rate limit is exceeded."""

    def __init__(self, message: str, *, limit: int = 0, window_secs: int = 0) -> None:
        details: dict[str, str] = {"limit": str(limit), "window_secs": str(window_secs)}
        super().__init__(message, details=details)


class NovaWarning(Warning):
    """Warning for non-fatal Nova issues."""

    pass

"""Translate validation failures only at the generated serializer's save boundary."""

from __future__ import annotations

from typing import Any, cast, get_args

from pydantic_core.core_schema import ErrorType
from rest_framework.exceptions import ErrorDetail
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.settings import api_settings

from nova.core.exceptions import NovaValidationError, django_validation_code

_PYDANTIC_CODES = frozenset(get_args(ErrorType))
_DJANGO_STAGES = frozenset(
    f"Django {stage} validation failed." for stage in ("field", "model", "uniqueness", "constraint")
)


class SaveValidationError(DRFValidationError, NovaValidationError):
    """DRF handles .detail. Existing Nova callers can still catch and inspect .details."""

    def __init__(self, failure: NovaValidationError, fields: Any) -> None:
        non_field_key: str = cast(Any, api_settings).NON_FIELD_ERRORS_KEY
        codes: dict[str, str] = {}
        for key, code in failure.details.items():
            field = key if type(key) is str and key in fields else non_field_key
            if type(code) is not str or code not in _PYDANTIC_CODES:
                code = django_validation_code(code)
            codes.setdefault(field, code)
        if not codes:
            codes[non_field_key] = "invalid"

        # Only preserve known validation stages, never arbitrary text from a hook.
        stage = failure.args[0] if failure.args else None
        message = (
            stage if type(stage) is str and stage in _DJANGO_STAGES else "Model validation failed."
        )
        NovaValidationError.__init__(self, message, details=codes)
        # Supply the normalized dictionary of ErrorDetail lists DRF expects.
        self.detail = {
            field: [ErrorDetail(f"Invalid value ({code}).", code=code)]
            for field, code in codes.items()
        }

    def __str__(self) -> str:
        return NovaValidationError.__str__(self)

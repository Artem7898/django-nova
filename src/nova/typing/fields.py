"""Typed wrappers for scalar Django fields and PostgreSQL arrays.

The type parameter documents the Python value type; it does not perform runtime
validation. Conversion and validation are delegated to the inner Django field.
Relations, file descriptors, and automatic timestamp hooks require additional
integration and are not covered by this wrapper contract.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, LiteralString, Protocol, cast, overload

from django.db import models
from django.db.models.expressions import Col

if TYPE_CHECKING:
    _Field = models.Field[Any, Any]
else:
    # Django's Field supports type arguments only in the stubs.
    _Field = models.Field


class _FieldWithLiteralName(Protocol):
    @property
    def name(self) -> LiteralString: ...


class _CloneableField(Protocol):
    def clone(self) -> models.Field[Any, Any]: ...


class TypedField[T](_Field):
    """Preserve field behavior and reconstructible migration metadata."""

    def __init__(
        self,
        inner_field: models.Field[Any, Any],
        **kwargs: Any,
    ) -> None:
        # Explicit overrides must affect conversion/validation and DB metadata
        # consistently, without modifying the caller's original field.
        if kwargs:
            _, _, args, inner_kwargs = inner_field.deconstruct()
            inner_kwargs.update(kwargs)
            inner_field = type(inner_field)(*args, **inner_kwargs)

        self._inner_field = inner_field
        # Call the base implementation to copy only common Django options;
        # specialized options (e.g. decimal_places) stay on the inner field.
        _, _, _, common_kwargs = _Field.deconstruct(inner_field)
        super().__init__(**common_kwargs)

    # django-stubs assumes a bound field. Retain its narrower return for
    # statically known names and allow None for ordinary fields and clones.
    @overload
    def deconstruct(self: _FieldWithLiteralName) -> tuple[str, str, list[Any], dict[str, Any]]: ...

    @overload
    def deconstruct(self) -> tuple[str | None, str, list[Any], dict[str, Any]]: ...

    def deconstruct(self) -> tuple[str | None, str, list[Any], dict[str, Any]]:
        name, path, _, kwargs = super().deconstruct()
        # Include explicit values even where they equal Django defaults:
        # null=False must override an inner field originally using null=True.
        for option in (
            "primary_key",
            "max_length",
            "unique",
            "blank",
            "null",
            "db_index",
            "default",
            "db_default",
            "editable",
            "serialize",
            "choices",
            "help_text",
            "db_column",
            "db_comment",
            "unique_for_date",
            "unique_for_month",
            "unique_for_year",
        ):
            kwargs[option] = getattr(self, option)
        # Keep the inner field consistent when removing an existing DB default.
        inner = cast(_CloneableField, self._inner_field).clone()
        inner.db_default = self.db_default

        # Django expects an absent DB default to be omitted from migration kwargs.
        if self.db_default is models.NOT_PROVIDED:
            kwargs.pop("db_default", None)

        return name, path, [inner], kwargs

    def to_python(self, value: Any) -> Any:
        return self._inner_field.to_python(value)

    def get_col(
        self,
        alias: str,
        output_field: models.Field[Any, Any] | None = None,
    ) -> Col:
        # Keep the bound wrapper as the SQL column target, but expose the
        # concrete inner field to backend and field-level read converters.
        # Decimal converters need its precision/context; JSON needs from_db_value.
        if output_field is None or output_field is self:
            output_field = self._inner_field
        return Col(alias, self, output_field)

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        # A regular Col already ran the inner field's converters via get_col().
        # ArrayField instead calls this method directly for each element.
        if expression.output_field is self._inner_field:
            return value
        convert = getattr(self._inner_field, "from_db_value", None)
        return value if convert is None else convert(value, expression, connection)

    def validate(self, value: Any, model_instance: models.Model | None) -> None:
        # ArrayField checks its elements in two separate passes.
        self._inner_field.validate(value, model_instance)

    def run_validators(self, value: Any) -> None:
        self._inner_field.run_validators(value)

    def clean(self, value: Any, model_instance: models.Model | None) -> Any:
        return self._inner_field.clean(value, model_instance)

    def get_internal_type(self) -> str:
        # Django looks up column checks by internal type during both creation
        # and alteration. Its SQL parameters must still use our bound column.
        return self._inner_field.get_internal_type()

    def db_type(self, connection: Any) -> str | None:
        return self._inner_field.db_type(connection)

    @property
    def db_collation(self) -> str | None:
        # PostgreSQL also checks this attribute when choosing index operator classes.
        return getattr(self._inner_field, "db_collation", None)

    def db_parameters(self, connection: Any) -> dict[str, str | None]:
        # Preserve column checks from the bound wrapper. The inner field can
        # lack the column name used by Django to render those checks.
        params = super().db_parameters(connection)
        if self.db_collation is not None:
            params["collation"] = self.db_collation
        return params

    def get_prep_value(self, value: Any) -> Any:
        return self._inner_field.get_prep_value(value)

    def get_db_prep_value(
        self,
        value: Any,
        connection: Any,
        prepared: bool = False,
    ) -> Any:
        return self._inner_field.get_db_prep_value(value, connection, prepared=prepared)

    def get_db_prep_save(self, value: Any, connection: Any) -> Any:
        return self._inner_field.get_db_prep_save(value, connection)

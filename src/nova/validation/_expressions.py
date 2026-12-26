"""Preview deterministic local F assignments on the write database before UPDATE."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn

from django.db import DatabaseError, connections, models
from django.db.models.expressions import CombinedExpression
from django.db.models.functions import Round

from nova.core.exceptions import NovaValidationError
from nova.typing.django import get_model_field, get_model_pk


def unsupported_expression(name: str) -> NoReturn:
    raise NovaValidationError(
        "Unsupported expression for a validated save. Use QuerySet.update() "
        "for database expressions on existing rows.",
        details={name: "unsupported_expression"},
    )


def _kind(field: Any) -> str:
    kind = field.get_internal_type()
    if kind.endswith(("IntegerField", "AutoField")):
        return "integer"
    if kind in {"CharField", "TextField"}:
        return "text"
    return kind


def _allowed(model: type[models.Model], value: Any, kind: str, *, operand: bool = False) -> bool:
    # Resolve local column names only. In particular, OuterRef and sliced F
    # expressions must not pass as simple references.
    if type(value) is models.F:
        if type(value.name) is not str:
            return False
        name = get_model_pk(model).name if value.name == "pk" else value.name
        field = get_model_field(model, name)
        return bool(
            field is not None
            and field.concrete
            and not field.is_relation
            and field.model._meta.concrete_model is model._meta.concrete_model
            and _kind(field) == kind
        )
    if kind not in {"integer", "DecimalField", "FloatField"}:
        return False
    if type(value) is models.Value and operand:
        literal = value.value
        return (
            type(literal) is int
            or (kind == "DecimalField" and type(literal) is Decimal)
            or (kind == "FloatField" and type(literal) is float)
        )
    return (
        type(value) is CombinedExpression
        and value.connector in {"+", "-", "*"}
        and _allowed(model, value.lhs, kind, operand=True)
        and _allowed(model, value.rhs, kind, operand=True)
    )


def expression_changed(name: str) -> NoReturn:
    raise NovaValidationError(
        "The expression result changed during the save.",
        details={name: "expression_changed"},
    )


def _sqlite_decimal(value: Decimal, column: Any, expression: Any) -> Decimal:
    # SQLite's annotation converter can append zeros. SQLite doesn't enforce
    # the target scale on UPDATE, so never discard a nonzero fractional part.
    quantum = Decimal((0, (1,), -column.decimal_places))
    try:
        # SQLite converts expressions to floats before Django reads them. A
        # tiny increment can disappear at 15 significant digits. For a direct
        # increment of this column, check the original literal as well.
        if (
            isinstance(expression, CombinedExpression)
            and expression.connector in {"+", "-"}
            and expression.lhs == models.F(column.name)
            and isinstance(expression.rhs, models.Value)
            and isinstance(expression.rhs.value, Decimal)
        ):
            step = expression.rhs.value
            if step.quantize(quantum, context=column.context.copy()) != step:
                return value  # Do not relax validation of the original preview.
        scaled = value.quantize(quantum, context=column.context.copy())
    except InvalidOperation:
        return value  # Leave overflow to the normal field validators.
    return scaled if scaled == value else value


@contextmanager
def preview(
    instance: models.Model,
    db: str,
    expressions: dict[str, Any],
    snapshot: Callable[[str, Any], object],
) -> Generator[dict[str, Any]]:
    """Use SQL for both evaluation and persistence, never stale Python arithmetic."""
    model = type(instance)
    pk = instance.pk
    rows = model._base_manager.using(db).select_for_update()
    aliases: dict[str, Any] = {}
    sqlite_decimals: dict[str, Any] = {}
    for name, expression in expressions.items():
        field = get_model_field(model, name)
        if (
            field is None
            or field.is_relation
            or field.primary_key
            or field in getattr(model._meta, "pk_fields", ())
            or field.generated
            or isinstance(field, models.FileField)
            or getattr(field, "auto_now", False)
            or field.model._meta.concrete_model is not model._meta.concrete_model
            or not _allowed(model, expression, _kind(field))
        ):
            unsupported_expression(name)
        alias = f"_nova_value_{len(aliases)}"
        while hasattr(model, alias):
            alias += "_"
        if _kind(field) == "DecimalField":
            # Use the destination column, including the inner field of TypedField.
            column = field.get_col(model._meta.db_table).output_field
            if connections[db].vendor == "postgresql":
                # NUMERIC rounds on assignment. A cast would also enforce precision
                # too early, raising DataError instead of a field validation error.
                expression = Round(expression, precision=column.decimal_places)
            elif connections[db].vendor == "sqlite":
                sqlite_decimals[alias] = column
        aliases[alias] = expression

    try:
        values = rows.values(**aliases).get(pk=pk)
    except model.DoesNotExist as exc:
        raise DatabaseError("Cannot evaluate an expression for a missing row.") from exc

    for alias, column in sqlite_decimals.items():
        if isinstance(values[alias], Decimal):
            values[alias] = _sqlite_decimal(values[alias], column, aliases[alias])

    # clean() may edit a nested object in place. Capture the SQL preview
    # before exposing any of its mutable values to the instance.
    candidates = {name: values[alias] for name, alias in zip(expressions, aliases, strict=True)}
    resolved = {name: snapshot(name, value) for name, value in candidates.items()}
    complete = False
    try:
        for name, value in candidates.items():
            setattr(instance, name, value)
        yield resolved
        # A hook or trigger may have changed the SQL inputs after validation.
        # Do not commit a different value, or leave an F() for the next save.
        stored = rows.values(*expressions).get(pk=pk)
        for name, expected in resolved.items():
            if snapshot(name, stored[name]) != expected:
                expression_changed(name)
            setattr(instance, name, stored[name])
        complete = True
    finally:
        if not complete:
            for name, expression in expressions.items():
                setattr(instance, name, expression)


def prepare_write(
    instance: models.Model,
    pk: Any,
    expressions: dict[str, Any],
    resolved: dict[str, Any],
    snapshot: Callable[[str, Any], object],
) -> None:
    """Restore the expressions only after the concrete candidate passes validation."""
    for name, expected in resolved.items():
        if instance.pk != pk or snapshot(name, getattr(instance, name)) != expected:
            expression_changed(name)
        setattr(instance, name, expressions[name])

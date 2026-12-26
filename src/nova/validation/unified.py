"""
Unified validation pipeline for Django Nova.

Pipeline:
    Pydantic -> Django fields -> Model.clean() -> Unique -> Constraints

The module deliberately keeps Django's dynamic field metadata behind
nova.typing.django. The validation pipeline itself operates only on
Nova's typed field contract.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.db.models.expressions import BaseExpression
from django.db.models.fields.files import FieldFile

from nova.core.exceptions import NovaValidationError, django_validation_details
from nova.typing.django import get_model_pk, is_concrete_field
from nova.validation import database
from nova.validation._expressions import unsupported_expression
from nova.validation._m2m import integer_key, is_integer_key_field
from nova.validation.field_compiler import is_pending_default

if TYPE_CHECKING:
    from nova.typing.models import NovaConfig, NovaModel


__all__ = ["validate_model_instance"]


def _get_model_config(
    instance: NovaModel,
) -> NovaConfig | None:
    """Return Nova configuration without coupling to _nova_config."""
    return getattr(type(instance), "_nova_config", None)


def _check_field_inputs(instance: NovaModel) -> None:
    """Reject unsafe inputs before schema traversal or Django field conversion."""
    for field in instance._meta.concrete_fields:
        value = vars(instance).get(field.attname)
        if value is None or is_pending_default(field, value):
            continue
        # The result is unknown until SQL runs. CharField.clean() can even
        # stringify an F() assignment when Pydantic validation is disabled.
        if isinstance(value, (models.F, models.Q, BaseExpression)):
            unsupported_expression(field.name)
        # A nested schema must not resolve a fractional key to a different row.
        if not isinstance(field, models.ForeignKey) or not is_integer_key_field(field):
            continue
        try:
            integer_key(value)
        except DjangoValidationError as exc:
            details = django_validation_details(exc, fallback=field.name)
        else:
            continue
        raise NovaValidationError("Django field validation failed.", details=details) from None


def _validate_pydantic(
    instance: NovaModel,
) -> None:
    """Validate complete model state against the Pydantic schema."""
    config = _get_model_config(instance)

    if config is None or not config.strict_validation:
        return

    _ = instance.to_pydantic()


def _validate_django_fields(
    instance: NovaModel,
    only: set[str] | None = None,
) -> None:
    """
    Run Django field-level validation through Nova's typing boundary.

    Only concrete database fields participate in field-level validation.
    Reverse relations, GenericForeignKey and other virtual fields are
    excluded by is_concrete_field().
    """
    for model_field in instance._meta.get_fields():
        pk_field = get_model_pk(type(instance))
        if not is_concrete_field(model_field) or isinstance(model_field, models.GeneratedField):
            continue
        if only is not None and model_field.attname not in only:
            continue

        value = getattr(
            instance,
            model_field.attname,
            None,
        )

        if model_field.auto_created and model_field is pk_field and value is None:
            continue
        if is_pending_default(model_field, value):
            continue

        try:
            cleaned_value = database.clean_field(instance, model_field, value)
        except DjangoValidationError as exc:
            details = django_validation_details(exc, fallback=model_field.name)
        else:
            setattr(instance, model_field.attname, cleaned_value)
            continue

        # Raise outside the handler to keep the original input out of __context__.
        raise NovaValidationError("Django field validation failed.", details=details) from None


def validate_database_values(stored: NovaModel, fields: set[str]) -> None:
    """Check rules that could not inspect concrete values before SQL."""
    _validate_pydantic(stored)
    if not fields:
        return
    _validate_django_fields(stored, only=fields)
    if type(stored).clean is models.Model.clean:
        return
    try:
        stored.clean()
    except DjangoValidationError as exc:
        names = {field.name for field in stored._meta.concrete_fields}
        details = django_validation_details(exc, fields=names)
    else:
        return
    raise NovaValidationError("Django model validation failed.", details=details) from None


def _validate_django_model(instance: NovaModel) -> None:
    """Preserve validation order and identify the failing stage without echoing inputs."""
    stage = "model"
    try:
        custom_clean = type(instance).clean is not models.Model.clean or "clean" in vars(instance)
        before = vars(instance).copy() if custom_clean else None
        # A shallow snapshot shares each FieldFile with the model. Capture
        # the name itself before a hook can rename the file in place.
        file_names = {
            name: value.name
            for name, value in (before or {}).items()
            if isinstance(value, FieldFile)
        }
        instance.clean()
        if before is not None:
            # Assignment replaces the value, but containers can be edited in
            # place. Recheck both without running the model hook a second time.
            changed = {
                field.attname
                for field in instance._meta.concrete_fields
                if before.get(field.attname) is not vars(instance).get(field.attname)
                or isinstance(before.get(field.attname), (dict, list, set, bytearray))
                or (
                    field.attname in file_names
                    and file_names[field.attname] != vars(instance)[field.attname].name
                )
            }
            if changed:
                _check_field_inputs(instance)
                _validate_django_fields(instance, only=changed)
                _validate_pydantic(instance)
        stage = "uniqueness"
        instance.validate_unique()
        stage = "constraint"
        instance.validate_constraints()
    except DjangoValidationError as exc:
        fields = {field.name for field in instance._meta.concrete_fields}
        details = django_validation_details(exc, fields=fields)
    else:
        return

    raise NovaValidationError(f"Django {stage} validation failed.", details=details) from None


def validate_model_instance(
    instance: NovaModel,
) -> None:
    """
    Execute Nova's complete ORM validation pipeline.

    Validation is intentionally fail-fast and follows this order:

        Pydantic
        -> Django fields
        -> Model.clean()
        -> Unique
        -> Constraints
    """
    _check_field_inputs(instance)
    _validate_pydantic(instance)
    _validate_django_fields(instance)
    _validate_django_model(instance)

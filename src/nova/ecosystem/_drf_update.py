"""Keep the serializer's validated write set through Django's SQL boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from nova.validation.serialization import pending_reference

if TYPE_CHECKING:
    from django.db import models


def update_instance(
    serializer: Any, instance: models.Model, validated_data: dict[str, Any]
) -> models.Model:
    """Mirror DRF's assignment order and persist only the selected columns."""
    from rest_framework import serializers
    from rest_framework.utils import model_meta

    cast(Any, serializers).raise_errors_on_nested_writes("update", serializer, validated_data)
    relations = cast(Any, model_meta).get_field_info(instance).relations
    links: dict[str, Any] = {}
    for name, value in validated_data.items():
        if name in relations and relations[name].to_many:
            links[name] = value
        else:
            setattr(instance, name, value)

    columns: set[str] = set()
    for field in instance._meta.concrete_fields:
        if field.primary_key or field.generated:
            continue
        if field.name in validated_data or field.attname in validated_data:
            columns.add(field.name)
        elif validated_data and (
            getattr(field, "auto_now", False) or pending_reference(instance, field) is not None
        ):
            # Include Django-managed timestamps and an assigned owner that
            # acquired its key after assignment. Ignore unrelated loaded fields.
            columns.add(field.name)

    # An empty write set still runs Nova's validation (including proposed
    # M2M links) but Django skips the UPDATE and its model save signals.
    instance.save(update_fields=columns)
    for name, values in links.items():
        getattr(instance, name).set(values)
    return instance

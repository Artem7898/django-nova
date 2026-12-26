"""Keep the serializer's validated write set through Django's SQL boundary."""

from __future__ import annotations

from typing import Any, NoReturn, cast

from django.db import models, router, transaction

from nova.typing.django import get_model_pk
from nova.validation.serialization import pending_reference


def _immutable_key(name: str) -> NoReturn:
    from rest_framework.exceptions import ValidationError

    raise ValidationError({name: ["The primary key cannot be changed."]}, code="immutable")


def check_identity(serializer: Any, instance: models.Model, attrs: dict[str, Any]) -> None:
    """Bind validation and late save overrides to the same primary key."""
    original = getattr(serializer, "_nova_update_pk", instance.pk)
    pk = get_model_pk(type(instance))
    changed = instance.pk != original or attrs.get("pk", original) != original
    # Django 5.2 exposes component fields for composite keys. Include parent
    # links too, since changing an inherited key can redirect a parent write.
    components = getattr(instance._meta, "pk_fields", ())
    for field in instance._meta.concrete_fields:
        if not field.primary_key and field not in components:
            continue
        for name in {field.name, field.attname}.intersection(attrs):
            value = attrs[name]
            if field.is_relation and isinstance(value, models.Model):
                value = getattr(value, cast(Any, field).target_field.attname)
            if value != getattr(instance, field.attname):
                changed = True
    if changed:
        _immutable_key(pk.name)
    serializer._nova_update_pk = original


def lock_parent(instance: models.Model, alias: str) -> None:
    """Reject stale writes, including link-only updates with no parent SQL."""
    from rest_framework.exceptions import ValidationError

    rows = type(instance)._base_manager.using(alias).select_for_update()
    if not rows.filter(pk=instance.pk).exists():
        raise ValidationError("The record no longer exists.", code="missing_instance")


def update_instance(
    serializer: Any, instance: models.Model, validated_data: dict[str, Any]
) -> models.Model:
    """Mirror DRF's assignment order and persist only the selected columns."""
    from rest_framework import serializers

    cast(Any, serializers).raise_errors_on_nested_writes("update", serializer, validated_data)
    check_identity(serializer, instance, validated_data)
    locked_alias = getattr(serializer, "_nova_locked_alias", None)
    if locked_alias is not None:
        return _persist(serializer, instance, validated_data, locked_alias)
    alias = router.db_for_write(type(instance), instance=instance)
    with transaction.atomic(using=alias):
        lock_parent(instance, alias)
        return _persist(serializer, instance, validated_data, alias)


def _persist(
    serializer: Any, instance: models.Model, validated_data: dict[str, Any], alias: str
) -> models.Model:
    from rest_framework.utils import model_meta

    original = instance.pk
    relations = cast(Any, model_meta).get_field_info(instance).relations
    links: dict[str, Any] = {}
    for name, value in validated_data.items():
        if name in relations and relations[name].to_many:
            links[name] = value
        else:
            setattr(instance, name, value)

    # check_identity already verified repeated keys. Composite key components
    # lack primary_key=True, but Django still forbids them in update_fields.
    components = getattr(instance._meta, "pk_fields", ())
    columns: set[str] = set()
    for field in instance._meta.concrete_fields:
        if field.primary_key or field.generated or field in components:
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
    instance.save(using=alias, update_fields=columns)
    for name, values in links.items():
        # A post_save receiver can change the key after the scalar UPDATE.
        # Check before binding each manager, inside the same transaction.
        current = instance.pk
        if current != original:
            pk = get_model_pk(type(instance))
            # Field cleaning can normalize a textual integer or UUID.
            if (
                current is None
                or type(current) is type(original)
                or cast(Any, pk).to_python(original) != current
            ):
                instance.pk = original
                _immutable_key(pk.name)
        getattr(instance, name).set(values)

    if serializer.instance is instance:
        _capture_response(serializer, instance, original, columns, alias)
    return instance


def _capture_response(
    serializer: Any,
    instance: models.Model,
    key: Any,
    columns: set[str],
    alias: str,
) -> None:
    """Read omitted response columns on the writer, preserving local drafts."""
    from rest_framework.exceptions import ValidationError

    sources = {
        field.source_attrs[0]
        for field in serializer.fields.values()
        if not field.write_only and field.source_attrs
    }
    keys = getattr(instance._meta, "pk_fields", ())
    projected = {
        field.name
        for field in instance._meta.concrete_fields
        if not field.primary_key
        and field not in keys
        and (field.name in sources or field.attname in sources)
    }
    # Read after hooks and link updates, before releasing the parent lock.
    # A full update with no omitted output columns needs no extra SELECT.
    if projected - columns:
        # A manager can join a relationship outside this projection.
        rows = type(instance)._base_manager.using(alias).select_related(None).prefetch_related(None)
        try:
            stored = rows.only(*projected).get(pk=key)
        except type(instance).DoesNotExist:
            raise ValidationError("The record no longer exists.", code="missing_instance") from None
        # Keep annotations used by declared serializer fields.
        for name in sources:
            if name in vars(instance) and name not in vars(stored):
                setattr(stored, name, vars(instance)[name])
        serializer._nova_response = (instance, stored)
    else:
        serializer.__dict__.pop("_nova_response", None)
    # Direct update() may follow an earlier read of serializer.data.
    serializer.__dict__.pop("_data", None)

"""Canonical Django ↔ Pydantic serialization."""

from __future__ import annotations

from collections.abc import Container
from contextlib import suppress
from datetime import datetime
from types import UnionType
from typing import Any, Protocol, Union, cast, get_args, get_origin

from django.core.exceptions import ObjectDoesNotExist
from django.db import models
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict
from pydantic_core import PydanticUndefined

from nova.query.relations import prefetch_field
from nova.typing.django import get_model_field
from nova.validation.database import pending_computation, record_loaded_key, validation_alias
from nova.validation.field_compiler import is_pending_default


def pending_reference(instance: models.Model, field: models.Field[Any, Any]) -> models.Model | None:
    """Return an assigned object whose key Django will copy during save."""
    if isinstance(field, models.ForeignKey):
        related = field.get_cached_value(instance, default=None)
        if (
            related
            and related.pk is not None
            and getattr(instance, field.attname) in field.empty_values
        ):
            return related
    return None


def _check_reference_key(key: Any, target: models.Field[Any, Any], owner: models.Model) -> None:
    """Compare the referenced column, including equivalent input forms of a key."""
    current = getattr(owner, target.attname)
    if key != current and target.to_python(key) != target.to_python(current):
        raise ValueError("The related object no longer matches the foreign key.")


def _check_reverse_reference(instance: models.Model, related: models.Model, link: Any) -> None:
    # Django can defer either join column. A joined profile also caches its
    # exact owner. Reassignment replaces or clears this forward cache.
    target = link.target_field
    if link.attname in vars(related) and target.attname in vars(instance):
        _check_reference_key(getattr(related, link.attname), target, instance)
    elif link.get_cached_value(related, default=None) is not instance:
        raise ValueError("The related object no longer references its cached owner.")


def _check_cached_links(
    instance: models.Model, schema: type[BaseModel], depth: int, exclude: Container[str] = ()
) -> None:
    """Reject moved links before replacing the cached graph with persisted values."""
    if depth >= 32:
        raise ValueError("Nested serialization exceeded 32 model levels.")
    for name, field in schema.model_fields.items():
        nested = _get_nested_schema(field.annotation)
        if nested is None or name in exclude:
            continue
        link = prefetch_field(type(instance), name)
        if not isinstance(link, (models.ForeignKey, models.OneToOneRel)):
            continue
        related = link.get_cached_value(instance, default=None)
        if related is None:
            continue
        if isinstance(link, models.ForeignKey):
            key = getattr(instance, link.attname)
            if key is not None:
                _check_reference_key(key, cast(Any, link).target_field, related)
        else:
            _check_reverse_reference(instance, related, cast(Any, link).field)
        _check_cached_links(related, nested, depth + 1)


def _stored_reference(instance: models.Model, relation: Any, alias: str) -> models.Model | None:
    """Read the target column on the write connection, independently of read routers."""
    reverse = isinstance(relation, models.OneToOneRel)
    link = cast(Any, relation).field if reverse else relation
    local, remote = link.attname, link.target_field.attname
    if reverse:
        local, remote = remote, local
    key = getattr(instance, local)
    if key is None:
        return None
    manager = relation.related_model._base_manager.db_manager(alias)
    try:
        related = manager.using(alias).get(**{remote: key})
    except relation.related_model.DoesNotExist:
        if reverse:
            return None
        raise ValueError("A related object is absent from the destination database.") from None
    if not reverse:
        record_loaded_key(instance, link, alias, key)
    return related


def _serialize_value(
    field: models.Field[Any, Any],
    value: Any,
) -> Any:
    """Convert a Django runtime value to a Pydantic-compatible value."""
    if value is None:
        return None

    if isinstance(field, models.FileField):
        return str(value)

    if isinstance(value, datetime) and field.get_internal_type() == "DateField":
        # An aware midnight may belong to another calendar day in Django's
        # default timezone. Project the stored date without changing the draft.
        return field.to_python(value)

    return value


def model_to_dict(
    instance: models.Model,
    *,
    schema_cls: type[BaseModel],
    for_validation: bool = False,
    exclude: Container[str] = (),
) -> dict[str, Any]:
    """Serialize schema-selected fields, including nested FK objects.

    Validation also projects schema-selected attributes of related objects.
    Skip top-level fields replaced by incoming values before reading them.
    Unloaded nested relations may execute synchronous database queries.
    """
    alias = validation_alias(instance) if for_validation else None
    if alias is not None:
        _check_cached_links(instance, schema_cls, 0, exclude)
    return _model_to_dict(
        instance,
        alias=alias,
        schema_cls=schema_cls,
        depth=0,
        from_attributes=for_validation,
        exclude=exclude,
    )


def _model_to_dict(
    instance: models.Model,
    *,
    schema_cls: type[BaseModel],
    depth: int,
    from_attributes: bool,
    alias: str | None = None,
    exclude: Container[str] = (),
) -> dict[str, Any]:
    """Recursively serialize concrete fields with bounded nesting."""
    if depth >= 32:
        raise ValueError(
            "Nested serialization exceeded 32 model levels; "
            "check the schema for recursive relations."
        )

    result: dict[str, Any] = {}

    for field in instance._meta.concrete_fields:
        schema_field = schema_cls.model_fields.get(field.name)
        if schema_field is None or field.name in exclude:
            continue
        if isinstance(field, models.GeneratedField) and (
            instance._state.adding
            or (pending_computation(instance) and type(None) in get_args(schema_field.annotation))
        ):
            # A natural key does not imply that a generated descriptor can
            # be read. For updates, the old result belongs to the old inputs.
            result[field.name] = None
            continue
        if is_pending_default(field, vars(instance).get(field.attname)):
            continue

        nested_schema = _get_nested_schema(schema_field.annotation)

        if field.is_relation and nested_schema is not None:
            # Access the object only when the selected schema needs it.
            try:
                related = (
                    _stored_reference(instance, field, alias)
                    if alias is not None and isinstance(field, models.ForeignKey)
                    else getattr(instance, field.name)
                )
            except ObjectDoesNotExist:
                # An empty required FK raises on descriptor access. Let the
                # schema validate absence, but propagate failures resolving a key.
                if (
                    not isinstance(field, models.ForeignKey)
                    or getattr(instance, field.attname) is not None
                ):
                    raise
                related = None

            if related is None:
                result[field.name] = None
                continue

            if not isinstance(related, models.Model):
                raise TypeError(
                    f"{type(instance).__name__}.{field.name} must resolve to a Django model."
                )

            if from_attributes and isinstance(field, models.ForeignKey):
                # Django may still cache a related instance copied under a new
                # key. Its save-time cache check runs after Nova validation.
                key = getattr(instance, field.attname)
                if key is not None:  # An assigned unsaved object can acquire its key later.
                    _check_reference_key(key, cast(Any, field).target_field, related)

            result[field.name] = _model_to_dict(
                related,
                schema_cls=nested_schema,
                depth=depth + 1,
                from_attributes=from_attributes,
                alias=alias,
            )
            continue

        value = getattr(instance, field.attname, None)
        result[field.name] = _serialize_value(field, value)

    # Reverse one-to-one descriptors have no concrete column on this row.
    # Read only those explicitly named by the schema, using the accessor.
    for name, schema_field in schema_cls.model_fields.items():
        if name in result or name in exclude:
            continue
        nested_schema = _get_nested_schema(schema_field.annotation)
        if nested_schema is None:
            continue
        reverse = prefetch_field(type(instance), name)
        if not isinstance(reverse, models.OneToOneRel):
            continue
        related = (
            _stored_reference(instance, reverse, alias)
            if alias is not None
            else getattr(instance, name, None)
        )
        if from_attributes and related is not None:
            _check_reverse_reference(instance, related, cast(Any, reverse).field)
        result[name] = (
            _model_to_dict(
                related,
                schema_cls=nested_schema,
                depth=depth + 1,
                from_attributes=from_attributes,
                alias=alias,
            )
            if related is not None
            else None
        )

    if from_attributes and depth > 0:
        # A nested schema may require pk or a property absent from the list
        # of concrete fields. Use the same projection for stored and new FKs.
        for name, schema_field in schema_cls.model_fields.items():
            if name in result:
                continue
            if name == "pk":
                # A validation alias renames the input key, never the PK source.
                result[name] = instance.pk
                continue
            input_alias = schema_field.validation_alias
            if isinstance(input_alias, str) and _uses_validation_aliases(schema_cls):
                with suppress(AttributeError):
                    result[name] = getattr(instance, input_alias)
                    continue
            with suppress(AttributeError):
                result[name] = getattr(instance, name)

    return result


def _uses_validation_aliases(schema: type[BaseModel]) -> bool:
    # Pydantic 2.14 keeps the declared config separate from its effective
    # settings. Legacy populate_by_name enables aliases unless overridden
    # by an explicit validate_by_name.
    config = schema.model_config
    if config.get("populate_by_name") is not None and config.get("validate_by_name") is None:
        return True
    # Pydantic < 2.11 accepts the config entry but still consumes aliases.
    return "validate_by_alias" not in ConfigDict.__annotations__ or schema.model_config.get(
        "validate_by_alias", True
    )


class _ValidationPath(Protocol):
    def search_dict_for_path(self, payload: dict[str, Any], /) -> Any: ...


def _path_matches(path: _ValidationPath, payload: dict[str, Any]) -> bool:
    return path.search_dict_for_path(payload) is not PydanticUndefined


def _uses_validation_names(schema: type[BaseModel]) -> bool:
    if "validate_by_name" in ConfigDict.__annotations__:
        enabled = schema.model_config.get("validate_by_name")
        if enabled is not None:
            return enabled
    return schema.model_config.get("populate_by_name", False)


def schema_input(
    schema: type[BaseModel],
    values: dict[str, Any],
    *,
    model_cls: type[models.Model] | None = None,
    depth: int = 0,
) -> dict[str, Any]:
    """Project Django attributes to Pydantic input names, independently of output rules."""
    if depth >= 32:
        raise ValueError("Nested schema input exceeded 32 levels.")
    payload: dict[str, Any] = {}
    owners: dict[str, str] = {}
    use_alias = _uses_validation_aliases(schema)
    for name, value in values.items():
        field = schema.model_fields.get(name)
        if model_cls is not None and field is not None and isinstance(value, (dict, models.Model)):
            nested = _get_nested_schema(field.annotation)
            relation = get_model_field(model_cls, name)
            if relation is None and nested is not None:
                relation = prefetch_field(model_cls, name)
            # Only Django references contain canonical model dictionaries.
            # JSON keys are already input and must reach Pydantic unchanged.
            if nested is not None and isinstance(relation, (models.ForeignKey, models.OneToOneRel)):
                child = (
                    _model_to_dict(value, schema_cls=nested, depth=depth + 1, from_attributes=True)
                    if isinstance(value, models.Model)
                    else cast(dict[str, Any], value)
                )
                target = relation.related_model
                value = schema_input(
                    nested,
                    child,
                    model_cls=model_cls if target == "self" else target,
                    depth=depth + 1,
                )
            elif isinstance(relation, models.ForeignKey) and isinstance(value, models.Model):
                # DRF resolves supplied keys to objects. Use the storage value
                # for scalar and mixed annotations, just as _model_to_dict does.
                target_field: models.Field[Any, Any] = cast(Any, relation).target_field
                value = getattr(value, target_field.attname)
        alias = field.validation_alias if field is not None else None
        key = alias if use_alias and isinstance(alias, str) else name
        if key in payload:
            raise ValueError("Ambiguous validation input.")
        payload[key] = value
        if field is not None:
            owners[key] = name

    # A defaulted or omitted field can still consume another column's input.
    if use_alias:
        for name, info in schema.model_fields.items():
            alias = info.validation_alias
            keys = alias.choices if isinstance(alias, AliasChoices) else [alias or name]
            matched = False
            for candidate in keys:
                if isinstance(candidate, AliasPath):
                    # Only a path Pydantic would select can shadow the canonical key.
                    if matched or not _path_matches(candidate, payload):
                        continue
                    root = cast(str, candidate.path[0])
                    if owners.get(root, name) != name or (name in values and root != name):
                        raise ValueError("Ambiguous validation input.")
                    matched = True
                elif candidate in payload:
                    # Check every direct alias, independently of choice order.
                    if owners.setdefault(candidate, name) != name:
                        raise ValueError("Ambiguous validation input.")
                    matched = True
            if (
                not matched
                and name in values
                and not info.is_required()
                and not _uses_validation_names(schema)
            ):
                # Pydantic would use the schema default instead of the supplied column.
                raise ValueError("Unmatched validation input.")
    return payload


def schema_to_model(
    schema: BaseModel,
    *,
    model_cls: type[models.Model],
) -> models.Model:
    """Create a Django model from a validated Pydantic schema."""
    supplied = schema.model_fields_set.intersection(type(schema).model_fields)
    kwargs: dict[str, Any] = {}
    for field in model_cls._meta.concrete_fields:
        if field.name not in supplied:
            continue
        if field.get_internal_type() == "JSONField":
            # Dump each supplied column independently: two output aliases can
            # collide. Forcing by_alias=False would also rewrite nested JSON.
            column = schema
            if schema.model_extra and field.name in schema.model_extra:
                # An alias can leave a second value under the field name in
                # extras. Pydantic includes both, even for an excluded field.
                # Remove only this collision from a copy, keeping serializers
                # and their other inputs intact.
                column = schema.model_copy()
                if column.model_extra is not None:
                    del column.model_extra[field.name]
            data = column.model_dump(include={field.name}, exclude_unset=True)
            alias = type(schema).model_fields[field.name].serialization_alias
            if field.name in data:
                kwargs[field.name] = data[field.name]
            elif alias is not None and alias in data:
                kwargs[field.name] = data[alias]
            continue

        # Output rules can hide, rename or mask validated scalar values.
        value = getattr(schema, field.name)
        key = field.name
        if isinstance(field, models.ForeignKey):
            if isinstance(value, (dict, list, BaseModel)):
                raise ValueError(f"Nested writes for {field.name} require an explicit mapping.")
            # A scalar belongs to the storage attribute, including to_field keys.
            if not isinstance(value, models.Model):
                key = field.attname
        kwargs[key] = value

    return model_cls(**kwargs)


def _get_nested_schema(
    annotation: Any,
) -> type[BaseModel] | None:
    """Resolve BaseModel and optional BaseModel annotations."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation

    if get_origin(annotation) in (Union, UnionType):
        members = [member for member in get_args(annotation) if member is not type(None)]

        # Multiple alternative schemas require explicit selection rules.
        if len(members) == 1:
            return _get_nested_schema(members[0])

    return None

"""
Django REST Framework integration for Django Nova.

Architecture
------------

                    Pydantic Schema
                           │
                           ▼
                  ┌─────────────────┐
                  │   DRF Adapter   │
                  └─────────────────┘
                           │
                           ▼
                    DRF Serializer
                           │
                           ▼
                       NovaModel

The Pydantic schema is the canonical data contract.

DRF is a transport projection only. It must never introduce independent
business validation rules.

Validation ownership:

    Pydantic
        │
        ├── business/data contract
        │
        └── projected into DRF

    NovaModel.save()
        │
        └── authoritative ORM validation boundary
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any, cast, get_args

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models, router, transaction
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError
from pydantic_core.core_schema import ErrorType

from nova.core.exceptions import NovaValidationError
from nova.ecosystem._drf_update import check_identity, lock_parent, update_instance
from nova.typing.django import get_model_pk
from nova.validation._m2m import integer_key, is_integer_key_field, propose_links, stored_links
from nova.validation.database import restore_deferred_on_failure
from nova.validation.serialization import model_to_dict, pending_reference, schema_input

if TYPE_CHECKING:
    from nova.typing.models import NovaModel


# ---------------------------------------------------------------------------
# Optional dependency boundary
# ---------------------------------------------------------------------------

try:
    from rest_framework import serializers as _drf_serializers
except ImportError:
    _drf_serializers: Any = None


DRF_AVAILABLE: bool = _drf_serializers is not None


def _require_drf() -> Any:
    """
    Return DRF serializers or raise a clear optional-dependency error.

    DRF remains optional for Nova core. The import happens only at the
    integration boundary.
    """
    if not DRF_AVAILABLE or _drf_serializers is None:
        raise ImportError(
            "Django REST Framework is required for DRF integration. "
            "Install the 'drf' extra, for example: "
            "uv add django-nova[drf]"
        )

    return _drf_serializers


# ---------------------------------------------------------------------------
# Schema resolution
# ---------------------------------------------------------------------------


def _get_schema(model_cls: type[NovaModel]) -> type[BaseModel]:
    """
    Resolve the canonical Pydantic schema from NovaConfig.

    No schema is inferred from DRF.
    No validation rules are created here.
    """
    config = getattr(model_cls, "_nova_config", None)

    if config is None:
        raise ValueError(f"Model {model_cls.__name__} requires _nova_config.")

    schema = getattr(config, "pydantic_schema", None)

    if schema is None:
        raise ValueError(f"Model {model_cls.__name__} requires pydantic_schema in _nova_config.")

    if not isinstance(schema, type) or not issubclass(schema, BaseModel):
        raise ValueError(f"Model {model_cls.__name__} requires a Pydantic BaseModel schema class.")

    return schema


# ---------------------------------------------------------------------------
# Schema metadata
# ---------------------------------------------------------------------------


def _resolve_serializer_fields(
    model_cls: type[NovaModel],
    schema: type[BaseModel],
) -> list[str]:
    """
    Resolve serializer fields from the canonical Pydantic schema.

    Pydantic is authoritative.

    Django metadata is consulted only to ensure that projected fields
    actually exist on the persistence model.
    """
    model_fields = {
        field.name for field in model_cls._meta.get_fields() if hasattr(field, "attname")
    }

    fields = [field_name for field_name in schema.model_fields if field_name in model_fields]

    primary_key = get_model_pk(model_cls, strict=False)

    if primary_key is not None and primary_key.name not in fields:
        fields.insert(0, primary_key.name)

    return fields


# ---------------------------------------------------------------------------
# Validation bridge
# ---------------------------------------------------------------------------


def _apply_create_defaults(serializer: Any, attrs: dict[str, Any]) -> dict[str, Any]:
    """Evaluate projected scalar Django defaults once, retaining them for save.

    Updates keep omitted values from the existing instance. Relationship
    defaults continue to require an explicit serializer implementation.
    """
    if serializer.instance is not None:
        return attrs

    values = dict(attrs)
    for field in serializer.Meta.model._meta.concrete_fields:
        if (
            field.name not in values
            and field.name in serializer.fields
            and not field.is_relation
            and field.has_default()
        ):
            values[field.name] = field.get_default()
    return values


def _selection(
    serializer: Any,
    instance: models.Model | None,
    name: str,
    attrs: dict[str, Any],
) -> list[models.Model]:
    """Resolve omitted links for validation without marking them for replacement."""
    if name in attrs:
        selection = attrs[name]
        # DRF can resolve different tokens to the same row. Django stores
        # one link per target, so repeated IDs cannot satisfy a list minimum.
        # Keep the transport data and explicitly declared fields unchanged.
        if name not in serializer._declared_fields and isinstance(selection, (list, tuple)):
            rows = cast(list[Any] | tuple[Any, ...], selection)
            if all(isinstance(row, models.Model) and not row._state.adding for row in rows):
                return list({row.pk: row for row in rows}.values())
        return attrs[name]
    if instance is None or instance.pk is None:
        return []
    alias = router.db_for_write(type(instance), instance=instance)
    return stored_links(instance, name, alias)


def _build_validation_payload(
    serializer: Any,
    attrs: dict[str, Any],
    schema: type[BaseModel],
) -> dict[str, Any] | None:
    """
    Build the complete Pydantic validation payload, or None for a deleted parent.

    For creates:
        payload = incoming attributes and evaluated scalar Django defaults

    For updates:
        payload = existing canonical state + incoming attributes

    This ensures that cross-field validators receive the complete object.
    """
    instance: models.Model | None = getattr(serializer, "instance", None)
    values = dict(attrs)
    for field in serializer.Meta.model._meta.concrete_fields:
        if (
            field.generated
            and (info := schema.model_fields.get(field.name)) is not None
            and type(None) in get_args(info.annotation)
        ):
            # The submitted inputs have not yet been computed by the writer.
            values[field.name] = None
        elif isinstance(field, models.FileField) and field.name in attrs:
            upload = attrs[field.name]
            values[field.name] = getattr(upload, "name", upload)
        elif instance is not None and field.name not in attrs and field.name in schema.model_fields:
            # Preview late keys without mutating the instance or validated_data.
            related = pending_reference(instance, field)
            if related is not None:
                values[field.name] = related

    for field in serializer.Meta.model._meta.many_to_many:
        if field.name in schema.model_fields:
            values[field.name] = _selection(serializer, instance, field.name, attrs)

    # Pydantic output can omit required input fields or serialize values
    # differently. Validate the merged Django state once, after the overlay.
    payload: dict[str, Any] = {}
    if instance is not None:
        try:
            payload = model_to_dict(
                instance, schema_cls=schema, for_validation=True, exclude=values
            )
        except type(instance).DoesNotExist as exc:
            # A deferred descriptor may need the row before save() can lock it.
            # Verify absence on the writer only on failure. Related descriptors
            # can raise subclasses of the same model's DoesNotExist.
            if type(exc) is not type(instance).DoesNotExist or not instance.get_deferred_fields():
                raise
            rows = type(instance)._base_manager.using(_write_alias(serializer))
            if rows.filter(pk=instance.pk).exists():
                raise
            return None
    payload.update(values)
    return schema_input(schema, payload, model_cls=serializer.Meta.model)


_STANDARD_CODES = frozenset(get_args(ErrorType))


def _translate_pydantic_errors(
    exc: PydanticValidationError,
    fields: list[str],
) -> dict[str, list[str]]:
    """Keep only declared field names and standard codes from the merged state."""
    from rest_framework.exceptions import ErrorDetail
    from rest_framework.settings import api_settings

    errors: dict[str, list[str]] = {}
    non_field_key: str = cast(Any, api_settings).NON_FIELD_ERRORS_KEY
    for error in exc.errors(include_input=False, include_context=False, include_url=False):
        # Even built-in messages can quote a stored value, e.g. a union tag.
        location = error["loc"]
        field_name = location[0] if location and location[0] in fields else non_field_key
        code = error["type"] if error["type"] in _STANDARD_CODES else "value_error"
        detail = ErrorDetail(f"Invalid value ({code}).", code=code)
        errors.setdefault(str(field_name), []).append(detail)

    return errors


def _write_alias(serializer: Any) -> str:
    if serializer.instance is None:
        return router.db_for_write(serializer.Meta.model)
    return router.db_for_write(serializer.Meta.model, instance=serializer.instance)


def _m2m_checks(
    model_cls: type[NovaModel],
    serializer_fields: list[str],
    drf: Any,
    validate: Callable[[Any, dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Resolve generated relations on the writer and guard integer coercion."""
    relations: dict[str, type[models.Model]] = {}
    for field in model_cls._meta.many_to_many:
        if field.name in serializer_fields:
            target = model_cls if field.related_model == "self" else field.related_model
            relations[field.name] = target

    foreign_keys = {
        field.name: field
        for field in model_cls._meta.concrete_fields
        if field.name in serializer_fields and isinstance(field, models.ForeignKey)
    }
    if not relations and not foreign_keys:
        return {}

    def check_keys(name: str, raw: Any) -> list[int]:
        if not isinstance(raw, (list, tuple)):
            raise drf.ValidationError({name: ["Expected a list of keys."]})
        try:
            return [integer_key(key) for key in cast(list[object] | tuple[object, ...], raw)]
        except DjangoValidationError as exc:
            raise drf.ValidationError({name: ["Expected an integer key."]}, code=exc.code) from None

    def generated_field(serializer: Any, name: str, alias: str) -> Any:
        field = serializer.fields.get(name)
        if (
            # A subclass may accept CSV or another non-list representation.
            # Its own parser must run before the Pydantic contract is checked.
            type(field) is drf.ManyRelatedField
            and not field.read_only
            and type(field.child_relation) is drf.PrimaryKeyRelatedField
            and field.child_relation.pk_field is None
        ):
            # DRF copies fields per serializer. Preserve queryset filters but
            # do not resolve an incoming key against a different database.
            child = field.child_relation
            child.queryset = child.get_queryset().using(alias)
            return field
        return None

    def to_internal_value(self: Any, data: Any) -> Any:
        # ManyRelatedField resolves each key before validate() sees it.
        if isinstance(data, Mapping):
            alias = _write_alias(self)
            for name, foreign_key in foreign_keys.items():
                field = self.fields.get(name)
                if (
                    name not in data
                    or type(field) not in (drf.PrimaryKeyRelatedField, drf.SlugRelatedField)
                    or field.read_only
                    or getattr(field, "pk_field", None) is not None
                ):
                    continue
                # Keep any limit_choices_to and application filters in force.
                field.queryset = field.get_queryset().using(alias)
                if not is_integer_key_field(foreign_key):
                    continue
                value = field.get_value(data)
                if value not in (None, "") and value is not drf.empty:
                    try:
                        integer_key(value)
                    except DjangoValidationError as exc:
                        raise drf.ValidationError(
                            {name: ["Expected an integer key."]}, code=exc.code
                        ) from None
            for name, target in relations.items():
                if (
                    name in data
                    and (field := generated_field(self, name, alias)) is not None
                    and is_integer_key_field(get_model_pk(target))
                ):
                    check_keys(name, field.get_value(data))
        return drf.ModelSerializer.to_internal_value(self, data)

    if not relations:
        return {"to_internal_value": to_internal_value}

    def resolve_overrides(self: Any, kwargs: dict[str, Any], alias: str) -> None:
        # DRF merges explicit save() overrides *after* is_valid(). Resolve
        # raw keys before update() can save scalar fields or replace links.
        for name, target in relations.items():
            if name not in kwargs or (field := generated_field(self, name, alias)) is None:
                continue
            selection = kwargs[name]
            if not isinstance(selection, Iterable) or isinstance(selection, (str, bytes, Mapping)):
                raise drf.ValidationError({name: ["Expected a list of keys."]})
            items = list(cast(Iterable[Any], selection))
            if any(
                isinstance(item, target) and item._state.db not in (None, alias) for item in items
            ):
                raise drf.ValidationError({name: ["Invalid selection."]}, code="invalid_choice")
            keys = [item.pk if isinstance(item, target) else item for item in items]
            integer_keys = is_integer_key_field(get_model_pk(target))
            if integer_keys:
                keys = check_keys(name, keys)
            if integer_keys and items and all(isinstance(item, target) for item in items):
                # A bulk insert may leave a numeric PK as text on the caller's
                # object. Validate the stored rows, not mutable in-memory values,
                # without modifying the instances supplied to save().
                allowed = field.child_relation.get_queryset().filter(pk__in=keys)
                stored = {row.pk: row for row in allowed}
                if stored.keys() != set(keys):
                    raise drf.ValidationError({name: ["Invalid selection."]}, code="invalid_choice")
                kwargs[name] = [stored[key] for key in keys]
                continue
            try:
                kwargs[name] = field.run_validation(keys)
            except drf.ValidationError as exc:
                raise drf.ValidationError({name: exc.detail}) from None

    def validate_write(
        serializer: Any, rows: list[dict[str, Any]], kwargs: dict[str, Any], alias: str
    ) -> None:
        # A selected object may have changed, disappeared or fallen outside
        # the allowed queryset since is_valid(). Re-read all requested keys
        # once per relation inside the transaction, before the first write.
        refreshed = False
        for name in relations:
            selections = [kwargs] if name in kwargs else [row for row in rows if name in row]
            if not selections or (field := generated_field(serializer, name, alias)) is None:
                continue
            keys = {item.pk for selection in selections for item in selection[name]}
            targets = (
                field.child_relation.get_queryset()
                .filter(pk__in=keys)
                .order_by("pk")
                .select_for_update()
            )
            stored = {item.pk: item for item in targets}
            if stored.keys() != keys:
                raise drf.ValidationError({name: ["Invalid selection."]}, code="invalid_choice")
            for selection in selections:
                # Keep input order and duplicate handling in _selection().
                selection[name] = [stored[item.pk] for item in selection[name]]
            refreshed = True

        # Only projected attributes participate. The view can also supply
        # persistence-only values such as an unprojected authenticated owner.
        overrides = {key: value for key, value in kwargs.items() if key in serializer_fields}
        if refreshed or overrides:
            for row in rows:
                validate(serializer, {**row, **overrides})

    def create(self: Any, validated_data: dict[str, Any]) -> Any:
        values = {name: _selection(self, None, name, validated_data) for name in relations}
        with propose_links(values) as links:
            # Keep DRF's manager.create() and through-table handling intact.
            return drf.ModelSerializer.create(
                self, {**validated_data, "_nova_pending_links": links}
            )

    def update(self: Any, instance: models.Model, validated_data: dict[str, Any]) -> Any:
        values = {name: _selection(self, instance, name, validated_data) for name in relations}
        with propose_links(values, instance):
            return update_instance(self, instance, validated_data)

    def prepare(
        serializer: Any, rows: list[dict[str, Any]], kwargs: dict[str, Any], alias: str
    ) -> None:
        resolve_overrides(serializer, kwargs, alias)
        validate_write(serializer, rows, kwargs, alias)

    return {
        "prepare": prepare,
        "to_internal_value": to_internal_value,
        "create": create,
        "update": update,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def to_drf_serializer(model_cls: type[NovaModel]) -> type[Any]:
    """
    Compile a NovaModel into a DRF ModelSerializer.

    The generated serializer is a projection of the canonical Pydantic
    contract.

    DRF does not become another source of truth.
    NovaModel.save() remains the authoritative ORM validation boundary.

    Projected scalar Django defaults are evaluated during create validation
    and retained for save. Updates validate the complete merged state while
    writing only supplied attributes. Foreign-key instances and uploaded files
    stay intact for DRF persistence; only their validation payload is adapted.
    """
    serializers_module = _require_drf()
    schema = _get_schema(model_cls)
    serializer_fields = _resolve_serializer_fields(model_cls, schema)

    html_fields = (serializers_module.BooleanField, serializers_module.ManyRelatedField)

    def update_value(name: str, read: Callable[[Any], Any], data: Any) -> Any:
        # DRF treats omitted HTML checkboxes and multiselects as False and [].
        # Preserve omission before field validators or the write set see them.
        if hasattr(data, "getlist") and name not in data:
            return serializers_module.empty
        return read(data)

    def get_fields(self: Any) -> dict[str, Any]:
        fields = serializers_module.ModelSerializer.get_fields(self)
        if self.instance is not None and not self.partial:
            # DRF builds fresh fields per instance. Keep explicit parsers intact.
            for name, field in fields.items():
                if (
                    name not in self._declared_fields
                    and not field.required
                    and not field.read_only
                    and type(field) in html_fields
                ):
                    field.get_value = partial(update_value, name, field.get_value)
        return fields

    def run_validation(self: Any, data: Any = serializers_module.empty) -> Any:
        # Guard before DRF's is_valid() turns a validation error into False.
        # A rejected update must not expand a later save on this instance.
        run = serializers_module.ModelSerializer.run_validation
        instance = self.instance
        if isinstance(instance, models.Model) and (deferred := instance.get_deferred_fields()):
            with restore_deferred_on_failure(instance, deferred):
                return run(self, data)
        return run(self, data)

    def validate(
        self: Any,
        attrs: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Validate transport data through the canonical Pydantic schema.

        This provides early API feedback. Persistence remains governed by
        NovaModel.save().
        """
        from rest_framework.exceptions import ErrorDetail
        from rest_framework.settings import api_settings

        if isinstance(self.instance, models.Model):
            check_identity(self, self.instance, attrs)
        save_attrs = _apply_create_defaults(self, attrs)
        # Only exclude persistence-only defaults. Explicit input must still
        # pass the schema's extra-field policy.
        inputs = {
            name: value
            for name, value in save_attrs.items()
            if name in attrs or name in schema.model_fields
        }
        try:
            payload = _build_validation_payload(self, inputs, schema)
            if payload is not None:
                schema.model_validate(payload, from_attributes=True)
                return save_attrs
            key = cast(Any, api_settings).NON_FIELD_ERRORS_KEY
            details = {key: [ErrorDetail("The record no longer exists.", code="missing_instance")]}
        except PydanticValidationError as exc:
            details = _translate_pydantic_errors(exc, serializer_fields)
        except (ValueError, DjangoValidationError, serializers_module.ValidationError):
            # Related properties and validators can both quote stored values.
            key = cast(Any, api_settings).NON_FIELD_ERRORS_KEY
            details = {key: [ErrorDetail("Invalid value (value_error).", code="value_error")]}

        # Leave the handler first to detach the original exception.
        raise serializers_module.ValidationError(details) from None

    serializer_name = f"{model_cls.__name__}Serializer"

    from nova.ecosystem._drf_errors import SaveValidationError

    checks = _m2m_checks(model_cls, serializer_fields, serializers_module, validate)
    prepare = checks.pop("prepare", None)

    def save(self: Any, **kwargs: Any) -> Any:
        # ListSerializer.create calls child.create directly, bypassing child.save.
        many = isinstance(self, serializers_module.ListSerializer)
        serializer = self.child if many else self
        alias = _write_alias(serializer)
        # Translate before leaving the transaction. This rolls back a rejected
        # signal without presenting failures after commit as validation errors.
        with transaction.atomic(using=alias):
            try:
                if not many and self.instance is not None:
                    lock_parent(self.instance, alias)
                if prepare is not None:
                    rows = self.validated_data if many else [self.validated_data]
                    prepare(serializer, rows, kwargs, alias)
                if many:
                    return serializers_module.ListSerializer.save(self, **kwargs)
                self._nova_locked_alias = alias
                try:
                    return serializers_module.ModelSerializer.save(self, **kwargs)
                finally:
                    del self._nova_locked_alias
            except NovaValidationError as exc:
                error = SaveValidationError(exc, serializer.fields)
            # Leave the handler to avoid retaining private inputs on __context__.
            raise error from None

    def to_representation(self: Any, instance: Any) -> Any:
        response = getattr(self, "_nova_response", None)
        if response is not None and response[0] is instance:
            instance = response[1]
        return serializers_module.ModelSerializer.to_representation(self, instance)

    meta: dict[str, Any] = {
        "model": model_cls,
        "fields": serializer_fields,
        "list_serializer_class": type(
            "NovaListSerializer", (serializers_module.ListSerializer,), {"save": save}
        ),
    }
    meta_class = type("Meta", (), meta)

    serializer_class = type(
        serializer_name,
        (serializers_module.ModelSerializer,),
        {
            "Meta": meta_class,
            "get_fields": get_fields,
            "run_validation": run_validation,
            "validate": validate,
            "to_representation": to_representation,
            "update": update_instance,
            "save": save,
            **checks,
        },
    )

    return cast(type[Any], serializer_class)


__all__ = [
    "DRF_AVAILABLE",
    "to_drf_serializer",
]

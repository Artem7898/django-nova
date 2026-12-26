"""Bind Django model checks to a save's destination, without changing the router."""

from __future__ import annotations

from collections.abc import Collection, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, cast

from django.conf import settings
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import DatabaseError, connections, models
from django.db.models.expressions import DatabaseDefault
from django.utils import timezone

from nova.typing.django import ConcreteFieldProtocol, get_model_field, get_model_pk

type UniqueCheck = tuple[type[models.Model], Sequence[str]]
type DateCheck = tuple[type[models.Model], str, str, str]
type Errors = dict[str, list[ValidationError]]


if TYPE_CHECKING:
    # Django 5's model check hooks aren't included in django-stubs.
    class ValidationModel(models.Model):
        def _save_table(
            self, raw: bool = False, cls: type[Any] | None = None, *args: Any, **kwargs: Any
        ) -> bool: ...

        def _perform_unique_checks(self, unique_checks: Sequence[UniqueCheck]) -> Errors: ...

        def _perform_date_checks(self, date_checks: Sequence[DateCheck]) -> Errors: ...

else:
    ValidationModel = models.Model


class _Constraint(Protocol):
    def validate(
        self,
        model: type[models.Model],
        instance: models.Model,
        *,
        exclude: Collection[str] | None,
        using: str,
    ) -> None: ...


class _ValidationTarget(NamedTuple):
    instance: models.Model
    alias: str
    loaded_keys: dict[str, object]
    pending_dates: list[DateCheck]
    computing: bool


_target: ContextVar[_ValidationTarget | None] = ContextVar("nova_validation_db", default=None)


def _restore_deferred(instance: models.Model, deferred: set[str]) -> None:
    for field in instance._meta.concrete_fields:
        if field.attname in deferred:
            vars(instance).pop(field.attname, None)
            if isinstance(field, models.ForeignKey) and field.is_cached(instance):
                field.delete_cached_value(instance)


@contextmanager
def restore_deferred_on_failure(instance: models.Model, deferred: set[str]) -> Generator[None]:
    """Restore the original projection on a failed validation or save."""
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            _restore_deferred(instance, deferred)


@contextmanager
def validation_database(
    instance: models.Model,
    alias: str,
    *,
    keep_deferred: bool = False,
    force_update: bool = False,
    update_fields: Collection[str] | None = None,
    pending_dates: list[DateCheck] | None = None,
    computing: bool = False,
) -> Generator[set[str]]:
    """Bind validation to the writer and isolate columns read only by validation."""
    source = instance._state.db
    deferred: set[str] = (
        instance.get_deferred_fields()
        if not instance._state.adding and (source == alias or keep_deferred)
        else set()
    )
    temporary = set[str]()
    if keep_deferred and deferred:
        requested = update_fields or ()
        temporary = {
            field.attname
            for field in instance._meta.concrete_fields
            if field.attname in deferred
            and field.name not in requested
            and field.attname not in requested
        }

    target = _ValidationTarget(instance, alias, {}, [], computing)
    token = _target.set(target)
    try:
        if deferred:
            # Avoid one descriptor lookup per column through the read router.
            try:
                instance.refresh_from_db(using=alias, fields=deferred)
            except type(instance).DoesNotExist as exc:
                # Django implicitly limits deferred saves to loaded columns.
                # A missing validation row preempts the normal zero-row UPDATE.
                if (
                    not keep_deferred
                    or (update_fields is not None and not update_fields)
                    or type(exc) is not type(instance).DoesNotExist
                ):
                    raise
                if force_update:
                    raise DatabaseError("Forced update did not affect any rows.") from exc
                raise DatabaseError("Save with update_fields did not affect any rows.") from exc
        yield temporary
        if pending_dates is not None:
            # A projected partial update supersedes the initial draft's checks.
            pending_dates[:] = target.pending_dates
    finally:
        target.pending_dates.clear()
        target.loaded_keys.clear()
        _target.reset(token)
        if deferred and source != alias:
            # refresh_from_db() changes the alias, even if validation fails.
            # Only a successful save should move the instance to the writer.
            instance._state.db = source
        # Let Django infer its normal UPDATE from the original projection. Restore
        # it on failure too, so a retry cannot write a stale validation read.
        if temporary:
            _restore_deferred(instance, temporary)


def pending_computation(instance: models.Model) -> bool:
    """Only the pre-write candidate has stale generated values."""
    target = _target.get()
    return target is not None and target.instance is instance and target.computing


def validation_alias(instance: models.Model) -> str | None:
    target = _target.get()
    return target.alias if target is not None and target.instance is instance else None


def record_loaded_key(
    instance: models.Model, fk: models.ForeignKey[Any, Any], alias: str, key: object
) -> None:
    """Record a successful writer lookup for this validation pass only."""
    target = _target.get()
    if target is not None and target.instance is instance and target.alias == alias:
        target.loaded_keys[fk.attname] = key


def _already_loaded(fk: models.ForeignKey[Any, Any], value: Any) -> bool:
    # Only the exact same unrestricted lookup can replace exists(). Leave
    # custom fields, filtered managers and choice restrictions untouched.
    target = _target.get()
    if target is None:
        return False
    key = target.loaded_keys.pop(fk.attname, None)
    return (
        type(key) is type(value)
        and key == value
        and type(fk) in (models.ForeignKey, models.OneToOneField)
        and getattr(fk, "db_constraint", False) is True
        and not fk.remote_field.limit_choices_to
        and type(fk.remote_field.model._base_manager) is models.Manager
    )


def clean_field(instance: models.Model, field: ConcreteFieldProtocol, value: Any) -> Any:
    """Bind Django's built-in FK lookup to the save alias, leaving custom hooks intact."""
    alias = validation_alias(instance)
    if alias is None or not isinstance(field, models.ForeignKey):
        return field.clean(value, instance)

    fk = cast("models.ForeignKey[Any, Any]", field)
    standard: type[models.ForeignKey[Any, Any]] = models.ForeignKey
    if type(fk).clean is not standard.clean or type(fk).validate is not standard.validate:
        return fk.clean(value, instance)

    # Django 5's ForeignKey.validate() hardcodes db_for_read(). Keep the other
    # Field.clean() steps in order, including target conversion and validators.
    value = fk.to_python(value)
    remote = fk.remote_field
    if not remote.parent_link:
        super(models.ForeignKey, fk).validate(value, instance)
        if value is not None and not _already_loaded(fk, value):
            manager = remote.model._base_manager.db_manager(alias)
            matches = manager.using(alias).filter(**{remote.field_name or "pk": value})
            if not matches.complex_filter(fk.get_limit_choices_to()).exists():
                raise ValidationError(fk.error_messages["invalid"], code="invalid")
    fk.run_validators(value)
    return value


def _field_value(instance: models.Model, name: str) -> Any:
    # A serializer may mask values. Check the storage attribute, including FK IDs.
    field = cast(ConcreteFieldProtocol, get_model_field(type(instance), name))
    return getattr(instance, field.attname)


def _conflicts(
    instance: models.Model, model: type[models.Model], alias: str, lookups: dict[str, Any]
) -> bool:
    # Respect default manager filters, including a custom get_queryset().
    matches = model._default_manager.db_manager(alias).filter(**lookups).using(alias)
    if not instance._state.adding:
        # A parent table may use a different PK. Django 5.2 also supports tuple PKs.
        pk = getattr(instance, get_model_pk(model).attname)
        if pk is not None and not (isinstance(pk, tuple) and None in pk):
            matches = matches.exclude(pk=pk)
    return matches.exists()


def check_unique(instance: models.Model, checks: Sequence[UniqueCheck], alias: str) -> Errors:
    """Django supplies the checks and builds their errors, but has no using= here."""
    errors: Errors = {}
    empty_is_null = connections[alias].features.interprets_empty_strings_as_nulls
    for model, names in checks:
        if not instance._state.adding:
            pk_fields: Sequence[ConcreteFieldProtocol] = getattr(
                model._meta, "pk_fields", (get_model_pk(model),)
            )
            if any(field.name in names for field in pk_fields):
                continue
        lookups = {name: _field_value(instance, name) for name in names}
        if any(value is None or (empty_is_null and value == "") for value in lookups.values()):
            continue
        if _conflicts(instance, model, alias, lookups):
            key = names[0] if len(names) == 1 else NON_FIELD_ERRORS
            errors.setdefault(key, []).append(instance.unique_error_message(model, names))
    return errors


def check_dates(instance: models.Model, checks: Sequence[DateCheck], alias: str) -> Errors:
    errors: Errors = {}
    for check in checks:
        model, lookup, name, date_field = check
        # A generated descriptor cannot be read on an unsaved instance,
        # and the old computed value is stale on updates.
        computed = pending_computation(instance) and any(
            isinstance(get_model_field(model, key), models.GeneratedField)
            for key in (date_field, name)
        )
        date = None if computed else getattr(instance, date_field)
        if not computed and date is None:
            continue
        value = None if computed else _field_value(instance, name)
        if computed or isinstance(date, DatabaseDefault) or isinstance(value, DatabaseDefault):
            # Keep exactly the checks Django requested (including any exclusions).
            target = _target.get()
            if target is not None and target.instance is instance:
                target.pending_dates.append(check)
            continue
        if isinstance(date, datetime) and settings.USE_TZ and timezone.is_aware(date):
            # Django's SQL date lookups use the active time zone, even when
            # the timestamp returned by the database is in UTC.
            date = timezone.localtime(date)
        parts = ("day", "month", "year") if lookup == "date" else (lookup,)
        lookups = {f"{date_field}__{part}": getattr(date, part) for part in parts}
        lookups[name] = value
        if _conflicts(instance, model, alias, lookups):
            errors.setdefault(name, []).append(
                instance.date_error_message(lookup, name, date_field)
            )
    return errors


def check_constraints(instance: models.Model, exclude: Collection[str] | None, alias: str) -> None:
    """Delegate to each declared constraint with the alias already selected by save()."""
    errors: Errors = {}
    for model, constraints in instance.get_constraints():
        for constraint in constraints:
            try:
                cast(_Constraint, constraint).validate(
                    model, instance, exclude=exclude, using=alias
                )
            except ValidationError as exc:
                fields = getattr(constraint, "fields", ())
                if getattr(exc, "code", None) == "unique" and len(fields) == 1:
                    errors.setdefault(fields[0], []).append(exc)
                else:
                    exc.update_error_dict(errors)
    if errors:
        raise ValidationError(errors)

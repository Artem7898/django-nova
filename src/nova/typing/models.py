"""Typed model mixins for Django 5.

Provides NovaModel base class with:

- Full type inference for fields and QuerySet operations.
- Automatic Pydantic schema generation.
- Unified validation.
- Smart caching hooks.
- Strict Pyright compatibility.

All Django field access uses nova.typing.django utilities for type safety.
"""

from __future__ import annotations

import json
import time
from collections.abc import Collection, Generator, Iterable, Sequence
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from copy import Error as CopyError
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import (
    Any,
    ClassVar,
    Protocol,
    Self,
    TypeVar,
    cast,
    runtime_checkable,
)

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, router, transaction
from django.db.models import NOT_PROVIDED, F
from django.db.models.expressions import CombinedExpression, DatabaseDefault
from django.db.models.fields.files import FieldFile
from django.db.models.signals import pre_save
from pydantic import BaseModel

from nova.core.exceptions import NovaValidationError, django_validation_details
from nova.core.tracing import nova_span
from nova.typing.django import get_model_field, get_model_pk
from nova.typing.fields import TypedField
from nova.typing.managers import NovaManager
from nova.validation import _expressions, database
from nova.validation._m2m import PendingLinks, bind_links, project_links, proposed_links
from nova.validation.field_compiler import is_pending_default
from nova.validation.serialization import pending_reference

ModelT = TypeVar(
    "ModelT",
    bound="NovaModel",
)


@dataclass(slots=True)
class _WriteTarget:
    instance: NovaModel | None
    keys: dict[str, Any]
    deferred: set[str]
    expression: str | None


_write_target: ContextVar[_WriteTarget | None] = ContextVar("nova_write_target", default=None)


@contextmanager
def _preserve_identity(
    instance: NovaModel, name: str, value: Any, expressions: dict[str, Any], *, inserting: bool
) -> Generator[None]:
    """Bind only this save to the primary keys selected by its caller."""
    parts = getattr(instance._meta, "pk_fields", ())
    if inserting:
        # Django can assign these keys during INSERT. Bind them once the
        # concrete table is written, before handing control to post_save.
        keys: dict[str, Any] = {}
    elif len(parts) > 1:
        keys = {part.attname: getattr(instance, part.attname) for part in parts}
    else:
        keys = {name: value}
    deferred: set[str] = set()
    if not inserting and instance._meta.get_parent_list():
        # Multi-table inheritance can UPDATE a parent before the child.
        for field in instance._meta.concrete_fields:
            if not field.primary_key or field.attname in keys:
                continue
            if field.attname in vars(instance):
                keys[field.attname] = vars(instance)[field.attname]
            else:
                link = cast(Any, instance._meta).get_ancestor_link(field.model)
                if link is not None and link.attname in vars(instance):
                    keys[field.attname] = vars(instance)[link.attname]
                    deferred.add(field.attname)
    target = _WriteTarget(instance, keys, deferred, next(iter(expressions), None))
    token = _write_target.set(target)
    completed = False
    try:
        yield
        completed = True
    finally:
        # A signal can copy this context into a longer-lived task.
        target.instance = None
        _write_target.reset(token)
        if not completed and not inserting:
            for attr, original in keys.items():
                if attr in deferred:
                    vars(instance).pop(attr, None)
                elif vars(instance).get(attr) != original:
                    setattr(instance, attr, original)


def _check_identity(instance: NovaModel) -> None:
    target = _write_target.get()
    if target is None or target.instance is not instance:
        return
    for name, value in target.keys.items():
        if name in target.deferred and name not in vars(instance):
            continue
        current = vars(instance).get(name)
        if current == value:
            continue
        # Django clean_fields() can normalize the key type (e.g. str to UUID).
        # Only normalize the original input, never a replacement from a hook.
        if current is not None and type(current) is not type(value):
            field = get_model_field(type(instance), name)
            with suppress(DjangoValidationError, TypeError, ValueError):
                if field is not None and field.to_python(value) == current:
                    continue
        if target.expression is not None:
            _expressions.expression_changed(target.expression)
        raise NovaValidationError("The primary key changed during save.", details={name: "invalid"})


@contextmanager
def _insert_transaction(instance: NovaModel, defaults: set[str], db: str) -> Generator[None]:
    """Undo database-generated attributes if Nova rolls back a new row."""
    original_db = instance._state.db
    pending = {
        field.attname: vars(instance).get(field.attname, NOT_PROVIDED)
        for field in instance._meta.concrete_fields
        if field.primary_key or field.attname in defaults or field.generated
    }
    completed = False

    def committed() -> None:
        nonlocal completed
        completed = True

    # An on_commit callback can raise after the row has become durable. Mark
    # successful top-level commits before any callbacks scheduled by save().
    outermost = transaction.get_autocommit(using=db)
    try:
        with transaction.atomic(using=db):
            if outermost:
                transaction.on_commit(committed, using=db)
            yield
        completed = True
    finally:
        if not completed:
            # Django has already assigned a PK by the time Nova checks defaults.
            # Keeping it could turn the next insert attempt into an UPDATE.
            instance._state.adding = True
            instance._state.db = original_db
            for name, value in pending.items():
                if value is NOT_PROVIDED:
                    vars(instance).pop(name, None)
                else:
                    setattr(instance, name, value)


def _snapshot_field(field: Any, table: str) -> Any:
    # The wrapper exposes its concrete field via get_col(). Nested Django fields
    # can lack a model binding, so read their codecs directly.
    if isinstance(field, TypedField):
        column: Any = field.get_col(table)
        return column.output_field
    return field


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject collisions after the encoder has converted object keys to strings."""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise NovaValidationError("Cannot save duplicate JSON object keys.")
    return values


def _copy_partial_value(
    field: Any, table: str, value: Any, *, projected: NovaModel | None = None
) -> Any:
    """Detach both the proposed write and its snapshot from mutable field values."""
    if isinstance(value, FieldFile):
        if projected is not None and value and not getattr(value, "_committed", True):
            # Validators need the pending upload before storage has a path for it.
            # A fresh wrapper lets clean() rename it without changing the caller.
            pending = field.attr_class(projected, field, value.name)
            pending.file = value.file
            pending._committed = False
            return pending
        # Snapshots and already stored files only need the name.
        return value.name
    if isinstance(value, memoryview):
        return value.tobytes()

    deep_json = False
    try:
        detached = deepcopy(value)
    except RecursionError:
        # Python's deepcopy reaches its recursion limit before the JSON codec.
        deep_json = field.get_internal_type() == "JSONField"
    except (CopyError, TypeError, ValueError):
        pass
    else:
        # deepcopy may legitimately reuse immutable scalar and tuple values.
        if detached is not value or isinstance(
            value, (str, bytes, int, float, Decimal, tuple, type(None))
        ):
            return detached

    if deep_json:
        output = _snapshot_field(field, table)
        encoded = json.dumps(value, cls=output.encoder)
        # Detect collisions before the decoder has a chance to discard entries.
        # A custom decoder can depend on object_hook, which object_pairs_hook replaces.
        json.loads(encoded, object_pairs_hook=_unique_json_object)
        return json.loads(encoded, cls=output.decoder)

    raise NovaValidationError("Partial update requires a full save for this field value.")


def _is_array_field(field: Any) -> bool:
    # ArrayField subclasses can report their own class name as the internal type.
    # Avoid loading the optional PostgreSQL driver for ordinary list-valued fields.
    if not hasattr(field, "base_field"):
        return False
    try:
        from django.contrib.postgres.fields import ArrayField
    except ImportError:
        return False
    return isinstance(field, ArrayField)


def _check_json_keys(instance: NovaModel) -> None:
    """Apply the partial-write collision check to inserts and implicit updates."""
    table = instance._meta.db_table
    for field in instance._meta.concrete_fields:
        value = vars(instance).get(field.attname)
        if field.generated or value is None or is_pending_default(field, value):
            continue
        output = _snapshot_field(field, table)
        while _is_array_field(output):
            output = _snapshot_field(output.base_field, table)
        if output.get_internal_type() == "JSONField":
            _partial_snapshot(field, table, value)


def _partial_snapshot(field: Any, table: str, value: Any) -> object:
    """Compare each PostgreSQL array element using its own field's storage semantics."""
    if is_pending_default(field, value):
        return _copy_partial_value(field, table, value)
    output = _snapshot_field(field, table)
    if isinstance(value, (list, tuple)) and _is_array_field(output):
        items = cast(Sequence[object], value)
        return tuple(_partial_snapshot(output.base_field, table, item) for item in items)
    if output.get_internal_type() == "JSONField":
        # Decode objects as dictionaries so key order is irrelevant. Keep the
        # exact numeric tokens as bytes, distinct from JSON strings and booleans.
        encoded = json.dumps(value, cls=output.encoder)
        return json.loads(
            encoded,
            object_pairs_hook=_unique_json_object,
            parse_float=str.encode,
            parse_int=str.encode,
        )
    return _copy_partial_value(field, table, value)


class NovaConfig:
    """Configuration for Nova model behavior."""

    __slots__ = (
        "cache_enabled",
        "cache_ttl_seconds",
        "exclude_from_pydantic",
        "pydantic_schema",
        "strict_validation",
    )

    def __init__(
        self,
        *,
        pydantic_schema: type[BaseModel] | None = None,
        cache_enabled: bool = False,
        cache_ttl_seconds: int = 60,
        strict_validation: bool = True,
        exclude_from_pydantic: Sequence[str] = (),
    ) -> None:
        """Initialize Nova model configuration.

        Args:
            pydantic_schema: Optional explicit Pydantic schema.
            cache_enabled: Whether model caching is enabled.
            cache_ttl_seconds: Cache lifetime in seconds.
            strict_validation: Whether Pydantic validation is enabled.
            exclude_from_pydantic: Fields excluded from generated schemas.
        """
        self.pydantic_schema = pydantic_schema
        self.cache_enabled = cache_enabled
        self.cache_ttl_seconds = cache_ttl_seconds
        self.strict_validation = strict_validation
        self.exclude_from_pydantic = tuple(exclude_from_pydantic)


@runtime_checkable
class TypedModelProtocol(Protocol):
    """Protocol describing the public Nova model boundary."""

    _nova_config: ClassVar[NovaConfig]

    def to_pydantic(self) -> BaseModel:
        """Convert the model to its canonical Pydantic representation."""
        ...


class NovaModel(database.ValidationModel):
    """Base Django model for Nova.

    Provides:

    1. Typed model/queryset integration.
    2. Automatic Pydantic schema generation.
    3. Unified validation.
    4. Smart caching integration.
    5. Canonical Django ↔ Pydantic conversion.

    All primary-key metadata access goes through get_model_pk() to maintain
    strict Pyright compatibility.
    """

    _nova_config: ClassVar[NovaConfig] = NovaConfig()
    # Django binds the manager to each concrete model subclass.
    objects: ClassVar[NovaManager[Self]] = NovaManager()  # pyright: ignore[reportIncompatibleVariableOverride]

    class Meta:
        abstract = True

    # Django accepts writable properties during manager.create(). This binds
    # only the intended instance, even if the manager creates other rows first.
    @property
    def _nova_pending_links(self) -> PendingLinks | None:
        return proposed_links(self)

    @_nova_pending_links.setter
    def _nova_pending_links(self, links: PendingLinks) -> None:
        bind_links(self, links)

    def _get_pk_val(self, meta: Any = None) -> Any:
        # Django 5 reads the target here after pre_save signals and before
        # deciding between UPDATE and INSERT. A check after save is too late.
        _check_identity(self)
        return super()._get_pk_val(meta)

    def _save_table(
        self, raw: bool = False, cls: type[Any] | None = None, *args: Any, **kwargs: Any
    ) -> bool:
        updated = super()._save_table(raw, cls, *args, **kwargs)
        # Django 5 sets returning columns here, before save_base sends
        # post_save. Parent tables finish first on multi-table inserts.
        target = _write_target.get()
        if (
            target is not None
            and target.instance is self
            and not target.keys
            and cls is self._meta.concrete_model
        ):
            parts = getattr(self._meta, "pk_fields", (get_model_pk(type(self)),))
            target.keys.update({field.attname: getattr(self, field.attname) for field in parts})
        return updated

    def save(  # type: ignore[override]
        self,
        force_insert: bool = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Save the model after running Nova validation."""
        db = using or router.db_for_write(type(self), instance=self)

        # An owner saved after assignment can leave the local FK empty.
        # Mirror Django's reassignment before validating either write candidate.
        if update_fields is not None:
            update_fields = tuple(update_fields)
        deferred = (
            self.get_deferred_fields() if not force_insert and not self._state.adding else None
        )
        if update_fields is None and deferred:
            # Django falls back to a full write for PK-only rows and for
            # transfers between databases. Neither may replay a replica.
            primary = getattr(self._meta, "pk_fields", (get_model_pk(type(self)),))
            loaded = tuple(
                field.attname
                for field in self._meta.concrete_fields
                if field not in primary and not field.generated and field.attname in vars(self)
            )
            if not loaded:
                raise NovaValidationError("A deferred update requires a loaded non-key field.")
            if self._state.db != db:
                update_fields = loaded
        # A custom clean() can replace a concrete value with a pending default.
        # Include those columns in insert rollback state before the hook runs.
        custom_clean = type(self).clean is not database.ValidationModel.clean
        custom_clean = custom_clean or "clean" in vars(self)
        schema = self._nova_config.pydantic_schema if self._nova_config.strict_validation else None
        generated: set[str] = set()
        default_candidates: set[str] = set()
        defaults: set[str] = set()
        pending_dates: list[database.DateCheck] = []
        expressions: dict[str, Any] = {}
        for field in self._meta.concrete_fields:
            # Generated columns are read-only and never in update_fields.
            # Even a partial write can change their computed values.
            if (
                field.generated
                and schema is not None
                and field.name in schema.model_fields
                and (update_fields is None or update_fields)
            ):
                generated.add(field.attname)
            if (
                update_fields is None
                or field.name in update_fields
                or field.attname in update_fields
            ):
                related = pending_reference(self, field)
                if related is not None:
                    setattr(self, field.name, related)
                value = vars(self).get(field.attname)
                if (
                    not force_insert
                    and not self._state.adding
                    and isinstance(value, (F, CombinedExpression))
                ):
                    expressions[field.attname] = value
                if is_pending_default(field, value):
                    defaults.add(field.attname)
                if custom_clean and field.db_default is not NOT_PROVIDED:
                    default_candidates.add(field.attname)

        pk_field = get_model_pk(type(self))
        pk_attname: str = pk_field.attname
        pk_value = getattr(
            self,
            pk_attname,
            None,
        )

        updating = (
            not force_insert
            and pk_value is not None
            and (not self._state.adding or force_update or bool(update_fields))
        )

        # A link-only update still needs validation against the locked parent.
        # Its scalar write set is intentionally empty.
        link_update = update_fields is not None and proposed_links(self) is not None
        check_insert = self._state.adding and bool(defaults or default_candidates or generated)
        if check_insert:
            atomic = _insert_transaction(self, defaults | default_candidates, db)
        else:
            atomic = (
                transaction.atomic(using=db)
                if update_fields or defaults or link_update or expressions
                else nullcontext()
            )
        with (
            _preserve_identity(self, pk_attname, pk_value, expressions, inserting=not updating)
            if updating or check_insert
            else nullcontext(),
            # A save signal may re-read a field after validation has restored it.
            database.restore_deferred_on_failure(self, deferred) if deferred else nullcontext(),
            atomic,
            _expressions.preview(self, db, expressions, self._expression_snapshot)
            if expressions
            else nullcontext(expressions) as resolved,
            nova_span(
                "nova.model.save",
                model=self._meta.label,
                database=db,
                table=self._meta.db_table,
            ) as span,
        ):
            with nova_span(
                "nova.validation.run",
                model=self._meta.label,
            ) as val_span:
                start_time = time.perf_counter()

                with database.validation_database(
                    self,
                    db,
                    keep_deferred=not force_insert,
                    force_update=force_update,
                    update_fields=update_fields,
                    pending_dates=pending_dates,
                    computing=bool(generated),
                ) as temporary:
                    # An implicit partial save has no separate projected row.
                    # Reject clean() changes we would otherwise silently discard.
                    before = (
                        self._partial_update_values(temporary)
                        if temporary and update_fields is None
                        else None
                    )
                    self._run_validation()
                    _check_identity(self)
                    if update_fields is None:
                        _check_json_keys(self)
                    if before is not None and self._partial_update_values(temporary) != before:
                        raise NovaValidationError(
                            "Partial update requires a full save after cleaning."
                        )
                if (
                    update_fields is not None
                    and (update_fields or link_update)
                    and pk_value is not None
                ):
                    self._validate_partial_update(db, update_fields, pending_dates)

                val_time = (time.perf_counter() - start_time) * 1000

                if val_span is not None:
                    with suppress(Exception):
                        val_span.set_attribute("validation.time_ms", val_time)
                    with suppress(Exception):
                        val_span.set_attribute("validation.passed", True)

            had_defaults = bool(defaults)
            if default_candidates:
                # Inspect only selected columns, after temporary reads have been
                # discarded. A hook can also replace a default with a literal.
                defaults = {
                    name
                    for name in default_candidates
                    if isinstance(vars(self).get(name), DatabaseDefault)
                }

            # A concurrent change to an omitted column can invalidate a
            # cross-field rule between validation and the implicit UPDATE.
            # Start the transaction at the write so the validation read does
            # not hold a SQLite read lock while another connection commits.
            recheck = before is not None and (
                self._nova_config.pydantic_schema is not None
                or type(self).clean is not database.ValidationModel.clean
            )
            # A rejected signal must leave an enclosing transaction usable.
            protect_signal = (
                updating
                and not (update_fields or defaults or link_update or expressions)
                and pre_save.has_listeners(type(self))
            )
            verify_write = (defaults or generated) and not (
                had_defaults or self._state.adding or update_fields or expressions
            )
            with (
                transaction.atomic(using=db)
                if recheck or protect_signal or verify_write
                else nullcontext()
            ):
                if expressions:
                    _expressions.prepare_write(
                        self, pk_value, expressions, resolved, self._expression_snapshot
                    )
                super().save(
                    force_insert=force_insert,
                    force_update=force_update or bool(expressions),
                    using=db,
                    update_fields=update_fields,
                )

                if defaults or generated or recheck:
                    _check_identity(self)
                if defaults or generated:
                    self._check_database_values(
                        defaults, db, pending_dates, generated.difference(deferred or ())
                    )

                if recheck:
                    self._check_deferred_write(db, temporary, before)

            # In autocommit the write may already be durable.
            if span is not None:
                with suppress(Exception):
                    span.set_attribute("nova.validation.time_ms", val_time)

    def _check_database_values(
        self, fields: set[str], db: str, pending_dates: list[database.DateCheck], refresh: set[str]
    ) -> None:
        """Validate the actual row without discarding unrelated draft changes."""
        from nova.validation.unified import validate_database_values

        stored = type(self)._base_manager.using(db).get(pk=self.pk)
        with database.validation_database(stored, db), project_links(self, stored):
            custom = fields and type(stored).clean is not database.ValidationModel.clean
            original = stored._partial_update_values() if custom else None
            validate_database_values(stored, fields)
            if original is not None and stored._partial_update_values() != original:
                raise NovaValidationError("Model cleaning changed the resolved database row.")
            if pending_dates and (errors := database.check_dates(stored, pending_dates, db)):
                details = django_validation_details(DjangoValidationError(errors), fields=errors)
                raise NovaValidationError("Django uniqueness validation failed.", details=details)
        for name in fields | refresh:
            setattr(self, name, getattr(stored, name))

    def _check_deferred_write(
        self, db: str, deferred: set[str], before: dict[str, object] | None
    ) -> None:
        """The UPDATE holds a write lock. Recheck only if an omitted value changed."""
        stored = type(self)._base_manager.using(db).get(pk=self.pk)
        if stored._partial_update_values(deferred) == before:
            return
        original = stored._partial_update_values()
        with database.validation_database(stored, db):
            stored._run_validation()
        if stored._partial_update_values() != original:
            raise NovaValidationError("Partial update requires a full save after cleaning.")

    def _validate_partial_update(
        self, db: str, update_fields: Sequence[str], pending_dates: list[database.DateCheck]
    ) -> None:
        """Validate the row Django will write while holding its write-side lock."""
        try:
            projected = type(self)._base_manager.using(db).select_for_update().get(pk=self.pk)
        except type(self).DoesNotExist as exc:
            raise DatabaseError("Save with update_fields did not affect any rows.") from exc

        for field in self._meta.concrete_fields:
            if field.name in update_fields or field.attname in update_fields:
                value = getattr(self, field.attname)
                detached = _copy_partial_value(
                    field, self._meta.db_table, value, projected=projected
                )
                setattr(projected, field.attname, detached)

        before = projected._partial_update_values()
        with (
            database.validation_database(
                projected, db, pending_dates=pending_dates, computing=True
            ),
            project_links(self, projected),
        ):
            projected._run_validation()
        if projected._partial_update_values() != before:
            raise NovaValidationError("Partial update requires a full save after cleaning.")

    def _expression_snapshot(self, name: str, value: Any) -> object:
        """Compare JSON expressions with the same storage semantics as partial saves."""
        table = self._meta.db_table
        field = _snapshot_field(get_model_field(type(self), name), table)
        if field.get_internal_type() == "JSONField" or _is_array_field(field):
            return _partial_snapshot(field, table, value)
        return value

    def _partial_update_values(self, only: set[str] | None = None) -> dict[str, object]:
        """Snapshot the projected row before and after running validation hooks."""
        return {
            field.attname: _partial_snapshot(
                field, self._meta.db_table, getattr(self, field.attname)
            )
            for field in self._meta.concrete_fields
            if not field.generated and (only is None or field.attname in only)
        }

    def _perform_unique_checks(
        self, unique_checks: Sequence[database.UniqueCheck]
    ) -> database.Errors:
        alias = database.validation_alias(self)
        if alias is None:
            return super()._perform_unique_checks(unique_checks)
        return database.check_unique(self, unique_checks, alias)

    def _perform_date_checks(self, date_checks: Sequence[database.DateCheck]) -> database.Errors:
        alias = database.validation_alias(self)
        if alias is None:
            return super()._perform_date_checks(date_checks)
        return database.check_dates(self, date_checks, alias)

    def validate_constraints(self, exclude: Collection[str] | None = None) -> None:
        alias = database.validation_alias(self)
        if alias is None:
            return super().validate_constraints(exclude=exclude)
        database.check_constraints(self, exclude, alias)

    def _run_validation(self) -> None:
        """Execute Nova's unified validation lifecycle."""
        from nova.validation.unified import (
            validate_model_instance,
        )

        validate_model_instance(self)

    def to_pydantic(self) -> BaseModel:
        """Convert the model using the canonical serialization boundary."""
        from nova.validation.pydantic_bridge import (
            model_to_pydantic,
        )

        return model_to_pydantic(self)

    @classmethod
    def from_pydantic(
        cls: type[ModelT],
        schema: BaseModel,
    ) -> ModelT:
        """Create a Django model from a validated Pydantic schema."""
        from nova.validation.pydantic_bridge import (
            pydantic_to_model,
        )

        return cast(
            ModelT,
            pydantic_to_model(
                cls,
                schema,
            ),
        )

    def to_dict(self) -> dict[str, object]:
        """Return the canonical schema-driven dictionary representation.

        The actual serialization implementation lives in
        nova.validation.serialization. This method remains as the public
        NovaModel API for backwards compatibility.
        """
        from nova.validation.pydantic_bridge import (
            generate_pydantic_schema,
        )
        from nova.validation.serialization import (
            model_to_dict,
        )

        schema_cls = getattr(
            self._nova_config,
            "pydantic_schema",
            None,
        )

        if schema_cls is None:
            schema_cls = generate_pydantic_schema(
                model_cls=type(self),
                include_relations=False,
            )

        return model_to_dict(
            self,
            schema_cls=schema_cls,
        )

    def __repr__(self) -> str:
        """Return model label and primary-key value."""
        opts = self._meta

        pk_field = get_model_pk(type(self))
        pk_attname: str = pk_field.attname
        pk_value = getattr(
            self,
            pk_attname,
            None,
        )

        return f"<{opts.label}:{pk_value}>"

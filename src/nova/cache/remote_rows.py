"""Data-only ORM cache entries, interpreted using the local Django query."""

from __future__ import annotations

from dataclasses import dataclass, field
from inspect import getattr_static, isdatadescriptor
from typing import Any, cast

from django.db.models import Model
from django.db.models.fields.files import FileDescriptor, ImageFileDescriptor
from django.db.models.fields.related_descriptors import ForeignKeyDeferredAttribute
from django.db.models.query import (
    FlatValuesListIterable,
    ModelIterable,
    NamedValuesListIterable,
    QuerySet,
    ValuesIterable,
    ValuesListIterable,
)
from django.db.models.signals import post_init, pre_init
from django.db.models.utils import create_namedtuple_class

from .dependencies import UncacheableQueryError, relation_field

_VERSION = "nova:rows:v2"
_DJANGO_WRITE_DESCRIPTORS = (ForeignKeyDeferredAttribute, FileDescriptor, ImageFileDescriptor)
type _EncodedRow = tuple[Any, ...] | int


def _columns(row: Any, width: int) -> tuple[Any, ...]:
    if type(row) is not tuple or len(cast("tuple[Any, ...]", row)) != width:
        raise ValueError("Invalid cached row width")
    return cast("tuple[Any, ...]", row)


@dataclass
class _Model:
    model: Any
    fields: tuple[str, ...]
    annotations: tuple[str, ...] = ()
    relations: dict[str, tuple[Any, _Model]] = field(
        default_factory=lambda: dict[str, tuple[Any, _Model]]()
    )

    def __post_init__(self) -> None:
        # Stored field values already passed through from_db(). Replaying a
        # custom loader on any node could apply the same conversion twice.
        if getattr_static(self.model, "from_db") is not getattr_static(Model, "from_db"):
            raise UncacheableQueryError("Custom from_db() requires Django model loading")
        # Even the standard loader constructs a new instance and fires both
        # initialization signals. Include global listeners and nested models.
        if (
            getattr_static(self.model, "__init__") is not getattr_static(Model, "__init__")
            or getattr_static(self.model, "__setattr__") is not getattr_static(Model, "__setattr__")
            or pre_init.has_listeners(self.model)
            or post_init.has_listeners(self.model)
        ):
            raise UncacheableQueryError("Initialization hooks require Django model loading")
        # Django assigns both constructor fields and annotations. An unknown
        # descriptor can transform an already hydrated value a second time.
        for name in self.fields + self.annotations:
            descriptor = getattr_static(self.model, name, None)
            if isdatadescriptor(descriptor) and type(descriptor) not in _DJANGO_WRITE_DESCRIPTORS:
                raise UncacheableQueryError("Custom assignment requires Django model loading")

    def schema(self) -> tuple[Any, ...]:
        nested = tuple((name, child.schema()) for name, (_, child) in self.relations.items())
        return self.model._meta.label_lower, self.fields, self.annotations, nested

    def encode(self, row: Any, seen: dict[tuple[int, int], int]) -> _EncodedRow:
        # Retain sharing within a relation path without merging distinct SQL
        # instances with equal primary keys. Only traversal offsets go on wire.
        identity = (id(self), id(row))
        if identity in seen:
            return seen[identity]
        seen[identity] = len(seen)
        # Never trigger a deferred descriptor or store private model state.
        values = [row.__dict__[name] for name in self.fields + self.annotations]
        for name, (relation, child) in self.relations.items():
            if relation.one_to_many or relation.many_to_many:
                related = row._prefetched_objects_cache[_cache_name(relation, name)]
                values.append([child.encode(item, seen) for item in related._result_cache])
            else:
                obj = relation.get_cached_value(row)
                values.append(None if obj is None else child.encode(obj, seen))
        return tuple(values)

    def decode(self, row: Any, db: str, seen: list[tuple[_Model, Any]]) -> Any:
        if type(row) is int:
            if not 0 <= row < len(seen) or seen[row][0] is not self:
                raise ValueError("Invalid cached row reference")
            return seen[row][1]
        count = len(self.fields)
        end = count + len(self.annotations)
        values = _columns(row, end + len(self.relations))
        instance = self.model.from_db(db, self.fields, values[:count])
        seen.append((self, instance))
        for name, value in zip(self.annotations, values[count:end], strict=True):
            setattr(instance, name, value)
        for name, data in zip(self.relations, values[end:], strict=True):
            relation, child = self.relations[name]
            if relation.one_to_many or relation.many_to_many:
                if type(data) is not list:
                    raise ValueError("Invalid prefetched rows")
                items = [child.decode(item, db, seen) for item in cast("list[Any]", data)]
                if relation.one_to_many:
                    for item in items:
                        relation.field.set_cached_value(item, instance)
                # Preserve Django's relation filters for subsequent chained queries.
                related = getattr(instance, name).get_queryset()
                related._result_cache = items
                related._prefetch_done = True
                cache = instance.__dict__.setdefault("_prefetched_objects_cache", {})
                cache[_cache_name(relation, name)] = related
            else:
                obj = None if data is None else child.decode(data, db, seen)
                relation.set_cached_value(instance, obj)
                if obj is not None and relation.one_to_one:
                    relation.remote_field.set_cached_value(obj, instance)
        return instance


def _cache_name(relation: Any, name: str) -> str:
    if relation.many_to_many and relation.auto_created:
        return str(relation.field.related_query_name())
    return name


def _selected_model(compiler: Any, info: Any, annotations: tuple[str, ...] = ()) -> _Model:
    fields = tuple(compiler.select[index][0].target.attname for index in info["select_fields"])
    plan = _Model(info["model"], fields, annotations)
    for child in info.get("related_klass_infos", ()):
        relation = child["field"]
        if child["reverse"]:
            relation = relation.remote_field
        name = relation.get_accessor_name() if child["reverse"] else relation.name
        plan.relations[name] = relation, _selected_model(compiler, child)
    return plan


@dataclass(frozen=True)
class RemoteRows:
    """Only a trusted local query chooses classes, fields, relations and database."""

    db: str
    model: _Model | None = None
    names: tuple[str, ...] = ()

    def encode(self, rows: list[Any]) -> tuple[str, tuple[Any, ...], list[_EncodedRow]]:
        if self.model is None:
            return _VERSION, self.names, [tuple(row) for row in rows]
        seen: dict[tuple[int, int], int] = {}
        return _VERSION, self.model.schema(), [self.model.encode(row, seen) for row in rows]

    def decode(self, payload: Any) -> list[Any] | None:
        try:
            version, schema, data = _columns(payload, 3)
            if version != _VERSION or type(data) is not list:
                return None
            rows = cast("list[Any]", data)
            if self.model is None:
                if schema != self.names:
                    return None
                row_type = create_namedtuple_class(*self.names)
                return [row_type._make(_columns(row, len(self.names))) for row in rows]
            if schema == self.model.schema():
                seen: list[tuple[_Model, Any]] = []
                return [self.model.decode(row, self.db, seen) for row in rows]
        except ValueError:
            return None
        return None


def remote_rows(queryset: object, compiler: Any) -> RemoteRows | None:
    """Plan the data projection after SQL compilation, before any cache I/O."""
    if not isinstance(queryset, QuerySet):
        return None
    qs = cast("Any", queryset)
    iterable = qs._iterable_class
    if iterable in (ValuesIterable, ValuesListIterable, FlatValuesListIterable):
        return None
    if iterable is NamedValuesListIterable:
        names = qs._fields or (*qs.query.values_select, *qs.query.annotation_select)
        return RemoteRows(qs.db, names=tuple(names))
    # FilteredRelation uses compiler-specific setters for aliases. Related
    # managers can bind a live parent object that must keep its identity.
    if qs.query._filtered_relations or qs._known_related_objects:
        raise UncacheableQueryError("Query requires Django's local relation bindings")
    # Prefetch can implicitly load deferred join columns after compilation.
    # The initial SELECT alone cannot describe the final instance in this case.
    if qs._prefetch_related_lookups and qs.query.deferred_loading[0]:
        raise UncacheableQueryError("Prefetch can load deferred fields")
    if iterable is not ModelIterable or not compiler or not compiler.klass_info:
        raise UncacheableQueryError("No local schema for remote rows")

    # Use the same projection as Django's ModelIterable, including only()/defer().
    model = _selected_model(compiler, compiler.klass_info, tuple(qs.query.annotation_select))
    # query_dependencies has already restricted prefetches to plain string paths.
    for path in qs._prefetch_related_lookups:
        node = model
        for name in path.split("__"):
            if name not in node.relations:
                relation = relation_field(node.model, name)
                target = relation.related_model
                fields = tuple(f.attname for f in target._meta.concrete_fields)
                node.relations[name] = relation, _Model(target, fields)
            node = node.relations[name][1]
    return RemoteRows(qs.db, model)

"""
Relation Graph Analyzer.
Recursively traverses Pydantic schemas to find nested database relationships.
"""

from __future__ import annotations

import collections.abc
import types
from typing import TYPE_CHECKING, Any, Union, get_args, get_origin

from pydantic import BaseModel

from nova.typing.django import get_model_field

if TYPE_CHECKING:
    from django.db.models import Model


def prefetch_field(model: type[Model], name: str) -> Any | None:
    """Resolve instance accessors, which can differ from reverse filter names."""
    field = get_model_field(model, name)
    if field is not None and not hasattr(field, "get_accessor_name"):
        return field
    for relation in model._meta.get_fields():
        accessor = getattr(relation, "get_accessor_name", None)
        if accessor is not None and accessor() == name:
            return relation
    return None


def _unwrap_optional(annotation: Any) -> Any:
    """Expose the container in Optional[list[T]] without choosing a union branch."""
    if get_origin(annotation) in (Union, types.UnionType):
        members = [member for member in get_args(annotation) if member is not type(None)]
        if len(members) == 1:
            return members[0]
    return annotation


def _unwrap_core_type(annotation: Any) -> type[Any] | None:
    """Unwraps complex generic annotations to extract the actual inner type class."""
    if annotation is None:
        return None

    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin in (Union, types.UnionType):
        for arg in args:
            if arg is not type(None):
                unwrapped = _unwrap_core_type(arg)
                if unwrapped and issubclass(unwrapped, BaseModel):
                    return unwrapped

    if origin is None and isinstance(annotation, type):
        return annotation

    return None


def find_deep_relations(
    schema: type[BaseModel],
    path_prefix: str = "",
    visited: set[type[BaseModel]] | None = None,
    exclude: set[str] | None = None,
    *,
    model: type[Model] | None = None,
) -> dict[str, list[str]]:
    """Recursively analyzes the Pydantic schema to find nested relationships."""
    # Only ancestors can close a cycle. A sibling may reuse this entire subtree.
    current_visited: set[type[BaseModel]] = set(visited) if visited is not None else set()
    current_exclude: set[str] = exclude if exclude is not None else set()

    if schema in current_visited:
        return {"select": [], "prefetch": []}

    current_visited.add(schema)

    selects: list[str] = []
    prefetches: list[str] = []

    model_fields = schema.model_fields

    for field_name, field_info in model_fields.items():
        full_field_path = f"{path_prefix}__{field_name}" if path_prefix else field_name
        if field_name in current_exclude or full_field_path in current_exclude:
            continue

        # A DTO or list of DTOs can describe data stored in one JSON column.
        # Stop at scalar fields before inferring joins or walking their contents.
        relation = prefetch_field(model, field_name) if model is not None else None
        if relation is not None and not relation.is_relation:
            continue
        # Nested DTOs may come from properties. Only traverse a confirmed
        # Django link when metadata is available. Root validation is separate.
        if (
            model is not None
            and path_prefix
            and (relation is None or relation.related_model is None)
        ):
            continue

        annotation = _unwrap_optional(field_info.annotation)
        origin = get_origin(annotation)
        args = get_args(annotation)

        collection = origin in (list, collections.abc.Container, collections.abc.Iterable)
        resolved_type = _unwrap_core_type(args[0] if collection and args else annotation)
        if not resolved_type or not issubclass(resolved_type, BaseModel):
            continue
        if not collection and resolved_type == schema:
            continue

        # A JOIN cannot cross a collection. Prefetch both the collection
        # and every single-valued path required inside its items.
        targets = prefetches if collection else selects
        targets.append(full_field_path)
        nested_hints = find_deep_relations(
            schema=resolved_type,
            path_prefix=full_field_path,
            visited=current_visited,
            exclude=current_exclude,
            model=relation.related_model if relation is not None else None,
        )
        targets.extend(nested_hints["select"])
        prefetches.extend(nested_hints["prefetch"])

    return {"select": selects, "prefetch": prefetches}

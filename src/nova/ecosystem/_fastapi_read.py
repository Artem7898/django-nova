"""Read projection shared by FastAPI routes and experimental MCP tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast, get_args

from django.db.models import ForeignKey, Manager, OneToOneRel
from pydantic import BaseModel

from nova.query import QueryPlan, analyze_schema_for_relations
from nova.typing.django import get_model_field

if TYPE_CHECKING:
    from nova.typing.models import NovaModel


def get_schema(model_cls: type[NovaModel]) -> type[BaseModel]:
    """Resolve the canonical Pydantic schema."""
    config = getattr(model_cls, "_nova_config", None)
    if config is None:
        raise ValueError(f"Model {model_cls.__name__} requires _nova_config.")
    schema = getattr(config, "pydantic_schema", None)
    if schema is None:
        raise ValueError(f"Model {model_cls.__name__} requires pydantic_schema in _nova_config.")

    return schema


def list_plan(model_cls: type[NovaModel], schema: type[BaseModel]) -> QueryPlan:
    """Load only single-valued links consumed by the canonical read projection."""
    hints = analyze_schema_for_relations(schema, model=model_cls)
    # Collections and DTO defaults aren't materialized by to_pydantic().
    joins: set[str] = set()
    for path in hints["select"]:
        owner, shape = model_cls, schema
        prefix: list[str] = []
        for part in path.split("__"):
            link = get_model_field(owner, part)
            if isinstance(link, ForeignKey):
                # An inner join can silently discard a dangling reference.
                if not cast(Any, link).db_constraint:
                    break
                name = part
            elif isinstance(link, OneToOneRel):
                name = link.get_accessor_name()
            else:
                break
            # A join bypasses the related manager's annotations and filters.
            target = link.related_model
            if not isinstance(target, type) or type(target._base_manager) is not Manager:
                break
            info = shape.model_fields.get(name)
            if info is None:
                break
            # Only a single model (optionally nullable) projects an object.
            # A mixed union such as Author | int reads the raw key.
            choices = get_args(info.annotation) or (info.annotation,)
            members = [choice for choice in choices if choice is not type(None)]
            if (
                len(members) != 1
                or not isinstance(members[0], type)
                or not issubclass(members[0], BaseModel)
            ):
                break
            prefix.append(part)
            owner, shape = target, members[0]
        if prefix:
            joins.add("__".join(prefix))
    return QueryPlan(select_related=sorted(joins))

"""
FastAPI integration for Django Nova.

Architecture
------------

                    Pydantic Schema
                           │
                           ▼
                    FastAPI Adapter
                           │
                           ├── request validation
                           ├── response projection
                           └── HTTP routing
                           │
                           ▼
                       NovaModel
                           │
                           ▼
                  Unified ORM Validation

Pydantic remains the only application/data contract.

FastAPI is a transport projection.

The adapter must never convert arbitrary application or infrastructure
exceptions into HTTP validation errors.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, cast, get_args, runtime_checkable

from django.db.models import ForeignKey, Manager, OneToOneRel
from pydantic import BaseModel

from nova.query import QueryPlan, analyze_schema_for_relations, apply_plan
from nova.typing.django import get_model_field

if TYPE_CHECKING:
    from nova.typing.models import NovaModel


# ---------------------------------------------------------------------------
# Optional dependency boundary
# ---------------------------------------------------------------------------
#
# FastAPI is an optional integration dependency.
#
# Importing Nova must not require FastAPI.
#
# The dynamic import keeps the optional dependency isolated from the core
# package and prevents third-party Unknown types from leaking into Nova's
# internal typing model.
# ---------------------------------------------------------------------------

try:
    import fastapi as _fastapi_module
except ImportError:
    _fastapi_module: Any = None


FASTAPI_AVAILABLE: bool = _fastapi_module is not None


# ---------------------------------------------------------------------------
# Router contract
# ---------------------------------------------------------------------------


@runtime_checkable
class RouterProtocol(Protocol):
    """
    Minimal router contract required by Nova.

    Nova intentionally depends only on the operations it actually uses.
    """

    prefix: str

    def add_api_route(
        self,
        path: str,
        endpoint: Any,
        *,
        methods: list[str],
        status_code: int | None = None,
        response_model: Any | None = None,
    ) -> Any: ...


# ---------------------------------------------------------------------------
# Schema resolution
# ---------------------------------------------------------------------------


def _get_schema(model_cls: type[NovaModel]) -> type[BaseModel]:
    """Resolve the canonical Pydantic schema."""
    config = getattr(model_cls, "_nova_config", None)
    if config is None:
        raise ValueError(f"Model {model_cls.__name__} requires _nova_config.")
    schema = getattr(config, "pydantic_schema", None)
    if schema is None:
        raise ValueError(f"Model {model_cls.__name__} requires pydantic_schema in _nova_config.")

    return schema


# ---------------------------------------------------------------------------
# Response planning and runtime annotations
# ---------------------------------------------------------------------------


def _list_plan(model_cls: type[NovaModel], schema: type[BaseModel]) -> QueryPlan:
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


def _list_response_model(
    schema: type[BaseModel],
) -> Any:
    """
    Build ``list[Schema]`` at runtime.

    The schema is dynamically generated/configured, therefore it cannot
    appear as a static Python type expression.

    Returning Any here deliberately confines dynamic framework metadata to
    the FastAPI integration boundary.
    """
    return list[schema]


def _set_annotation(
    endpoint: Any,
    name: str,
    value: Any,
) -> None:
    """
    Attach runtime FastAPI/Pydantic annotations.

    FastAPI reads endpoint annotations at runtime.

    This helper isolates that dynamic operation from Nova's static typing
    surface.
    """
    annotations = getattr(endpoint, "__annotations__", None)

    if annotations is None:
        annotations = {}

    annotations[name] = value
    endpoint.__annotations__ = annotations


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def to_fastapi_router(
    model_cls: type[NovaModel],
    prefix: str = "",
) -> RouterProtocol:
    if not FASTAPI_AVAILABLE or _fastapi_module is None:
        raise ImportError("fastapi must be installed to use to_fastapi_router().")

    schema = _get_schema(model_cls)
    router_factory: Any = _fastapi_module.APIRouter

    router: Any = router_factory(prefix=prefix)
    plan = _list_plan(model_cls, schema)

    # ------------------------------------------------------------------
    # GET /
    # ------------------------------------------------------------------
    def list_items() -> list[dict[str, Any]]:
        queryset = model_cls.objects.all()
        # Django disallows adding joins to a union, intersection or difference.
        if plan.select_related and not queryset.query.combinator:
            queryset = apply_plan(queryset, plan)
        return [obj.to_pydantic().model_dump() for obj in queryset]

    _set_annotation(list_items, "return", _list_response_model(schema))

    router.add_api_route(
        "/",
        list_items,
        methods=["GET"],
        response_model=_list_response_model(schema),
    )

    # ------------------------------------------------------------------
    # POST /
    # ------------------------------------------------------------------
    def create_item(data: Any) -> dict[str, Any]:
        payload = data.model_dump(exclude_unset=False)
        instance = model_cls(**payload)
        instance.save()
        return instance.to_pydantic().model_dump()

    _set_annotation(create_item, "data", schema)
    _set_annotation(create_item, "return", schema)

    router.add_api_route(
        "/",
        create_item,
        methods=["POST"],
        status_code=201,
        response_model=schema,
    )

    return cast(RouterProtocol, router)


__all__ = [
    "FASTAPI_AVAILABLE",
    "RouterProtocol",
    "to_fastapi_router",
]

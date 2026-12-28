"""Experimental, authenticated list tools for FastAPI's native MCP transport."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from inspect import iscoroutinefunction
from typing import TYPE_CHECKING, Annotated, Any

from django.db import close_old_connections
from django.db.models import QuerySet
from pydantic import Field, create_model

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastmcp import FastMCP
    from fastmcp.server.auth import AccessToken, AuthProvider

    from nova.typing.models import NovaModel

__all__ = ["MCPListTool", "mount_fastapi_mcp"]

_logger = logging.getLogger(__name__)
_INSTALL = "Install django-nova[mcp] to use FastAPI's native app.mcp() integration."


@dataclass(frozen=True, slots=True)
class MCPListTool:
    """An explicit read projection and its per-request row access policy."""

    name: str
    model: type[NovaModel]
    queryset: Callable[[AccessToken], QuerySet[NovaModel]]


def _check_model(model: object) -> None:
    from nova.typing.models import NovaModel

    if not isinstance(model, type) or not issubclass(model, NovaModel):
        raise TypeError("An MCP list tool requires a NovaModel subclass.")


def _check_auth(provider: object) -> None:
    try:
        from fastmcp.server.auth import AuthProvider
    except ImportError as exc:
        raise ImportError(_INSTALL) from exc

    if not isinstance(provider, AuthProvider):
        raise TypeError("An explicit FastMCP auth provider is required.")


@contextmanager
def _worker_connections() -> Generator[None]:
    """Apply Django's connection hygiene at both ends of a worker call."""
    close_old_connections()
    try:
        yield
    finally:
        close_old_connections()


def _build_tool(spec: MCPListTool) -> Callable[..., Any]:
    from fastmcp.exceptions import ToolError
    from fastmcp.server.dependencies import get_access_token
    from fastmcp.tools import tool

    from nova.ecosystem._fastapi_read import get_schema, list_plan
    from nova.query import apply_plan

    _check_model(spec.model)
    if (
        not callable(spec.queryset)
        or iscoroutinefunction(spec.queryset)
        or iscoroutinefunction(type(spec.queryset).__call__)
    ):
        raise TypeError("Provide a synchronous queryset policy for each MCP tool.")

    schema = get_schema(spec.model)
    plan = list_plan(spec.model, schema)
    page = create_model("ListPage", items=(list[schema], ...), has_more=(bool, ...))

    @tool(
        name=spec.name,
        description="List accessible records in pages. Use limit and offset for pagination.",
        annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        output_schema=page.model_json_schema(mode="serialization"),
        run_in_thread=True,
    )
    def list_items(
        limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 20,
        offset: Annotated[int, Field(strict=True, ge=0, le=10000)] = 0,
    ) -> dict[str, Any]:
        token = get_access_token()
        if token is None:
            raise ToolError("Authentication required.")

        # FastMCP executes this sync function in a worker outside Django's
        # request lifecycle. Resolve the policy and materialize on that thread.
        try:
            with _worker_connections():
                rows = spec.queryset(token)
                if rows.model is not spec.model:
                    raise TypeError("The policy must return a queryset for the declared model.")
                if not rows.ordered:
                    rows = rows.order_by("pk")
                if plan.select_related and not rows.query.combinator:
                    rows = apply_plan(rows, plan)
                batch = list(rows[offset : offset + limit + 1])
                result = page(
                    items=[row.to_pydantic() for row in batch[:limit]],
                    has_more=len(batch) > limit,
                )
                return result.model_dump(mode="json", by_alias=True)
        except Exception as exc:
            # Policy and database exceptions can contain private inputs. Do
            # not pass the original exception to the transport or its logs.
            _logger.warning("MCP list %s failed (%s)", spec.name, type(exc).__name__)
        raise ToolError("Unable to list records.")

    return list_items


def mount_fastapi_mcp(
    app: FastAPI,
    *,
    tools: Sequence[MCPListTool],
    auth: AuthProvider,
    path: str = "/mcp",
) -> FastMCP:
    """Mount a stateless Streamable HTTP server before the application starts.

    FastAPI route dependencies do not apply to MCP. Supply a FastMCP auth
    provider and a policy that returns only rows visible to each caller.
    Only the named list tools are registered. REST routes are never imported.
    """
    if not callable(getattr(app, "mcp", None)):
        raise ImportError(_INSTALL)
    _check_auth(auth)
    if not re.fullmatch(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", path):
        raise ValueError("Use a fixed absolute MCP path without a trailing slash.")
    specs = tuple(tools)
    if not specs:
        raise ValueError("Register at least one MCP list tool.")
    names: set[str] = set()
    for spec in specs:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", spec.name) or spec.name in names:
            raise ValueError("Use unique MCP tool names of 1-64 letters, digits, '_' or '-'.")
        names.add(spec.name)
    # Construct every projection first. A configuration error must not leave
    # a partly registered MCP endpoint in the application's route table.
    return app.mcp(
        path,
        tools=[_build_tool(spec) for spec in specs],
        auth=auth,
        strict_input_validation=True,
        mask_error_details=True,
        on_duplicate="error",
    )

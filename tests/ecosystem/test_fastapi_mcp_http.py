"""Exercise FastAPI's HTTP transport using the official MCP client in process."""

from contextlib import asynccontextmanager

import pytest

from nova.ecosystem import to_fastapi_router
from nova.ecosystem.mcp import MCPListTool, mount_fastapi_mcp
from tests.models import GrantWithSecret, Lab
from tests.query.test_fastapi_router import (
    NewsArticle,
    NewsEditor,
    newsroom_response,
    seed_newsroom,
)

fastapi = pytest.importorskip("fastapi", minversion="0.170.1")
pytest.importorskip("fastmcp")

URL = "http://localhost/assistant"


@asynccontextmanager
async def session(app, token):
    from httpx2 import ASGITransport, AsyncClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with (
        AsyncClient(
            transport=ASGITransport(app=app),
            headers={"Authorization": f"Bearer {token}"},
        ) as http,
        streamable_http_client(URL, http_client=http) as streams,
        ClientSession(*streams, read_timeout_seconds=10) as client,
    ):
        await client.initialize()
        yield client


@pytest.mark.asyncio
@pytest.mark.usefixtures("asgi_connections")
async def test_mcp_sessions_share_the_app_but_not_their_rows_or_http_routes():
    from fastmcp.server.auth import StaticTokenVerifier
    from fastmcp.utilities.asgi_transport import run_asgi_lifespan
    from httpx2 import ASGITransport, AsyncClient

    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("started")
        yield
        events.append("stopped")

    app = fastapi.FastAPI(lifespan=lifespan)
    app.include_router(to_fastapi_router(Lab, prefix="/labs"))

    @app.get("/internal")
    def internal():
        return {"private": True}

    paths = app.openapi()["paths"]
    create = paths["/labs/"]["post"]["operationId"]
    auth = StaticTokenVerifier(
        tokens={
            "alpha": {"client_id": "A", "scopes": ["read"]},
            "beta": {"client_id": "B", "scopes": ["read"]},
            "no-scope": {"client_id": "A", "scopes": []},
        },
        required_scopes=["read"],
    )
    mount_fastapi_mcp(
        app,
        path="/assistant",
        auth=auth,
        tools=[
            MCPListTool(
                name="list_labs",
                model=Lab,
                queryset=lambda token: Lab.objects.filter(name=token.client_id),
            )
        ],
    )
    assert app.openapi()["paths"] == paths
    async with (
        run_asgi_lifespan(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as http,
    ):
        assert events == ["started"]
        assert (await http.post("/mcp")).status_code == 404
        for token in (None, "invalid", "no-scope"):
            denied = await http.post(
                URL,
                headers={"Authorization": f"Bearer {token}"} if token else {},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert denied.status_code == 401

        rows = [{"name": "A", "budget": 1.0}, {"name": "B", "budget": 2.0}]
        for row in rows:
            created = await http.post("/labs/", json=row)
            assert created.status_code == 201
            assert created.json() == row

        async with session(app, "alpha") as alpha, session(app, "beta") as beta:
            [tool] = (await alpha.list_tools()).tools
            assert tool.name == "list_labs"
            assert tool.annotations.read_only_hint is True
            assert set(tool.input_schema["properties"]) == {"limit", "offset"}
            for client, row in ((alpha, rows[0]), (beta, rows[1]), (alpha, rows[0])):
                result = await client.call_tool("list_labs", {"limit": 1, "offset": 0})
                assert not result.is_error
                assert result.structured_content == {"items": [row], "has_more": False}

            # Even a known REST operation ID does not authorize an MCP write.
            assert (await alpha.call_tool(create, rows[0])).is_error

        response = await http.get("/labs/")
        assert response.status_code == 200
        assert sorted(response.json(), key=lambda item: item["name"]) == rows
    assert events == ["started", "stopped"]


@pytest.fixture
def auth():
    from fastmcp.server.auth import StaticTokenVerifier

    return StaticTokenVerifier(tokens={"alpha": {"client_id": "A", "scopes": ["read"]}})


def labs():
    return MCPListTool(name="labs", model=Lab, queryset=lambda token: Lab.objects.all())


@pytest.mark.parametrize(
    ("path", "tools", "error"),
    [
        ("mcp", [labs()], "absolute MCP path"),
        ("/mcp/{id}", [labs()], "absolute MCP path"),
        ("/mcp", [], "at least one"),
        ("/mcp", [labs(), labs()], "unique MCP tool names"),
        ("/mcp", [MCPListTool("bad name", Lab, lambda token: Lab.objects.all())], "unique MCP"),
        ("/mcp", [MCPListTool("bad", object, None)], "NovaModel"),
        ("/mcp", [MCPListTool("bad", Lab, None)], "synchronous queryset"),
    ],
)
def test_invalid_configuration_does_not_attach_routes(auth, path, tools, error):
    app = fastapi.FastAPI()
    before = list(app.routes)
    with pytest.raises((TypeError, ValueError), match=error):
        mount_fastapi_mcp(app, path=path, tools=tools, auth=auth)
    assert app.routes == before


def test_require_auth_and_explicit_schema_before_mounting(auth):

    app = fastapi.FastAPI()
    before = list(app.routes)
    with pytest.raises(TypeError, match="auth provider"):
        mount_fastapi_mcp(app, tools=[labs()], auth=None)
    unconfigured = MCPListTool("editors", NewsEditor, lambda token: NewsEditor.objects.all())
    with pytest.raises(ValueError, match="pydantic_schema"):
        mount_fastapi_mcp(app, auth=auth, tools=[labs(), unconfigured])
    assert app.routes == before


def test_existing_route_is_preserved(auth):
    app = fastapi.FastAPI()

    @app.post("/mcp")
    def existing():
        return 1

    before = list(app.routes)
    with pytest.raises(ValueError, match="already registered"):
        mount_fastapi_mcp(app, auth=auth, tools=[labs()])
    assert app.routes == before


@asynccontextmanager
async def mounted(auth, *tools):
    from fastmcp.utilities.asgi_transport import run_asgi_lifespan

    app = fastapi.FastAPI()
    mount_fastapi_mcp(app, path="/assistant", auth=auth, tools=tools)
    async with run_asgi_lifespan(app), session(app, "alpha") as client:
        yield client


@pytest.mark.asyncio
async def test_request_validation_precedes_access_to_the_queryset(auth):
    calls = []

    def rows(token):
        calls.append(token.client_id)
        return Lab.objects.none()

    async with mounted(auth, MCPListTool("labs", Lab, rows)) as client:
        for invalid in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"limit": "1"},
            {"offset": -1},
            {"offset": 10001},
            {"client_id": "B"},
            {"filter": "name"},
        ):
            assert (await client.call_tool("labs", invalid)).is_error, invalid
        assert not calls
        result = await client.call_tool("labs", {"limit": 100, "offset": 10000})
        assert result.structured_content == {"items": [], "has_more": False}
        assert calls == ["A"]


@pytest.fixture
def grants(asgi_connections):

    GrantWithSecret.objects.bulk_create(
        [
            GrantWithSecret(title=f"Grant {i}", budget=i, secret_note="private-column")
            for i in range(3)
        ]
    )
    return MCPListTool("grants", GrantWithSecret, lambda token: GrantWithSecret.objects.all())


@pytest.mark.asyncio
async def test_multiple_tools_use_their_own_schema_and_bounded_pages(auth, grants):
    async with mounted(auth, grants, labs()) as client:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {"grants", "labs"}
        grant = next(t for t in tools if t.name == "grants")
        assert "title" in str(grant.output_schema)
        assert "secret_note" not in str(grant.output_schema)
        result = await client.call_tool("grants", {"limit": 2})
        assert result.structured_content == {
            "items": [{"title": f"Grant {i}", "budget": float(i)} for i in range(2)],
            "has_more": True,
        }
        assert "private-column" not in str(result.content)
        last = await client.call_tool("grants", {"limit": 2, "offset": 2})
        assert last.structured_content == {
            "items": [{"title": "Grant 2", "budget": 2.0}],
            "has_more": False,
        }
        assert (await client.call_tool("labs", {})).structured_content == {
            "items": [],
            "has_more": False,
        }


@pytest.fixture
def articles(asgi_connections):

    seed_newsroom()
    return MCPListTool("articles", NewsArticle, lambda token: NewsArticle.objects.order_by("-pk"))


@pytest.mark.asyncio
async def test_nested_mcp_page_uses_one_bounded_select(auth, articles, asgi_connections):

    async with mounted(auth, articles) as client:
        result = await client.call_tool("articles", {})
    assert result.structured_content == {
        "items": newsroom_response()[::-1][:20],
        "has_more": True,
    }
    [query] = [q["sql"] for worker in asgi_connections for q in worker.queries]
    assert query.startswith("SELECT ") and "LIMIT 21" in query


@pytest.mark.asyncio
async def test_failed_policy_never_falls_back_to_the_default_manager(auth, caplog):

    def broken(token):
        raise RuntimeError("private-marker")

    wrong = MCPListTool("wrong", Lab, lambda token: GrantWithSecret.objects.all())
    async with mounted(auth, wrong, MCPListTool("broken", Lab, broken)) as client:
        for name in ("wrong", "broken"):
            result = await client.call_tool(name, {})
            assert result.is_error and result.structured_content is None
            assert "private-marker" not in str(result.content)
    assert "private-marker" not in caplog.text


@pytest.mark.asyncio
async def test_call_without_a_transport_identity_cannot_reach_the_policy(auth):
    from fastmcp.exceptions import ToolError

    reached = []

    def rows(token):
        reached.append(token.client_id)
        return Lab.objects.none()

    server = mount_fastapi_mcp(fastapi.FastAPI(), auth=auth, tools=[MCPListTool("labs", Lab, rows)])
    with pytest.raises(ToolError, match="Authentication required"):
        await server.call_tool("labs", {})
    assert not reached


def test_async_policy_object_is_rejected_during_configuration(auth):
    class AsyncPolicy:
        async def __call__(self, token):
            return Lab.objects.all()

    app = fastapi.FastAPI()
    before = list(app.routes)
    with pytest.raises(TypeError, match="synchronous queryset"):
        mount_fastapi_mcp(app, auth=auth, tools=[MCPListTool("labs", Lab, AsyncPolicy())])
    assert app.routes == before


@pytest.mark.asyncio
async def test_cleanup_error_is_not_forwarded_to_the_client_or_transport_logs(
    auth, monkeypatch, caplog
):
    from nova.ecosystem import mcp

    calls = []

    def cleanup():
        calls.append("cleanup")
        if len(calls) == 2:
            raise RuntimeError("private-cleanup-marker")

    monkeypatch.setattr(mcp, "close_old_connections", cleanup)
    async with mounted(auth, MCPListTool("labs", Lab, lambda token: Lab.objects.none())) as client:
        result = await client.call_tool("labs", {})
        assert result.is_error and result.structured_content is None
        assert "private-cleanup-marker" not in str(result.content)
        assert "Unable to list records." in str(result.content)
    assert len(calls) == 2
    assert "private-cleanup-marker" not in caplog.text

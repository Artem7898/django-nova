"""Run a disposable, loopback-only Django Nova MCP server for local testing."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import django
import uvicorn
from django.conf import settings
from django.core.management import call_command
from django.db import connections
from fastapi import FastAPI
from fastmcp.server.auth import StaticTokenVerifier

from examples.dogfooding import settings as demo


def main() -> None:
    token = os.environ.get("NOVA_MCP_DEMO_TOKEN")
    if not token:
        raise SystemExit("Set NOVA_MCP_DEMO_TOKEN before starting the demo.")

    with TemporaryDirectory(prefix="nova-mcp-") as directory:
        # Each worker thread has its own connection. Use a shared disposable
        # file rather than a separate in-memory SQLite database per thread.
        settings.configure(
            SECRET_KEY=demo.SECRET_KEY,
            INSTALLED_APPS=demo.INSTALLED_APPS,
            DEFAULT_AUTO_FIELD=demo.DEFAULT_AUTO_FIELD,
            DATABASES={
                "default": {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": Path(directory) / "articles.sqlite3",
                }
            },
        )
        django.setup()
        from examples.dogfooding.models import Article
        from nova.ecosystem.mcp import MCPListTool, mount_fastapi_mcp

        try:
            call_command("migrate", verbosity=0, interactive=False)
            Article.objects.create(title="Published article")
            Article.objects.create(title="Internal draft")

            # Static tokens are for this local demo only.
            auth = StaticTokenVerifier(
                tokens={token: {"client_id": "reader", "scopes": ["articles:read"]}},
                required_scopes=["articles:read"],
            )

            def visible_articles(identity):
                if identity.client_id != "reader":
                    return Article.objects.none()
                return Article.objects.filter(title__startswith="Published").order_by("pk")

            app = FastAPI(title="Nova articles")
            mount_fastapi_mcp(
                app,
                auth=auth,
                tools=[MCPListTool("list_articles", Article, visible_articles)],
            )
            uvicorn.run(app, host="127.0.0.1", port=8765)
        finally:
            connections.close_all()


if __name__ == "__main__":
    main()

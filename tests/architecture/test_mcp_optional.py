"""Importing the experimental adapter must not install or load the MCP stack."""

import os
import subprocess
import sys

import pytest

from nova.ecosystem.mcp import mount_fastapi_mcp


def test_legacy_fastapi_reports_the_extra_without_mounting():
    with pytest.raises(ImportError, match=r"django-nova\[mcp\]"):
        mount_fastapi_mcp(object(), tools=[], auth=None)


def test_missing_fastmcp_explains_how_to_install_it(monkeypatch):
    class App:
        def mcp(self, *args, **kwargs):
            raise AssertionError("No endpoint should be registered")

    monkeypatch.setitem(sys.modules, "fastmcp.server.auth", None)
    with pytest.raises(ImportError, match=r"django-nova\[mcp\]"):
        mount_fastapi_mcp(App(), tools=[], auth=None)


def test_core_and_tool_definitions_do_not_load_optional_transports():
    code = """
import sys
import nova
import nova.ecosystem
import nova.ecosystem.mcp
assert not {"fastapi", "fastmcp", "mcp", "httpx2"}.intersection(sys.modules)
"""
    subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        check=True,
        timeout=30,
    )

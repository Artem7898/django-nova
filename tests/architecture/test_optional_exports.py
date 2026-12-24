"""Public factories explain missing extras only when they are used."""

import importlib
import sys

import pytest
from pydantic import BaseModel

from nova.core.exceptions import NovaCacheError


@pytest.mark.parametrize(
    ("adapter", "dependency", "name", "args", "message"),
    [
        ("drf", "rest_framework", "to_drf_serializer", (object,), r"django-nova\[drf\]"),
        ("fastapi", "fastapi", "to_fastapi_router", (object,), "fastapi must be installed"),
        (
            "graphql",
            "strawberry",
            "to_strawberry_type",
            (None, BaseModel),
            "strawberry-graphql must be installed",
        ),
    ],
)
def test_missing_web_extra_reports_the_required_package(
    monkeypatch, adapter, dependency, name, args, message
):
    factory = isolated_export(monkeypatch, "nova.ecosystem", adapter, dependency, name)
    with pytest.raises(ImportError, match=message):
        factory(*args)


@pytest.mark.parametrize("name", ["get_redis_client", "get_async_redis_client"])
def test_missing_redis_extra_reports_the_install_command(monkeypatch, name):
    factory = isolated_export(monkeypatch, "nova.redis", "client", "redis", name)
    with pytest.raises(NovaCacheError, match=r"django-nova\[redis\]"):
        factory()


def isolated_export(monkeypatch, package_name, adapter, dependency, name):
    package = importlib.import_module(package_name)
    module = importlib.import_module(f"{package_name}.{adapter}")
    # Restore both import caches after the test, even when other tests ran first.
    monkeypatch.delitem(sys.modules, module.__name__)
    monkeypatch.delattr(package, adapter)
    if dependency == "redis":
        monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    monkeypatch.setitem(sys.modules, dependency, None)
    return getattr(package, name)

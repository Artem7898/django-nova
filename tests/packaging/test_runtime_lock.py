"""Security floors for the development and CI baseline."""

import tomllib
from pathlib import Path

import pytest
from packaging.version import Version


@pytest.mark.parametrize(
    ("name", "minimum"),
    [
        ("django", "5.2.20"),
        ("sqlparse", "0.6.0"),
        # Optional integrations and their transitive dependencies.
        ("certifi", "2026.10.18"),
        ("djangorestframework", "3.18.2"),
        ("graphql-core", "3.2.12"),
        ("opentelemetry-api", "1.45.2"),
        ("strawberry-graphql", "0.327.2"),
        ("urllib3", "2.8.0"),
        # Local and CI tooling.
        ("cryptography", "50.0.0"),
        ("docutils", "0.23.1"),
        ("filelock", "4.3.0"),
        ("httpcore2", "2.10.0"),
        ("httpx2", "2.12.0"),
        ("uv", "0.13.4"),
        ("virtualenv", "21.14.10"),
    ],
)
def test_locked_runtime_security_floor(name, minimum):
    with (Path(__file__).resolve().parents[2] / "uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    versions = [Version(pkg["version"]) for pkg in packages if pkg["name"] == name]
    assert versions and min(versions) >= Version(minimum)

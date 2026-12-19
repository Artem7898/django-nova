"""Security floors for the development and CI baseline."""

import tomllib
from pathlib import Path

import pytest
from packaging.version import Version


@pytest.mark.parametrize(("name", "minimum"), [("django", "5.2.20"), ("sqlparse", "0.6.0")])
def test_locked_runtime_security_floor(name, minimum):
    with (Path(__file__).resolve().parents[2] / "uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    versions = [Version(pkg["version"]) for pkg in packages if pkg["name"] == name]
    assert versions and min(versions) >= Version(minimum)

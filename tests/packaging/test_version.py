"""Keep the public version and the locked development checkout in sync."""

import tomllib
from pathlib import Path

import nova


def test_public_and_locked_versions_match_project_metadata():
    root = Path(__file__).resolve().parents[2]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    packages = tomllib.loads((root / "uv.lock").read_text())["package"]
    (local,) = [pkg for pkg in packages if pkg["name"] == project["name"]]
    assert nova.__version__ == project["version"] == local["version"]

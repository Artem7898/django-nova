"""Keep the public support policy aligned with release metadata."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_security_policy_distinguishes_compatibility_from_patch_support():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lifecycle = next(
        line.split(" - ")[-1]
        for line in project["classifiers"]
        if line.startswith("Development Status ::")
    )
    policy = (ROOT / "SECURITY.md").read_text()
    assert f"Development status: {lifecycle}" in policy
    assert "| 5.2 LTS | Security updates |" in policy
    assert "| 5.0 and 5.1 | Compatibility only |" in policy

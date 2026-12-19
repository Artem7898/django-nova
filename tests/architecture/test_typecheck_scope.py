"""Key field and task implementations must participate in strict analysis."""

import json
import tomllib
from pathlib import Path


def test_typecheck_includes_all_library_modules():
    root = Path(__file__).resolve().parents[2]
    settings = json.loads((root / "pyrightconfig.json").read_text())
    build = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["pyright"]
    for config in (settings, build):
        assert config["typeCheckingMode"] == "strict"
        assert "src" in config["include"]
        excluded = config.get("exclude", [])
        for source in (root / "src/nova").rglob("*.py"):
            path = source.relative_to(root)
            assert not any(path.match(pattern) for pattern in excluded), path

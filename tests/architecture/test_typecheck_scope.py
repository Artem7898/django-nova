"""Key field and task implementations must participate in strict analysis."""

import json
import subprocess
import sys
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


def test_migration_constructor_is_fully_typed():
    """The django-stubs AddField constructor leaves Field's type arguments unknown."""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pyright",
            "--warnings",
            "--outputjson",
            "--pythonpath",
            sys.executable,
            "src/nova/db/zero_downtime.py",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["summary"]["filesAnalyzed"] == 1

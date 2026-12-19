"""Repository-local checks must use the locked development tools."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_local_hooks_use_the_lock():
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    local = next(repo for repo in config["repos"] if repo["repo"] == "local")
    entries = {hook["id"]: hook["entry"] for hook in local["hooks"]}
    assert entries["check-status"] == "uv run --locked python scripts/generate_status.py --check"
    assert entries["check-readme-badge"] == "uv run --locked python scripts/update_badge.py --check"
    assert entries["pyright-project"] == "uv run --locked pyright"


def test_generated_reports_are_ignored_only_at_repository_root():
    patterns = (ROOT / ".gitignore").read_text().splitlines()
    for filename in ("profile.prof", "pytest-run.log", "schemas.txt", "bench-models-v3.json"):
        assert f"/{filename}" in patterns
        assert filename not in patterns

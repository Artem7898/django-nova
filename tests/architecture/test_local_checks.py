"""Repository-local checks must use the locked development tools."""

import os
import subprocess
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


def test_generated_reports_are_ignored_only_at_repository_root(tmp_path):
    # An isolated checkout also works when tests run from a source archive.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    names = [
        "profile.prof",
        "worker.prof",
        "pytest-run.log",
        "worker.log",
        "schemas.txt",
        "bench-models-v3.json",
    ]
    nested = [f"benchmarks/results/{name}" for name in names]

    ignored = subprocess.run(
        ["git", "-c", f"core.excludesFile={os.devnull}", "check-ignore", *names, *nested],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )

    assert ignored.stdout.splitlines() == names

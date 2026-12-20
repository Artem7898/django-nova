"""Run the published setup steps in a fresh Django process."""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def examples(page: str) -> list[str]:
    text = (ROOT / page).read_text(encoding="utf-8")
    return re.findall(r"^```(?:bash|python)\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)


def run_project(directory: Path, *args: str) -> None:
    env = dict(os.environ, DJANGO_SETTINGS_MODULE="settings", PYTHONPATH=str(ROOT / "src"))
    result = subprocess.run(
        [sys.executable, *args],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_readme_bootstraps_articles_in_documented_order(tmp_path):
    settings = tmp_path / "settings.py"
    base = "SECRET_KEY = 'test'\n"
    settings.write_text(base)
    executed = []
    for snippet in examples("README.md"):
        if snippet.startswith("# config/settings.py"):
            settings.write_text(base + snippet)
            executed.append("register")
        if "manage.py startapp articles" in snippet:
            run_project(tmp_path, "-m", "django", "startapp", "articles")
            executed.append("startapp")
        if snippet.startswith("# articles/models.py"):
            (tmp_path / "articles" / "models.py").write_text(snippet)
            break
    assert executed == ["startapp", "register"]
    run_project(
        tmp_path,
        "-c",
        "import django; django.setup(); from django.apps import apps; "
        "assert apps.get_model('articles', 'Article')._meta.get_field('title')",
    )

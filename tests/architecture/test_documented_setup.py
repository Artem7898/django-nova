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


def test_drf_guide_creates_and_patches_an_invoice(tmp_path):
    app = tmp_path / "invoices"
    app.mkdir()
    (app / "__init__.py").touch()
    (tmp_path / "settings.py").write_text(
        "SECRET_KEY = 'test'\n"
        "INSTALLED_APPS = ['django.contrib.contenttypes', 'nova', 'invoices']\n"
        "DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}\n"
    )
    snippets = examples("docs/drf.md")
    model = next(code for code in snippets if "class Invoice(" in code)
    (app / "models.py").write_text(model)
    for code in snippets:
        if code.startswith("# invoices/serializers.py"):
            (app / "serializers.py").write_text(code)
    usage = next(code for code in snippets if "invoice = patch.save()" in code)
    run_project(
        tmp_path,
        "-c",
        "import django\ndjango.setup()\n"
        "from django.db import connection\n"
        "from invoices.models import Invoice\n"
        "with connection.schema_editor() as editor:\n    editor.create_model(Invoice)\n"
        + usage
        + "\nassert str(Invoice.objects.get().amount) == '20.00'\n",
    )


def _run_cache_example(tmp_path, snippet, commands):
    import shlex
    import tomllib

    from packaging.requirements import Requirement

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    available = {Requirement(spec).name for spec in project["dependencies"]}
    for command in commands:
        for argument in shlex.split(command)[2:]:
            package = Requirement(argument)
            available.add(package.name)
            if package.name == "django-nova":
                for extra in package.extras:
                    available.update(
                        Requirement(spec).name for spec in project["optional-dependencies"][extra]
                    )

    (tmp_path / "settings.py").write_text("SECRET_KEY = 'test'\n")
    # Hide clients available only through the development dependency group.
    blocked = "".join(
        f"sys.modules[{name!r}] = None\n"
        for name in ("redis", "pymemcache")
        if name not in available
    )
    run_project(
        tmp_path,
        "-c",
        "import sys\n"
        + blocked
        + snippet
        + "\nassert memcached_cache._state.backend.backend_name == 'memcached'"
        + "\nassert redis_cache._state.backend.backend_name == 'redis'",
    )


def test_remote_cache_example_has_its_optional_clients(tmp_path):
    commands = ["uv add django-nova[cache]"]
    for snippet in examples("docs/caching.md"):
        if "memcached_cache = QuerySetCache" in snippet:
            _run_cache_example(tmp_path, snippet, commands)
            return
        commands.extend(line for line in snippet.splitlines() if line.startswith("uv add "))
    raise AssertionError("Missing remote cache example")


def test_installation_command_supports_combined_cache_example(tmp_path):
    """Run the linked example with only the extras in the installation guide."""
    guide = (ROOT / "docs/installation.md").read_text(encoding="utf-8")
    commands = re.findall(r"`(uv add [^`\n]*pymemcache[^`\n]*)`", guide)
    assert commands
    snippet = next(
        code for code in examples("docs/caching.md") if "memcached_cache = QuerySetCache" in code
    )
    for command in set(commands):
        _run_cache_example(tmp_path, snippet, [command])

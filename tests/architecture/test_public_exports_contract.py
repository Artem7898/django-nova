"""Contracts for public exports and lazy package imports."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys

import pytest

LAZY_EXPORTS = {
    "nova.admin": {"api": ("get_admin_schema",)},
    "nova.core": {
        "context": ("bind", "clear", "get_all", "new_context", "unbind"),
        "exceptions": ("NovaValidationError",),
        "observability": ("setup_observability",),
        "tracing": ("trace_cache", "trace_model", "trace_task", "trace_validation"),
    },
    "nova.db": {
        "router": ("NovaDatabaseRouter", "replica_state", "report_replica_lag"),
        "splitter": ("chunked_migration",),
        "zero_downtime": ("AddFieldConcurrently", "CreateIndexConcurrently"),
    },
    "nova.metrics": {
        "counters": ("Counter",),
        "registry": ("MetricsRegistry",),
        "timers": ("Timer",),
    },
    "nova.query": {
        "planner": ("QueryPlan", "analyze_schema_for_relations", "apply_plan", "build_query_plan"),
    },
    "nova.redis": {
        "client": ("close_redis_clients", "get_async_redis_client", "get_redis_client"),
        "health": ("RedisHealthReport", "check_async_redis_health", "check_redis_health"),
        "locks": ("AsyncDistributedLock", "async_lock"),
        "pubsub": ("AsyncNovaPubSub",),
        "rate_limiter": ("async_check_rate_limit", "check_rate_limit"),
    },
    "nova.tasks": {
        "backends.protocol": ("TaskBackend",),
        "decorators": ("nova_task",),
        "engine": ("NovaTaskEngine",),
        "models": ("TaskResult",),
    },
    "nova.validation": {"schema_registry": ("SchemaRegistry",)},
}


@pytest.mark.parametrize("package", LAZY_EXPORTS)
def test_all_lazy_exports_resolve_to_their_implementations(package: str) -> None:
    public = importlib.import_module(package)
    exports = LAZY_EXPORTS[package]
    assert sorted(public.__all__) == sorted(name for names in exports.values() for name in names)

    for module, names in exports.items():
        for name in names:
            value = getattr(public, name)
            implementation = importlib.import_module(f"{package}.{module}")
            source = "setup_nova_logging" if name == "setup_observability" else name
            assert value is getattr(implementation, source), name
            assert getattr(public, name) is value, name


@pytest.mark.parametrize(
    ("public_module", "name", "source_module"),
    [
        ("nova", "get_default_cache", "nova.cache.queryset_cache"),
        ("nova.cache", "get_default_cache", "nova.cache.queryset_cache"),
        ("nova", "NovaManager", "nova.typing.managers"),
        ("nova.typing", "NovaManager", "nova.typing.managers"),
        ("nova", "TypedField", "nova.typing.fields"),
        ("nova.typing", "TypedField", "nova.typing.fields"),
        ("nova", "TypedQuerySet", "nova.typing.querysets"),
    ],
)
def test_public_export_matches_implementation(
    public_module: str,
    name: str,
    source_module: str,
) -> None:
    public = importlib.import_module(public_module)
    source = importlib.import_module(source_module)

    assert name in public.__all__
    assert getattr(public, name) is getattr(source, name)


@pytest.mark.parametrize(
    "module_name",
    ["nova", "nova.cache", "nova.typing", *LAZY_EXPORTS],
)
def test_unknown_export_raises_attribute_error(
    module_name: str,
) -> None:
    module = importlib.import_module(module_name)

    with pytest.raises(AttributeError):
        _ = module.__nova_missing_export__


def test_package_imports_do_not_load_django_or_pydantic() -> None:
    # A separate interpreter avoids pytest-django's initialized state.
    code = """
import importlib
import sys

class DependencyBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {"django", "pydantic"}:
            raise AssertionError(
                f"Package import eagerly requested {fullname}"
            )
        return None

assert not any(
    name.split(".", 1)[0] in {"django", "pydantic"}
    for name in sys.modules
)

sys.meta_path.insert(0, DependencyBlocker())

for name in ("nova", "nova.cache", "nova.typing"):
    importlib.import_module(name)

for package in sys.argv[1:]:
    importlib.import_module(package)
    loaded = [module for module in sys.modules if module.startswith(package + ".")]
    assert not loaded, loaded
"""

    env = os.environ.copy()
    env.pop("DJANGO_SETTINGS_MODULE", None)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)

    result = subprocess.run(
        [sys.executable, "-c", code, *LAZY_EXPORTS],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr

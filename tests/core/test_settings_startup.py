"""Exercise settings bootstrap in a fresh interpreter, including real writes."""

import os
import subprocess
import sys
from pathlib import Path


def test_early_cache_import_keeps_configured_routing_and_redis_checks():
    script = """
import django
from django.conf import settings
from unittest.mock import patch

from nova import get_default_cache
from nova.conf import nova_settings
from nova.db.router import NovaDatabaseRouter

assert not settings.configured
assert nova_settings.primary_db_alias == "default"
aliases = ["default", "master", "standby"]
settings.configure(
    SECRET_KEY="test",
    INSTALLED_APPS=["django.contrib.contenttypes", "nova"],
    DATABASES={alias: {"ENGINE":"django.db.backends.sqlite3", "NAME":":memory:"} for alias in aliases},
    DATABASE_ROUTERS=[NovaDatabaseRouter()],
    NOVA_PRIMARY_DB_ALIAS="master",
    NOVA_REPLICA_DB_ALIAS="standby",
    NOVA_CACHE_BACKEND="redis",
)
django.setup()

from django.core.checks import run_checks
from django.db import models, connections, router
from django.test import override_settings
from nova import NovaModel
from redis.exceptions import ConnectionError

class Payment(NovaModel):
    amount = models.IntegerField()
    class Meta:
        app_label = "billing"

for alias in aliases:
    with connections[alias].schema_editor() as editor:
        editor.create_model(Payment)
    Payment.objects.using(alias).bulk_create([Payment(pk=1, amount=10)])
payment = Payment.objects.using("standby").get(pk=1)
payment.amount = 12
payment.save()
Payment.objects.create(amount=20)
rows = {
    db: list(Payment.objects.using(db).order_by("pk").values_list("amount", flat=True))
    for db in aliases
}
assert rows == {"master":[12, 20], "standby":[10], "default":[10]}, rows
assert nova_settings.primary_db_alias == "master"
# Re-populating the application registry during a test must not persist
# temporary settings in the process-wide router.
with override_settings(NOVA_PRIMARY_DB_ALIAS="default"):
    with override_settings(INSTALLED_APPS=[*settings.INSTALLED_APPS, "django.contrib.auth"]):
        pass
assert router.db_for_write(Payment) == "master"
with patch("redis.Redis.ping", side_effect=ConnectionError("offline")) as ping:
    assert "nova.E001" in [problem.id for problem in run_checks(tags=["nova"])]
    ping.assert_called_once()
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    env.pop("DJANGO_SETTINGS_MODULE", None)
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=45
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_early_cache_handles_refresh_and_tracing_waits_for_settings():
    script = """
from unittest.mock import patch
import django
from django.conf import settings
from django.test import override_settings
from nova import get_default_cache
from nova.cache.queryset_cache import QuerySetCache
from nova.cache.backends.memory import MemoryCacheBackend
from nova.core import tracing

early = get_default_cache()
peer = QuerySetCache(ttl=11)
explicit = QuerySetCache(backend=MemoryCacheBackend())
initial = early._state
assert initial is peer._state
assert initial.backend.backend_name == 'memory'
with patch.object(tracing.trace, 'get_tracer') as acquire:
    assert tracing.get_tracer('startup') is None
    acquire.assert_not_called()
    assert not settings.configured
    settings.configure(
        SECRET_KEY='isolated',
        INSTALLED_APPS=['django.contrib.contenttypes', 'nova'],
        NOVA_CACHE_BACKEND='null',
        NOVA_CACHE_TTL=77,
        NOVA_CACHE_MAXSIZE=9,
        NOVA_TRACING_ENABLED=False,
    )
    django.setup()
    assert tracing.get_tracer('disabled') is None
    acquire.assert_not_called()
    with override_settings(NOVA_TRACING_ENABLED=True):
        assert tracing.get_tracer('enabled') is acquire.return_value
    acquire.assert_called_once_with('enabled')

assert early._state is not initial
assert early._state.backend.backend_name == 'null'
assert early._state.index_limit == 9
assert early._ttl == 77
assert peer._ttl == 11
assert peer._state is early._state is get_default_cache()._state is QuerySetCache()._state
assert explicit._state.backend.backend_name == 'memory'
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    env.pop("DJANGO_SETTINGS_MODULE", None)
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=45
    )
    assert result.returncode == 0, result.stdout + result.stderr

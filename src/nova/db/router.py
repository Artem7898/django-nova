"""
Read Replica Database Router for Nova.
Architecture: Context-local state + In-Memory Lag Tracker with Redis backend.
Provides transparent failover to Master if replica lags beyond threshold.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from django.db import DEFAULT_DB_ALIAS

from nova.conf import nova_settings

_use_replica: ContextVar[bool] = ContextVar("nova_use_replica", default=False)


class ReplicaState:
    """Manage replica selection independently per execution context."""

    def set_read_from_replica(self) -> None:
        _use_replica.set(True)

    def clear_replica_state(self) -> None:
        _use_replica.set(False)

    def should_use_replica(self) -> bool:
        return _use_replica.get()

    @contextmanager
    def read_scope(self) -> Generator[None, None, None]:
        token = _use_replica.set(True)
        try:
            yield
        finally:
            # A write cancels every active replica request in this context.
            if self.should_use_replica():
                _use_replica.reset(token)


# Global state manager instance
replica_state = ReplicaState()


class _ReplicaLagTracker:
    """
    In-memory tracker for replication lag.
    Prevents Redis network overhead on every database query by using local caching
    and Double-Checked Locking pattern.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lag_ms: float = float("inf")
        self._last_check_ts: float = float("-inf")

    def get_lag(self) -> float:
        """Returns cached lag, updates from Redis if interval has passed."""
        now = time.monotonic()
        interval_sec = nova_settings.replica_lag_check_interval_ms / 1000.0

        # Fast path: no locking if interval hasn't passed
        if (now - self._last_check_ts) >= interval_sec:
            with self._lock:
                # Double-checked locking: ensure only one thread updates the value
                if (now - self._last_check_ts) >= interval_sec:
                    self._fetch_lag_from_redis()
                    self._last_check_ts = now

        return self._lag_ms

    def _fetch_lag_from_redis(self) -> None:
        """Fetches lag from Redis. Fails safely to infinity (forces Master read)."""
        try:
            from nova.redis.client import get_redis_client

            client = get_redis_client()
            # We expect an external monitor (for example, pg_stat_replication) to write a number here
            lag_val = client.get("nova:replica_lag")
            self._lag_ms = float(lag_val) if lag_val is not None else float("inf")
        except Exception:
            # FAIL-SAFE: If Redis is unreachable, we assume replica is unhealthy
            # to prevent serving stale data. Route all traffic to Master.
            self._lag_ms = float("inf")

    def is_healthy(self) -> bool:
        """Check if current lag is within acceptable bounds."""
        return 0 <= self.get_lag() <= nova_settings.replica_max_lag_ms


# Global tracker instance
_lag_tracker = _ReplicaLagTracker()


def report_replica_lag(lag_ms: float) -> None:
    """
    Helper function to update replication lag in Redis.
    Should be called by an external cron job, Celery beat, or Postgres trigger.
    """
    try:
        from nova.redis.client import get_redis_client

        client = get_redis_client()
        # Set with TTL slightly higher than check interval to auto-cleanup if monitor dies
        ttl = max(2, int(nova_settings.replica_lag_check_interval_ms / 1000) + 1)
        client.set("nova:replica_lag", str(lag_ms), ex=ttl)
    except Exception:
        # If we can't report lag, it's a monitoring issue, not critical for the app
        pass


class NovaDatabaseRouter:
    """
    Django Database Router with automatic Lag Awareness.
    Add `nova.db.router.NovaDatabaseRouter` to the Django `DATABASE_ROUTERS` list.
    """

    @staticmethod
    def _primary_for_instance(instance: Any) -> str | None:
        alias = instance._state.db if instance is not None else None
        if alias == nova_settings.replica_db_alias:
            # Returning None here lets Django reuse the instance's replica.
            return nova_settings.primary_db_alias
        if alias is None and nova_settings.primary_db_alias != DEFAULT_DB_ALIAS:
            return nova_settings.primary_db_alias
        # Respect other database groups and Django's ordinary default fallback.
        return None

    def db_for_read(self, model: Any, **hints: Any) -> str | None:
        """
        Routes to replica IF requested via .using_replica() AND lag is acceptable.
        Transparently falls back to Master if replica is lagging.
        """
        instance = hints.get("instance")
        alias = instance._state.db if instance is not None else None
        if (
            alias in (None, nova_settings.primary_db_alias, nova_settings.replica_db_alias)
            and replica_state.should_use_replica()
            and _lag_tracker.is_healthy()
        ):
            return nova_settings.replica_db_alias
        return self._primary_for_instance(instance)

    def db_for_write(self, model: Any, **hints: Any) -> str | None:
        """
        Routes writes to Master.
        Clears context-local replica state to prevent stale reads in the same request.
        """
        replica_state.clear_replica_state()
        return self._primary_for_instance(hints.get("instance"))

    def allow_relation(
        self, obj1: Any = None, obj2: Any = None, model2: Any = None, **hints: Any
    ) -> bool | None:
        """Defer to Django. Keep accepting the legacy third positional argument."""
        return None

    def allow_migrate(
        self, db: str, app_label: str, model_name: str | None = None, **hints: Any
    ) -> bool | None:
        """Defer to Django, including when a historical model is supplied."""
        return None

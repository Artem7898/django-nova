"""Pydantic-based Django settings."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import Field, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class NovaSettings(BaseSettings):
    """Type-safe settings. Reads from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Django core
    secret_key: str = Field(..., description="Django SECRET_KEY")
    debug: bool = False
    allowed_hosts: list[str] = ["localhost"]
    database_url: str = Field(
        default="postgres://user:pass@localhost:5432/db",
        description="PostgreSQL connection string",
    )

    # Nova specific
    nova_cache_backend: str = Field(default="memory", description="memory | redis")
    nova_redis_url: RedisDsn | None = None
    nova_cache_ttl: int = Field(default=120, ge=1)
    nova_strict_validation: bool = Field(default=True)
    nova_task_worker_enabled: bool = Field(default=False)

    def to_django_settings(self) -> dict[str, Any]:
        """Convert Nova settings to standard Django settings dict."""
        parsed = urlsplit(self.database_url)
        if parsed.scheme not in {"postgres", "postgresql"}:
            raise ValueError("database_url must use postgres or postgresql")
        options = dict(parse_qsl(parsed.query, keep_blank_values=True))
        database = {
            "ENGINE": "django.db.backends.postgresql",
            "URL": self.database_url,
            "NAME": options.pop("dbname", unquote(parsed.path.removeprefix("/"))),
            "USER": options.pop("user", unquote(parsed.username or "")),
            "PASSWORD": options.pop("password", unquote(parsed.password or "")),
            "HOST": options.pop("host", unquote(parsed.hostname or "")),
            "PORT": options.pop("port", str(parsed.port) if parsed.port is not None else ""),
            "OPTIONS": options,
        }
        config: dict[str, Any] = {
            "DEBUG": self.debug,
            "SECRET_KEY": self.secret_key,
            "ALLOWED_HOSTS": self.allowed_hosts,
            "DATABASES": {"default": database},
            "NOVA_CACHE_BACKEND": self.nova_cache_backend,
            "NOVA_CACHE_TTL": self.nova_cache_ttl,
            "NOVA_STRICT_VALIDATION": self.nova_strict_validation,
            "NOVA_TASK_WORKER_ENABLED": self.nova_task_worker_enabled,
            # Keep the nested mapping and database URL for existing callers.
            "NOVA": {
                "CACHE_BACKEND": self.nova_cache_backend,
                "CACHE_TTL": self.nova_cache_ttl,
                "STRICT_VALIDATION": self.nova_strict_validation,
            },
        }
        if self.nova_redis_url is not None:
            config["NOVA_REDIS_URL"] = str(self.nova_redis_url)
        return config

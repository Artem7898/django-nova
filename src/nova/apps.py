from __future__ import annotations

from functools import cache
from typing import Any

from django.apps import AppConfig
from django.apps import apps as django_apps


@cache
def _initialize_settings() -> None:
    # The router may already hold this object after an early import. Django
    # can repopulate its app registry during tests under temporary settings.
    from nova.conf import nova_settings

    nova_settings.load_django_settings()


class NovaAppConfig(AppConfig):
    name = "nova"
    verbose_name = "Django Nova"

    def ready(self) -> None:
        _initialize_settings()

        # 1. Register System Checks (Fail-Fast mechanism)
        import nova.core.checks  # type: ignore # noqa: F401

        # 2. Connect Cache Invalidation Signals
        from nova.cache.invalidation import connect_invalidation
        from nova.typing.models import NovaModel

        for raw_model in django_apps.get_models():
            if issubclass(raw_model, NovaModel):
                meta: Any = raw_model._meta
                if not getattr(meta, "abstract", True):
                    connect_invalidation(raw_model)

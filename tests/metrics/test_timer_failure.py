"""Failing instrumentation must not replace an active application exception."""

import pytest

from nova.metrics import MetricsRegistry, Timer
from nova.metrics import registry as metrics_module
from nova.metrics.exporters import NullExporter


class Offline(NullExporter):
    def timing(self, metric, duration_ms):
        raise ConnectionError("Metrics service offline")


@pytest.fixture
def offline(monkeypatch):
    registry = MetricsRegistry()
    registry.register_exporter(Offline())
    monkeypatch.setattr(metrics_module, "_registry", registry)


def test_timer_preserves_application_error(offline):
    original = ValueError("Invalid quantity")
    with pytest.raises(ValueError) as caught, Timer("inventory.adjust"):
        raise original
    assert caught.value is original
    assert caught.value.__context__ is None


def test_successful_operation_still_reports_exporter_failure(offline):
    with pytest.raises(ConnectionError, match="offline"), Timer("inventory.adjust"):
        pass

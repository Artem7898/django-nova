"""Guard the source provenance of archived benchmark tables."""

import json
from pathlib import Path


def test_unversioned_cache_report_is_marked_historical_with_source_hash():
    archive = Path(__file__).resolve().parents[2] / "benchmarks" / "results"
    data = json.loads((archive / "cache-cost-local-sqlite.json").read_text(encoding="utf-8"))
    environment = data["environment"]
    report = (archive / "REPORT-local-sqlite.md").read_text(encoding="utf-8")
    preamble = report.split("## ", 1)[0]
    assert environment["git_commit"] is None
    assert "historical" in preamble.lower()
    assert environment["cache_source_sha256"]["queryset_cache.py"] in preamble

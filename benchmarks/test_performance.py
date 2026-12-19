"""Independent Pydantic validation and matched Django/Nova constructor timings."""

from typing import Any

import pytest
from scripts.pyperf_bench import bench_django, bench_nova, bench_pydantic


@pytest.mark.benchmark(group="dto_validation")
def test_pydantic_pure_perf(benchmark: Any) -> None:
    """Benchmark pure Pydantic validation."""
    result = benchmark(bench_pydantic)
    assert (result.name, result.h_index) == ("Artem", 42)


@pytest.mark.benchmark(group="unsaved_construction")
def test_django_model_construction_perf(benchmark: Any) -> None:
    """Benchmark unsaved Django model construction."""
    result = benchmark(bench_django)
    assert (result.name, result.h_index) == ("Artem", 42)


@pytest.mark.benchmark(group="unsaved_construction")
def test_nova_model_full_perf(benchmark: Any) -> None:
    """Benchmark unsaved Nova model construction."""
    result = benchmark(bench_nova)
    assert (result.name, result.h_index) == ("Artem", 42)

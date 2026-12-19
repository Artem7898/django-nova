"""Checks for the standalone constructor benchmark and pytest timing boundary."""

import gc
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

import pytest
from benchmarks import test_performance

ROOT = Path(__file__).resolve().parents[2]


def test_import_does_not_measure_or_change_gc_state():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import gc; gc.disable(); import scripts.bench; assert not gc.isenabled()",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_only_equivalent_constructors_are_paired_in_fresh_processes():
    result = subprocess.run(
        [
            sys.executable,
            "scripts/bench.py",
            "--processes",
            "2",
            "--repeats",
            "2",
            "--iterations",
            "3",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    workers = report["workers"]
    assert len(workers) == len({w["pid"] for w in workers}) == 2
    assert report["iterations"] == 3
    assert report["median_nova_minus_django_us"] == statistics.median(
        pair["nova"] - pair["django"] for worker in workers for pair in worker["construction_us"]
    )
    for worker in workers:
        assert worker["pid"] != os.getpid()
        pairs = worker["construction_us"]
        assert len(pairs) == 2
        assert set(pairs[0]) == {"django", "nova"}
        assert list(pairs[0]) == list(reversed(pairs[1]))
        assert set(worker["independent_us"]) == {"pydantic_validation", "to_pydantic"}


def test_timed_calls_return_instances_for_checks_outside_the_timer():
    def timer(construct):
        result = construct()
        assert (result.name, result.h_index) == ("Artem", 42)
        return result

    test_performance.test_pydantic_pure_perf(timer)
    test_performance.test_nova_model_full_perf(timer)
    test_performance.test_django_model_construction_perf(timer)


@pytest.mark.parametrize("enabled", [True, False])
def test_failed_timing_restores_previous_gc_state(enabled):
    from scripts.bench import measure

    def fail():
        assert not gc.isenabled()
        raise ValueError("operation failed")

    restore = gc.enable if gc.isenabled() else gc.disable
    try:
        if enabled:
            gc.enable()
        else:
            gc.disable()
        with pytest.raises(ValueError, match="operation failed"):
            measure(fail, 1)
        assert gc.isenabled() is enabled
    finally:
        restore()

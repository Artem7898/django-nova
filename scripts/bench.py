"""Run paired Django/Nova construction timings in fresh, sequential workers."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import timeit
from collections.abc import Callable
from pathlib import Path


def measure(operation: Callable[[], object], iterations: int) -> float:
    """Return microseconds per call. timeit restores the caller's GC state."""
    return timeit.timeit(operation, number=iterations) * 1_000_000 / iterations


def run_worker(index: int, repeats: int, iterations: int) -> dict[str, object]:
    # Initialize Django only in the worker. Share inputs with the pyperf script.
    from scripts.pyperf_bench import bench_django, bench_nova, bench_pydantic

    django_model = bench_django()
    nova_model = bench_nova()
    dto = bench_pydantic()
    for result in (django_model, nova_model, dto):
        if (result.name, result.h_index) != ("Artem", 42):
            raise ValueError("Benchmark inputs differ")
    if nova_model.to_pydantic() != dto:
        raise ValueError("Conversion and DTO output differ")

    constructors = {"django": bench_django, "nova": bench_nova}
    pairs = []
    for repeat in range(repeats):
        order = ("django", "nova") if (index + repeat) % 2 == 0 else ("nova", "django")
        pairs.append({name: measure(constructors[name], iterations) for name in order})

    return {
        "pid": os.getpid(),
        "construction_us": pairs,
        "independent_us": {
            "pydantic_validation": measure(bench_pydantic, iterations),
            "to_pydantic": measure(nova_model.to_pydantic, iterations),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--processes", type=int, default=3)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--iterations", type=int, default=10_000)
    parser.add_argument("--worker", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.processes, args.repeats, args.iterations) < 1:
        parser.error("processes, repeats and iterations must be positive")

    if args.worker is not None:
        print(json.dumps(run_worker(args.worker, args.repeats, args.iterations)))
        return

    workers = []
    for index in range(args.processes):
        output = subprocess.check_output(
            [
                sys.executable,
                "-m",
                "scripts.bench",
                "--worker",
                str(index),
                "--repeats",
                str(args.repeats),
                "--iterations",
                str(args.iterations),
            ],
            cwd=Path(__file__).resolve().parents[1],
            text=True,
        )
        workers.append(json.loads(output))

    report = {
        "iterations": args.iterations,
        "workers": workers,
        "median_nova_minus_django_us": statistics.median(
            pair["nova"] - pair["django"]
            for worker in workers
            for pair in worker["construction_us"]
        ),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

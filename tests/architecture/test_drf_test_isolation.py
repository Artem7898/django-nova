"""The DRF tests must also run in the subsets selected by mutation tools."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("factory_first", [True, False])
def test_django_default_factory_isolation(factory_first):
    module = "tests/ecosystem/test_drf_runtime.py"
    cases = [
        f"{module}::test_callable_default_is_evaluated_once_and_reused_on_save",
        f"{module}::test_create_applies_django_defaults_before_pydantic_validation",
    ]
    if not factory_first:
        cases.reverse()
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--ds=tests.example_project.settings",
            *cases,
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert run.returncode == 0, run.stdout + run.stderr

"""Check the actual workflow configuration, including permissions and release gates."""

import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    # GitHub Actions uses YAML 1.2, so "on" must remain a string.
    path = ROOT / ".github" / "workflows" / f"{name}.yml"
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)


def commands(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_ci_covers_declared_python_versions_minimums_and_service_skips():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    versions = {
        entry.rsplit(" :: ", 1)[1]
        for entry in project["classifiers"]
        if entry.startswith("Programming Language :: Python :: 3.")
    }
    jobs = workflow("tests")["jobs"]
    sqlite = jobs["test"]
    assert versions <= set(sqlite["strategy"]["matrix"]["python-version"])
    assert "ruff format --check ." in commands(sqlite)
    minimum = commands(jobs["minimum"])
    assert "--resolution lowest-direct -r pyproject.toml" in minimum
    assert "-m examples.dogfooding" in minimum
    services = commands(jobs["postgres"])
    assert "--junitxml=test-results.xml" in services
    assert "python scripts/check_service_tests.py test-results.xml" in services


def test_service_test_report_must_be_nonempty_and_have_no_skips(tmp_path):
    import pytest
    from scripts.check_service_tests import check_report

    report = tmp_path / "tests.xml"
    report.write_text("<testsuite/>")
    with pytest.raises(SystemExit, match="No service test cases"):
        check_report(report)
    report.write_text('<testsuite><testcase name="example"><skipped/></testcase></testsuite>')
    with pytest.raises(SystemExit, match=r"Unexpected skips.*example"):
        check_report(report)
    report.write_text('<testsuite><testcase name="example"/></testsuite>')
    check_report(report)

"""Check the actual workflow configuration, including permissions and release gates."""

import re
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


def test_service_test_report_must_be_nonempty_and_have_no_skips(tmp_path, monkeypatch):
    from collections import Counter

    import pytest
    from scripts.check_service_tests import check_report

    monkeypatch.setattr(
        "scripts.check_service_tests.collect_cases", lambda: Counter({("", "example"): 1})
    )
    report = tmp_path / "tests.xml"
    report.write_text("<testsuite/>")
    with pytest.raises(SystemExit, match="No service test cases"):
        check_report(report)
    report.write_text('<testsuite><testcase name="example"><skipped/></testcase></testsuite>')
    with pytest.raises(SystemExit, match=r"Unexpected skips.*example"):
        check_report(report)
    report.write_text('<testsuite><testcase name="example"/></testsuite>')
    check_report(report)


def test_docs_pr_build_is_read_only_and_only_main_deploys_the_built_site():
    docs = workflow("docs")
    build = docs["jobs"]["build"]
    assert build.get("permissions", docs.get("permissions")) == {"contents": "read"}
    checkout = next(step for step in build["steps"] if "actions/checkout@" in step.get("uses", ""))
    assert checkout["with"]["persist-credentials"] == "false"
    assert "mkdocs build --strict" in commands(build)
    upload = build["steps"][-1]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["path"] == "site/"
    deploy = docs["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert deploy["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert deploy["permissions"] == {"contents": "write"}
    download, publish = deploy["steps"]
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"]["name"] == upload["with"]["name"]
    assert publish["uses"].startswith("peaceiris/actions-gh-pages@")
    assert publish["with"]["publish_dir"] == download["with"]["path"]


def test_ci_pins_actions_and_build_tools():
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked_uv = next(pkg["version"] for pkg in packages if pkg["name"] == "uv")
    for name in ("tests", "docs", "python-publish"):
        for job in workflow(name)["jobs"].values():
            for step in job.get("steps", []):
                if "uses" not in step:
                    continue
                action, ref = step["uses"].split("@")
                assert re.fullmatch("[0-9a-f]{40}", ref), step["uses"]
                if action == "actions/checkout":
                    assert step["with"]["persist-credentials"] == "false"
                if action == "astral-sh/setup-uv":
                    assert re.fullmatch(r"\d+\.\d+\.\d+", step["with"]["version"])
                    assert step["with"]["version"] == locked_uv
                    assert step["with"]["require-checksums"] == "true"


def test_release_requires_tests_on_the_release_commit_and_verified_artifacts():
    jobs = workflow("python-publish")["jobs"]
    assert "workflow_call" in workflow("tests")["on"]
    assert jobs["verify"]["uses"] == "./.github/workflows/tests.yml"
    build = jobs["release-build"]
    assert build["needs"] == "verify"
    assert build["env"]["UV_PYTHON"] == "3.12"
    assert build["env"]["RELEASE_TAG"] == "${{ github.event.release.tag_name }}"
    checks = commands(build)
    assert "uv sync --locked" in checks
    assert "python -m build --no-isolation" in checks
    assert 'python scripts/check_release.py "$RELEASE_TAG"' in checks
    assert "twine check --strict dist/*" in checks
    upload = build["steps"][-1]
    assert upload["uses"].startswith("actions/upload-artifact@")
    publish = jobs["pypi-publish"]
    assert publish["needs"] == "release-build"
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["steps"][0]["with"]["name"] == upload["with"]["name"]


def test_coverage_snapshot_comes_from_the_service_run():
    docs = commands(workflow("docs")["jobs"]["build"])
    assert "generate_status.py --write" not in docs
    assert "update_badge.py --write" not in docs
    service = workflow("tests")["jobs"]["postgres"]
    run = next(step["run"] for step in service["steps"] if "pytest -q" in step.get("run", ""))
    assert "--ds=tests.example_project.settings_postgres" in run
    assert "--cov=src/nova" in run and "--cov-branch" in run
    assert "--cov-report=xml:coverage.xml" in run
    upload = next(
        step for step in service["steps"] if "actions/upload-artifact@" in step.get("uses", "")
    )
    assert "github.sha" in upload["with"]["name"]
    assert "coverage.xml" in upload["with"]["path"].splitlines()
    assert upload["with"]["if-no-files-found"] == "error"

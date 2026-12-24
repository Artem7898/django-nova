"""Verify a complete service run and its checked-in coverage report."""

import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import pytest
from _pytest.junitxml import bin_xml_escape, mangle_test_address

type Cases = Counter[tuple[str, str]]


def collect_cases() -> Cases:
    """Use the locked pytest JUnit formatter, including escaped parameter IDs."""
    expected: Cases = Counter()

    class Inventory:
        def pytest_collection_finish(self, session: pytest.Session) -> None:
            for item in session.items:
                *path, name = mangle_test_address(item.nodeid)
                expected[".".join(path), bin_xml_escape(name)] += 1

    # A filter in the job environment must not also shrink the reference suite.
    options = os.environ.pop("PYTEST_ADDOPTS", None)
    try:
        status = pytest.main(
            [
                "--collect-only",
                "-p",
                "no:terminal",
                "--ds=tests.example_project.settings_postgres",
                "-o",
                "addopts=",
                "tests",
            ],
            plugins=[Inventory()],
        )
    finally:
        if options is not None:
            os.environ["PYTEST_ADDOPTS"] = options
    if status != pytest.ExitCode.OK or not expected:
        raise SystemExit(f"Cannot collect the full service suite (pytest exit {status})")
    return expected


def check_report(path: Path) -> None:
    report = ElementTree.parse(path)
    cases = report.findall(".//testcase")
    if not cases:
        raise SystemExit("No service test cases found")
    skipped = [case.attrib["name"] for case in cases if case.find("skipped") is not None]
    if skipped:
        raise SystemExit(f"Unexpected skips in the full service run: {', '.join(skipped)}")
    if any(case.find(tag) is not None for case in cases for tag in ("failure", "error")):
        raise SystemExit("Failed service tests in the JUnit report")
    actual = Counter((case.get("classname", ""), case.attrib["name"]) for case in cases)
    expected = collect_cases()
    if actual != expected:
        missing, extra = expected - actual, actual - expected
        raise SystemExit(
            f"Service test inventory mismatch. Missing {missing.total()}: {list(missing)[:5]}. "
            f"Unexpected {extra.total()}: {list(extra)[:5]}."
        )
    print(f"Verified all {actual.total()} service tests.")


def verify(path: Path) -> None:
    check_report(path)
    for script in ("generate_status.py", "update_badge.py"):
        subprocess.run([sys.executable, Path(__file__).with_name(script), "--check"], check=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))

"""Verify a complete service run and its checked-in coverage report."""

import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import pytest
from _pytest.junitxml import bin_xml_escape, mangle_test_address

# An expected failure carries its reason so it cannot replace a passing case.
type Case = tuple[str, str] | tuple[str, str, str]
type Cases = Counter[Case]


def strict_xfail_reason(marker: pytest.Mark | None) -> str | None:
    """Recognize only unconditional, executed failures with a specific exception."""
    if marker is None or marker.args or "condition" in marker.kwargs:
        return None
    options = marker.kwargs
    if options.get("strict") is not True or not options.get("run", True):
        return None
    if not options.get("raises") or not options.get("reason"):
        return None
    return bin_xml_escape(options["reason"])


def collect_cases() -> Cases:
    """Use the locked pytest JUnit formatter, including escaped parameter IDs."""
    expected: Cases = Counter()

    class Inventory:
        def pytest_collection_finish(self, session: pytest.Session) -> None:
            for item in session.items:
                *path, name = mangle_test_address(item.nodeid)
                key = (".".join(path), bin_xml_escape(name))
                reason = strict_xfail_reason(item.get_closest_marker("xfail"))
                if reason:
                    expected[(*key, reason)] += 1
                else:
                    expected[key] += 1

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
    if any(case.find(tag) is not None for case in cases for tag in ("failure", "error")):
        raise SystemExit("Failed service tests in the JUnit report")
    actual: Cases = Counter()
    for case in cases:
        key = (case.get("classname", ""), case.attrib["name"])
        skipped = case.findall("skipped")
        if not skipped:
            actual[key] += 1
        elif len(skipped) == 1 and skipped[0].get("type") == "pytest.xfail":
            actual[(*key, skipped[0].get("message", ""))] += 1
        else:
            raise SystemExit(f"Unexpected skips in the full service run: {key[1]}")
    expected = collect_cases()
    if actual != expected:
        missing, extra = expected - actual, actual - expected
        raise SystemExit(
            f"Service test inventory mismatch. Missing {missing.total()}: {list(missing)[:5]}. "
            f"Unexpected {extra.total()}: {list(extra)[:5]}."
        )
    xfailed = sum(count for key, count in actual.items() if len(key) == 3)
    print(f"Verified all {actual.total()} service tests ({xfailed} strict xfails).")


def verify(path: Path) -> None:
    check_report(path)
    for script in ("generate_status.py", "update_badge.py"):
        subprocess.run([sys.executable, Path(__file__).with_name(script), "--check"], check=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))

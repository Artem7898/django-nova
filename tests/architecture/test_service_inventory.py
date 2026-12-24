"""The service job must detect a truncated or substituted test selection."""

import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from scripts import check_service_tests


def test_cli_rejects_one_passing_case_as_a_full_run(tmp_path):
    report = tmp_path / "test-results.xml"
    report.write_text('<testsuite><testcase classname="tests.demo" name="one"/></testsuite>')
    result = subprocess.run(
        [sys.executable, check_service_tests.__file__, report],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0
    assert "Service test inventory mismatch" in result.stderr


def test_compare_full_names_parameters_and_multiplicity(tmp_path, monkeypatch):
    expected = Counter({("a", "test_row[x::y]"): 1, ("b", "test_row[x::y]"): 1})
    monkeypatch.setattr(check_service_tests, "collect_cases", lambda: expected)
    report = tmp_path / "cases.xml"
    first = '<testcase classname="a" name="test_row[x::y]"/>'
    second = '<testcase classname="b" name="test_row[x::y]"/>'
    report.write_text(f"<testsuite>{first}{second}</testsuite>")
    check_service_tests.check_report(report)
    report.write_text(f"<testsuite>{first}{first}</testsuite>")
    with pytest.raises(SystemExit, match="inventory mismatch"):
        check_service_tests.check_report(report)
    report.write_text(f"<testsuite>{first}{second}{second}</testsuite>")
    with pytest.raises(SystemExit, match="inventory mismatch"):
        check_service_tests.check_report(report)
    failure = second.replace("/>", "><failure/></testcase>")
    report.write_text(f"<testsuite>{first}{failure}</testsuite>")
    with pytest.raises(SystemExit, match="Failed service"):
        check_service_tests.check_report(report)


def test_service_check_requires_current_snapshot_and_badge(tmp_path, monkeypatch):
    report = tmp_path / "report.xml"
    report.write_text('<testsuite><testcase classname="a" name="ok"/></testsuite>')
    monkeypatch.setattr(check_service_tests, "collect_cases", lambda: Counter({("a", "ok"): 1}))
    calls = []

    def run(args, *, check):
        assert check
        calls.append((Path(args[1]).name, args[2:]))

    monkeypatch.setattr(subprocess, "run", run)
    check_service_tests.verify(report)
    assert calls == [("generate_status.py", ["--check"]), ("update_badge.py", ["--check"])]


def test_only_strict_executed_xfails_with_a_reason_are_expected():
    options = {"reason": "known", "strict": True, "raises": ValueError}
    reason = check_service_tests.strict_xfail_reason

    assert reason(pytest.mark.xfail(**options).mark) == "known"
    assert reason(pytest.mark.xfail(False, **options).mark) is None
    for override in ({"strict": False}, {"reason": ""}, {"raises": None}, {"run": False}):
        assert reason(pytest.mark.xfail(**(options | override)).mark) is None


def test_service_report_rejects_mislabelled_xfails(tmp_path, monkeypatch):
    expected = Counter({("a", "broken", "known"): 1, ("a", "normal"): 1})
    monkeypatch.setattr(check_service_tests, "collect_cases", lambda: expected)
    report = tmp_path / "cases.xml"
    xfail = '<skipped type="pytest.xfail" message="known"/>'

    def verify(broken, normal=""):
        report.write_text(
            f'<testsuite><testcase classname="a" name="broken">{broken}</testcase>'
            f'<testcase classname="a" name="normal">{normal}</testcase></testsuite>'
        )
        check_service_tests.check_report(report)

    verify(xfail)
    for broken, normal in [("", ""), ("", xfail), (xfail.replace("known", "different"), "")]:
        with pytest.raises(SystemExit, match="inventory mismatch"):
            verify(broken, normal)
    with pytest.raises(SystemExit, match="Unexpected skips"):
        verify('<skipped type="pytest.skip" message="known"/>')
    with pytest.raises(SystemExit, match="Failed service"):
        verify('<failure message="XPASS(strict)"/>')

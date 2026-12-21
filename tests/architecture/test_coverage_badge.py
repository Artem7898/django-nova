"""Keep the published percentage consistent with the line coverage report."""

from scripts import update_badge


def test_badge_uses_line_counts_and_matches_status_precision(tmp_path, monkeypatch):
    report = tmp_path / "coverage.xml"
    readme = tmp_path / "README.md"
    monkeypatch.setattr(update_badge, "COVERAGE_XML", report)
    monkeypatch.setattr(update_badge, "README", readme)
    # A four-place rounded line-rate would display 93.8% instead of 93.7%.
    report.write_text('<coverage lines-covered="93749" lines-valid="100000" line-rate="0.9375"/>')
    readme.write_text(
        "[![Coverage](https://img.shields.io/badge/coverage-93%-brightgreen.svg)](STATUS.md)"
    )
    updated = update_badge.get_new_readme_content()
    assert updated == (
        "[![Coverage](https://img.shields.io/badge/coverage-93.7%25-brightgreen.svg)](STATUS.md)"
    )
    readme.write_text(updated)
    assert update_badge.get_new_readme_content() is None


def test_badge_accepts_rate_only_reports(tmp_path, monkeypatch):
    report = tmp_path / "coverage.xml"
    readme = tmp_path / "README.md"
    monkeypatch.setattr(update_badge, "COVERAGE_XML", report)
    monkeypatch.setattr(update_badge, "README", readme)
    report.write_text('<coverage line-rate="0.856"/>')
    readme.write_text("![Coverage](https://img.shields.io/badge/coverage-90%-brightgreen.svg)")
    assert update_badge.get_new_readme_content() == (
        "![Coverage](https://img.shields.io/badge/coverage-85.6%25-green.svg)"
    )

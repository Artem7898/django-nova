"""Reject incomplete pytest runs when all integration services are configured."""

import sys
from pathlib import Path
from xml.etree import ElementTree


def check_report(path: Path) -> None:
    report = ElementTree.parse(path)
    cases = report.findall(".//testcase")
    if not cases:
        raise SystemExit("No service test cases found")
    skipped = [case.attrib["name"] for case in cases if case.find("skipped") is not None]
    if skipped:
        raise SystemExit(f"Unexpected skips in the full service run: {', '.join(skipped)}")


if __name__ == "__main__":
    check_report(Path(sys.argv[1]))

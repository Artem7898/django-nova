"""Check the exact release artifacts before uploading them to the publishing job."""

import sys
import tomllib
from pathlib import Path

from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename
from packaging.version import Version
from twine.package import PackageFile


def check_release(tag: str, root: Path) -> None:
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    name = canonicalize_name(project["name"])
    version = project["version"]
    if tag != f"v{version}":
        raise SystemExit(f"Expected release tag v{version}")

    dist = root / "dist"
    wheel = list(dist.glob("*.whl"))
    sdist = list(dist.glob("*.tar.gz"))
    if len(wheel) != 1 or len(sdist) != 1 or len(list(dist.iterdir())) != 2:
        raise SystemExit("Expected exactly one wheel and one source archive")
    for path, parse in ((wheel[0], parse_wheel_filename), (sdist[0], parse_sdist_filename)):
        if parse(path.name)[:2] != (name, Version(version)):
            raise SystemExit(f"Incorrect release filename: {path.name}")
        metadata = PackageFile.from_filename(str(path), None).metadata
        if canonicalize_name(metadata["name"]) != name or metadata["version"] != version:
            raise SystemExit(f"Incorrect release metadata: {path.name}")


if __name__ == "__main__":
    check_release(sys.argv[1], Path.cwd())

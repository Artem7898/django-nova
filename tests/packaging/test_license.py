"""Check the artifacts that a user of the library receives."""

import tarfile
import zipfile
from pathlib import Path

from build import ProjectBuilder


def test_mit_license_ships_in_both_distributions(tmp_path):
    root = Path(__file__).resolve().parents[2]
    builder = ProjectBuilder(root)
    with tarfile.open(builder.build("sdist", tmp_path)) as archive:
        entries = [member for member in archive if member.name.endswith("/LICENSE")]
        assert len(entries) == 1
        license_text = archive.extractfile(entries[0]).read()
        assert b"Copyright (c) 2026 Artem Alimpiev" in license_text
        assert b"Permission is hereby granted, free of charge" in license_text
        assert license_text == (root / "LICENSE").read_bytes()
    with zipfile.ZipFile(builder.build("wheel", tmp_path)) as wheel:
        (entry,) = [
            path for path in wheel.namelist() if path.endswith(".dist-info/licenses/LICENSE")
        ]
        assert wheel.read(entry) == license_text

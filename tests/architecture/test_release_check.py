"""Protect against stale or mislabelled archives in the release artifact."""

import io
import tarfile
import zipfile

import pytest
from scripts.check_release import check_release


def test_release_tag_filename_and_embedded_versions_must_agree(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "django-nova"\nversion = "1.2.3"')
    dist = tmp_path / "dist"
    dist.mkdir()
    wheel = dist / "django_nova-1.2.3-py3-none-any.whl"
    sdist = dist / "django_nova-1.2.3.tar.gz"
    metadata = b"Metadata-Version: 2.1\nName: django-nova\nVersion: 1.2.3\n"

    def write_wheel(data):
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("django_nova-1.2.3.dist-info/METADATA", data)

    def write_sdist(data):
        with tarfile.open(sdist, "w:gz") as archive:
            archive.addfile(tarfile.TarInfo("django_nova-1.2.3/pyproject.toml"))
            info = tarfile.TarInfo("django_nova-1.2.3/PKG-INFO")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))

    write_wheel(metadata)
    write_sdist(metadata)
    check_release("v1.2.3", tmp_path)
    with pytest.raises(SystemExit, match="Expected release tag"):
        check_release("v1.2.4", tmp_path)
    for write in (write_wheel, write_sdist):
        write(metadata.replace(b"1.2.3", b"1.2.0"))
        with pytest.raises(SystemExit, match="Incorrect release metadata"):
            check_release("v1.2.3", tmp_path)
        write(metadata)
    wheel.rename(dist / "django_nova-1.2.0-py3-none-any.whl")
    with pytest.raises(SystemExit, match="Incorrect release filename"):
        check_release("v1.2.3", tmp_path)
    (dist / "stale.txt").touch()
    with pytest.raises(SystemExit, match="Expected exactly one"):
        check_release("v1.2.3", tmp_path)

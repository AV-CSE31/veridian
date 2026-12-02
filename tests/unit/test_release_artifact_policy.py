from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_sdist_excludes_protected_paths() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    excluded = set(pyproject["tool"]["hatch"]["build"]["exclude"])

    assert "/guides" in excluded
    assert "/docs" in excluded
    assert "/planning" in excluded
    assert "/research" in excluded
    assert "/.claude" in excluded


def test_package_artifact_checker_exists_for_release_workflow() -> None:
    assert (ROOT / "scripts" / "check_package_artifacts.py").exists()


@pytest.mark.parametrize(
    ("tag_version", "runtime_version", "wheel_version", "expected_message"),
    [
        ("0.5.0a1", "0.5.0a1", "0.5.0a1", ""),
        ("0.4.0", "0.5.0a1", "0.5.0a1", "release tag"),
        ("0.5.0a1", "0.4.0", "0.5.0a1", "source version"),
        ("0.5.0a1", "0.5.0a1", "0.4.0", "artifact metadata"),
    ],
)
def test_release_tag_source_and_package_metadata_must_match(
    tmp_path: Path,
    tag_version: str,
    runtime_version: str,
    wheel_version: str,
    expected_message: str,
) -> None:
    version = "0.5.0a1"
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "veridian-ai"\nversion = "{version}"\n', encoding="utf-8"
    )
    (tmp_path / "veridian").mkdir()
    (tmp_path / "veridian" / "__init__.py").write_text(
        f'__version__ = "{runtime_version}"\n', encoding="utf-8"
    )
    wheel = tmp_path / "veridian_ai.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"veridian_ai-{wheel_version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: veridian-ai\nVersion: {wheel_version}\n",
        )
    sdist = tmp_path / "veridian_ai.tar.gz"
    metadata = f"Metadata-Version: 2.1\nName: veridian-ai\nVersion: {version}\n".encode()
    with tarfile.open(sdist, "w:gz") as archive:
        member = tarfile.TarInfo(f"veridian_ai-{version}/PKG-INFO")
        member.size = len(metadata)
        archive.addfile(member, io.BytesIO(metadata))

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_package_artifacts.py"),
            "--release-tag",
            f"v{tag_version}",
            str(wheel),
            str(sdist),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == (1 if expected_message else 0), result.stdout + result.stderr
    assert expected_message in result.stderr

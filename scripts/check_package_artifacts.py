#!/usr/bin/env python3
"""Validate release archive contents and, for a release, version parity."""

from __future__ import annotations

import argparse
import ast
import sys
import tarfile
import tomllib
import zipfile
from collections.abc import Sequence
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

PROTECTED_PARTS = {".claude", "docs", "guides", "planning", "research"}
PROTECTED_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "ONBOARDING.md",
    "GEMINI.md",
    "ARCHITECTURE.md",
    "CODEBASE_HEALTH.md",
    "SESSION_HANDOFF.md",
}
_METADATA_LIMIT = 64 * 1024


def _release_identity(root: Path, tag: str) -> tuple[str, str]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    name, version = project["name"], project["version"]
    if not isinstance(name, str) or not isinstance(version, str):
        raise ValueError("invalid project name or source version")
    if tag != f"v{version}":
        raise ValueError(f"release tag {tag!r} must match v{version}")

    source = ast.parse((root / "veridian" / "__init__.py").read_text(encoding="utf-8"))
    assignments = [
        node.value
        for node in source.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        )
    ]
    if len(assignments) != 1 or ast.literal_eval(assignments[0]) != version:
        raise ValueError("Python source version must match pyproject.toml")
    return name, version


def _metadata_name(names: Sequence[str], *, wheel: bool) -> str:
    entries = []
    for name in names:
        parts = PurePosixPath(name).parts
        if len(parts) != 2:
            continue
        if (
            wheel
            and parts[0].endswith(".dist-info")
            and parts[1] == "METADATA"
            or not wheel
            and parts[1] == "PKG-INFO"
        ):
            entries.append(name)
    if len(entries) != 1:
        raise ValueError("archive must contain exactly one root artifact metadata file")
    return entries[0]


def _archive_contents(path: Path, *, check_metadata: bool) -> tuple[list[str], bytes]:
    if path.suffix in {".whl", ".zip"}:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if not check_metadata:
                return names, b""
            member = _metadata_name(names, wheel=path.suffix == ".whl")
            with archive.open(member) as stream:
                return names, stream.read(_METADATA_LIMIT + 1)
    if path.suffixes[-2:] == [".tar", ".gz"] or path.suffix == ".tgz":
        with tarfile.open(path) as archive:
            names = archive.getnames()
            if not check_metadata:
                return names, b""
            member = archive.getmember(_metadata_name(names, wheel=False))
            if not member.isfile():
                raise ValueError("source artifact metadata must be a regular file")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("cannot read source artifact metadata")
            with stream:
                return names, stream.read(_METADATA_LIMIT + 1)
    raise ValueError(f"unsupported package archive format: {path.name}")


def _artifact_identity(metadata: bytes) -> tuple[str, str]:
    if len(metadata) > _METADATA_LIMIT:
        raise ValueError("artifact metadata exceeds size limit")
    fields = BytesParser(policy=policy.default).parsebytes(metadata, headersonly=True)
    names, versions = fields.get_all("Name", []), fields.get_all("Version", [])
    if len(names) != 1 or len(versions) != 1:
        raise ValueError("artifact metadata requires exactly one name and version")
    return str(names[0]), str(versions[0])


def _is_protected(name: str) -> bool:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return any(part in PROTECTED_PARTS or part in PROTECTED_FILES for part in parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--release-tag", help="check the GitHub release tag against source and archives"
    )
    parser.add_argument("archives", nargs="+")
    args = parser.parse_args()

    violations: list[str] = []
    try:
        expected = (
            _release_identity(Path.cwd(), args.release_tag)
            if args.release_tag is not None
            else None
        )
        for raw in args.archives:
            path = Path(raw)
            names, metadata = _archive_contents(path, check_metadata=expected is not None)
            violations.extend(f"{path}: {name}" for name in names if _is_protected(name))
            if expected is not None and _artifact_identity(metadata) != expected:
                raise ValueError(
                    f"{path.name}: artifact metadata does not match {expected[0]} {expected[1]}"
                )
    except (
        OSError,
        SyntaxError,
        ValueError,
        KeyError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as exc:
        print(f"Release check failed: {exc}", file=sys.stderr)
        return 1

    if violations:
        print("Protected paths found in release artifacts:")
        for item in violations:
            print(f" - {item}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

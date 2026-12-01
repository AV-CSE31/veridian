"""Repository diff guard for coding-agent completion gates."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from veridian.core.exceptions import VeridianConfigError
from veridian.core.report import stable_hash
from veridian.core.task import Task, TaskResult
from veridian.verify.base import BaseVerifier, VerificationResult

DEFAULT_PROTECTED_PATHS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*/.env",
    "*/.env.*",
    "*.pem",
    "*.key",
    ".claude/*",
    "docs/*",
    "planning/*",
    "research/*",
)

DEFAULT_SECRET_PATTERNS: tuple[str, ...] = (
    r"AKIA[0-9A-Z]{16}",
    r"(?i)\b(api[_-]?key|secret|token|password)\s*=\s*['\"]?[^'\"\s]+",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\bsk-[A-Za-z0-9_-]{16,}\b",
)

DEFAULT_IGNORED_PATHS: tuple[str, ...] = (
    ".coverage",
    ".pytest_cache/*",
    "__pycache__/*",
    "*/__pycache__/*",
    "*.pyc",
)


@dataclass(frozen=True)
class _Change:
    path: str
    layer: str
    deleted: bool = False


class RepoGuardVerifier(BaseVerifier):
    """Validate changed files before an agent claim is accepted."""

    id: ClassVar[str] = "repo_guard"
    description: ClassVar[str] = (
        "Verify git changes stay inside allowed paths, avoid protected paths, "
        "and do not introduce obvious secrets."
    )

    def __init__(
        self,
        repo_root: str = ".",
        allowed_paths: list[str] | None = None,
        protected_paths: list[str] | None = None,
        ignored_paths: list[str] | None = None,
        secret_patterns: list[str] | None = None,
        require_changes: bool = False,
        max_scan_bytes: int = 1_000_000,
        base_ref: str | None = None,
    ) -> None:
        root = Path(repo_root).resolve()
        if not root.exists() or not root.is_dir():
            raise VeridianConfigError(f"RepoGuardVerifier: repo_root does not exist: {repo_root}")
        if max_scan_bytes <= 0:
            raise VeridianConfigError("RepoGuardVerifier: max_scan_bytes must be > 0")
        self.repo_root = root
        self.allowed_paths = allowed_paths or []
        self.protected_paths = protected_paths or list(DEFAULT_PROTECTED_PATHS)
        self.ignored_paths = ignored_paths or list(DEFAULT_IGNORED_PATHS)
        self.secret_patterns = [
            re.compile(pattern) for pattern in (secret_patterns or list(DEFAULT_SECRET_PATTERNS))
        ]
        self.require_changes = require_changes
        self.max_scan_bytes = max_scan_bytes
        self.base_ref = base_ref

    def verify(self, task: Task, result: TaskResult) -> VerificationResult:
        try:
            head, base, changes = self._changes()
        except (OSError, UnicodeError, subprocess.TimeoutExpired, VeridianConfigError) as exc:
            return VerificationResult(passed=False, error=f"Repo guard failed: {exc}")

        changes = [
            change
            for change in changes
            if self._matches(change.path, self.protected_paths)
            or not self._matches(change.path, self.ignored_paths)
        ]
        changed = sorted({change.path for change in changes})
        base_evidence: dict[str, object] = {
            "changed_files": changed,
            "base_commit": base,
            "head_commit": head,
        }
        if self.require_changes and not changed:
            return VerificationResult(
                passed=False,
                error="Repo guard failed: no changed files detected.",
                evidence=base_evidence,
            )

        protected = [path for path in changed if self._matches(path, self.protected_paths)]
        if protected:
            return VerificationResult(
                passed=False,
                error=f"Repo guard failed: protected path changed: {protected[0]}",
                evidence={**base_evidence, "protected_paths": protected},
            )

        outside_allowed = [
            path
            for path in changed
            if self.allowed_paths and not self._matches(path, self.allowed_paths)
        ]
        if outside_allowed:
            return VerificationResult(
                passed=False,
                error=f"Repo guard failed: changed file outside allowed paths: {outside_allowed[0]}",
                evidence={**base_evidence, "outside_allowed": outside_allowed},
            )

        try:
            entries, secret_hits = self._scan_changes(changes, head)
        except (OSError, UnicodeError, subprocess.TimeoutExpired, VeridianConfigError) as exc:
            return VerificationResult(
                passed=False, error=f"Repo guard failed: {exc}", evidence=base_evidence
            )
        base_evidence["repo_state_digest"] = f"sha256:{stable_hash(entries)}"
        if secret_hits:
            first = secret_hits[0]
            return VerificationResult(
                passed=False,
                error=f"Repo guard failed: possible secret introduced in {first['path']}",
                evidence={**base_evidence, "secret_hits": secret_hits},
            )

        return VerificationResult(
            passed=True,
            evidence={
                **base_evidence,
                "allowed_paths": self.allowed_paths,
                "protected_paths": self.protected_paths,
                "ignored_paths": self.ignored_paths,
            },
        )

    def _git(self, *args: str, missing_ok: bool = False) -> bytes:
        result = subprocess.run(
            ["git", "-C", str(self.repo_root), *args],
            check=False,
            capture_output=True,
            timeout=15,
        )
        if result.returncode == 1 and missing_ok:
            return b""
        if result.returncode != 0:
            raise VeridianConfigError(f"git {args[0]} failed with exit code {result.returncode}")
        return result.stdout

    def _resolve_commit(self, ref: str, *, missing_ok: bool = False) -> str | None:
        output = self._git(
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{ref}^{{commit}}",
            missing_ok=missing_ok,
        )
        return output.decode("ascii").strip() or None

    def _changes(self) -> tuple[str | None, str | None, list[_Change]]:
        if self._git("rev-parse", "--show-prefix").strip():
            raise VeridianConfigError("repo_root must be the repository worktree root")
        head = self._resolve_commit("HEAD", missing_ok=True)
        if self.base_ref is not None:
            base = self._resolve_commit(self.base_ref)
            if head is None:
                raise VeridianConfigError("base_ref requires a checked-out commit")
        else:
            base = self._resolve_commit("refs/remotes/origin/main", missing_ok=True) or head
        entries: list[_Change] = []
        if base is not None and head is not None and base != head:
            entries.extend(self._diff("commit", base, head))
        index_refs = ("--cached", head) if head else ("--cached",)
        entries.extend(self._diff("index", *index_refs))
        entries.extend(self._diff("worktree"))
        untracked = self._git("ls-files", "-z", "--others", "--exclude-standard")
        entries.extend(_Change(self._path(field), "worktree") for field in self._fields(untracked))
        return head, base, entries

    def _diff(self, layer: str, *refs: str) -> list[_Change]:
        output = self._git(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-status",
            "-z",
            *refs,
            "--",
        )
        fields = self._fields(output)
        if len(fields) % 2:
            raise VeridianConfigError("Git returned an incomplete change record")
        entries = []
        for status, path in zip(fields[::2], fields[1::2], strict=True):
            if status not in {b"A", b"D", b"M", b"T"}:
                raise VeridianConfigError("Git returned an unmerged or unsupported change")
            entries.append(_Change(self._path(path), layer, deleted=status == b"D"))
        return entries

    @staticmethod
    def _fields(output: bytes) -> list[bytes]:
        if not output:
            return []
        if not output.endswith(b"\0"):
            raise VeridianConfigError("Git returned a change list without its NUL terminator")
        return output[:-1].split(b"\0")

    @staticmethod
    def _path(raw: bytes) -> str:
        try:
            relative = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VeridianConfigError("Git returned a path that is not UTF-8") from exc
        path = Path(relative)
        if (
            path.drive
            or "\\" in relative
            or any(part in {"", ".", ".."} for part in relative.split("/"))
        ):
            raise VeridianConfigError("Git returned a path outside the repository")
        return relative

    @staticmethod
    def _matches(path: str, patterns: list[str]) -> bool:
        return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)

    def _scan_changes(
        self, changes: list[_Change], head: str | None
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        entries: list[dict[str, str]] = []
        hits: list[dict[str, str]] = []
        for change in sorted(set(changes), key=lambda item: (item.path, item.layer, item.deleted)):
            data = b"" if change.deleted else self._content(change, head)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise VeridianConfigError(f"{change.path!r} is not UTF-8") from exc
            entries.append(
                {
                    "path": change.path,
                    "layer": change.layer,
                    "kind": "deleted" if change.deleted else "content",
                    "content_hash": hashlib.sha256(data).hexdigest(),
                }
            )
            for pattern in self.secret_patterns:
                if pattern.search(text):
                    hits.append(
                        {"path": change.path, "layer": change.layer, "pattern": pattern.pattern}
                    )
                    break
        return entries, hits

    def _content(self, change: _Change, head: str | None) -> bytes:
        if change.layer == "worktree":
            path = self.repo_root / change.path
            if not path.parent.resolve().is_relative_to(self.repo_root):
                raise VeridianConfigError(f"path escapes the worktree: {change.path!r}")
            if path.is_symlink():
                data = os.fsencode(os.readlink(path))
            elif path.is_file():
                with path.open("rb") as handle:
                    data = handle.read(self.max_scan_bytes + 1)
            else:
                raise VeridianConfigError(f"cannot read worktree file: {change.path!r}")
        else:
            ref = ":0" if change.layer == "index" else head
            object_id = (
                self._git("rev-parse", "--verify", "--end-of-options", f"{ref}:{change.path}")
                .decode("ascii")
                .strip()
            )
            size = self._git("cat-file", "-s", object_id).strip()
            if not size.isdigit() or int(size) > self.max_scan_bytes:
                raise VeridianConfigError(f"{change.path!r} exceeds the scan limit")
            data = self._git("cat-file", "blob", object_id)
        if len(data) > self.max_scan_bytes:
            raise VeridianConfigError(f"{change.path!r} exceeds the scan limit")
        return data

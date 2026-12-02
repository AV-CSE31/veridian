from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

from veridian.core.task import Task, TaskResult
from veridian.verify.base import VerificationResult
from veridian.verify.builtin.repo_guard import RepoGuardVerifier


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "Repo Guard Test")
    _git(tmp_path, "config", "user.email", "repo-guard@example.test")
    _git(tmp_path, "commit", "--allow-empty", "-qm", "baseline")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def _verify(
    path: Path,
    *,
    base_ref: str | None = None,
    require_changes: bool = False,
    max_scan_bytes: int = 1_000_000,
) -> VerificationResult:
    verifier = RepoGuardVerifier(
        repo_root=str(path),
        base_ref=base_ref,
        require_changes=require_changes,
        max_scan_bytes=max_scan_bytes,
    )
    return verifier.verify(Task(title="check changes"), TaskResult(raw_output="done"))


def test_guard_reports_benign_committed_changes_from_explicit_base(repository: Path) -> None:
    baseline = _git(repository, "rev-parse", "HEAD")
    (repository / "review notes.txt").write_text("notes", encoding="utf-8")
    _git(repository, "add", "--", "review notes.txt")
    _git(repository, "commit", "-qm", "add review notes")

    result = _verify(repository, base_ref=baseline, require_changes=True)

    assert result.passed, result.error
    assert result.evidence["changed_files"] == ["review notes.txt"]


def test_guard_digest_covers_separate_index_and_worktree_contents(repository: Path) -> None:
    note = repository / "review notes.txt"
    note.write_text("first draft", encoding="utf-8")
    _git(repository, "add", "--", note.name)
    note.write_text("worktree draft", encoding="utf-8")

    before = _verify(repository)
    _git(repository, "add", "--", note.name)
    after = _verify(repository)

    assert before.passed and after.passed
    assert before.evidence["repo_state_digest"] != after.evidence["repo_state_digest"]


@pytest.mark.parametrize(
    ("payload", "error"),
    [(b"a" * 17, "scan limit"), (b"\xff", "UTF-8")],
    ids=("oversized", "undecodable"),
)
def test_guard_rejects_content_outside_its_scan_contract(
    repository: Path, payload: bytes, error: str
) -> None:
    (repository / "input.txt").write_bytes(payload)

    result = _verify(repository, max_scan_bytes=16)

    assert not result.passed
    assert result.error and error in result.error


@pytest.mark.parametrize("relative_path", ["docs/review notes.txt", "service/.env"])
def test_guard_enforces_default_protected_paths(repository: Path, relative_path: str) -> None:
    entry = repository / relative_path
    entry.parent.mkdir()
    entry.write_text("# test fixture", encoding="utf-8")

    result = _verify(repository)

    assert not result.passed
    assert result.evidence["protected_paths"] == [relative_path]


def test_guard_requires_a_trusted_baseline_for_existing_history(repository: Path) -> None:
    _git(repository, "update-ref", "-d", "refs/remotes/origin/main")

    result = _verify(repository)

    assert not result.passed
    assert result.error and "trusted base commit" in result.error


def test_guard_scopes_an_unborn_checkout_to_index_and_worktree(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    note = tmp_path / "note.txt"
    note.write_text("first notes", encoding="utf-8")
    _git(tmp_path, "add", "--", note.name)

    result = _verify(tmp_path, require_changes=True)

    assert result.passed, result.error
    assert result.evidence["checked_layers"] == ["index", "worktree"]
    assert result.evidence["head_commit"] is None
    assert result.evidence["base_commit"] is None


@pytest.mark.parametrize("committed", [False, True], ids=["index", "commit"])
def test_guard_digest_covers_git_file_modes(repository: Path, committed: bool) -> None:
    _git(repository, "config", "core.fileMode", "false")
    script = repository / "sample.txt"
    script.write_text("fixture content", encoding="utf-8")
    _git(repository, "add", "--", script.name)
    if committed:
        _git(repository, "commit", "-qm", "add fixture")
    before = _verify(repository)

    _git(repository, "update-index", "--chmod=+x", "--", script.name)
    if committed:
        _git(repository, "commit", "-qm", "mark fixture executable")
    after = _verify(repository)

    assert before.passed and after.passed
    assert before.evidence["changed_files"] == after.evidence["changed_files"] == [script.name]
    assert before.evidence["repo_state_digest"] != after.evidence["repo_state_digest"]


def test_guard_digest_covers_worktree_file_mode(repository: Path) -> None:
    note = repository / "worktree note.txt"
    note.write_text("fixture content", encoding="utf-8")
    original_mode = stat.S_IMODE(note.stat().st_mode)
    before = _verify(repository)

    try:
        note.chmod(original_mode & ~stat.S_IWUSR)
        after = _verify(repository)
    finally:
        note.chmod(original_mode)

    assert before.passed and after.passed
    assert before.evidence["changed_files"] == after.evidence["changed_files"] == [note.name]
    assert before.evidence["repo_state_digest"] != after.evidence["repo_state_digest"]

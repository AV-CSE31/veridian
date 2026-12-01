from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from veridian import opa
from veridian.assurance import AssuranceVerificationError
from veridian.cli import main


def _local_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> Path:
    script = tmp_path / "simulated_opa.py"
    script.write_text(source, encoding="utf-8")
    real_process = subprocess.Popen

    def start_process(command: list[str], *args, **kwargs):
        assert Path(command[0]).resolve() == Path(sys.executable).resolve()
        return real_process([sys.executable, str(script)], *args, **kwargs)

    monkeypatch.setattr(opa.subprocess, "Popen", start_process)
    return Path(sys.executable)


@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_opa_terminates_at_either_output_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    emitted = tmp_path / "completed"
    runner = _local_runner(
        tmp_path,
        monkeypatch,
        f"import sys, time\nfrom pathlib import Path\n"
        f"stream = sys.{channel}.buffer\nstream.write(b'x' * 1025)\nstream.flush()\n"
        f"time.sleep(0.4)\nPath({str(emitted)!r}).touch()\n"
        + ("print('{\"builtins\": []}')\n" if channel == "stderr" else ""),
    )
    monkeypatch.setattr(opa, "_MAX_DOCUMENT_BYTES", 1024)

    with pytest.raises(AssuranceVerificationError, match=f"{channel} exceeds its byte limit"):
        opa.OpaContract(runner, b"package agentropy.contract")
    assert not emitted.exists()


def test_opa_rejects_a_runner_that_exceeds_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _local_runner(
        tmp_path, monkeypatch, "import time\ntime.sleep(0.5)\nprint('{\"builtins\": []}')\n"
    )
    monkeypatch.setattr(opa, "_PROCESS_TIMEOUT_SECONDS", 0.1, raising=False)

    with pytest.raises(AssuranceVerificationError, match="timed out"):
        opa.OpaContract(runner, b"package agentropy.contract")


def test_verify_outcome_rejects_an_oversized_document_before_launching_opa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started = tmp_path / "started"
    runner = _local_runner(
        tmp_path, monkeypatch, f"from pathlib import Path\nPath({str(started)!r}).touch()\n"
    )
    document = tmp_path / "oversize.rego"
    document.write_bytes(b" " * 1025)
    monkeypatch.setattr(opa, "_MAX_DOCUMENT_BYTES", 1024)
    real_open = Path.open
    read_sizes: list[int] = []

    def track_open(path: Path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        if path == document:
            read = handle.read

            def track_read(size: int = -1):
                read_sizes.append(size)
                return read(size)

            handle.read = track_read
        return handle

    monkeypatch.setattr(Path, "open", track_open)

    flags = ["--policy", "--action", "--state", "--permit", "--receipt", "--result", "--keys"]
    arguments = ["verify-outcome", "--opa", str(runner), "--audience", "synthetic"]
    arguments.extend(word for flag in flags for word in (flag, str(document)))
    assert main(arguments) == 2
    assert "document exceeds its byte limit" in json.loads(capsys.readouterr().out)["error"]
    assert not started.exists()
    assert read_sizes and all(0 <= size <= 1025 for size in read_sizes)

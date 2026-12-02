"""Check the permit model and ensure TLC catches each safety regression."""

from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

_MODEL = Path(__file__).with_name("PermitExecution.tla")
_MUTANTS = {
    "recheck-recovery": "Invariant RecoveryNeverReadsFreshness is violated",
    "accept-stale-time": "Invariant FreshAndUnrevokedAtRedemption is violated",
    "forget-unseen-revoke": "Invariant FreshAndUnrevokedAtRedemption is violated",
    "allow-expired-dispatch": "Invariant DispatchEnforcesDeadline is violated",
    "freeze-provisional-receipt": "Temporal properties were violated",
}


def _run(tlc: Path, mutation: str, work: Path) -> subprocess.CompletedProcess[str]:
    config = work / "PermitExecution.cfg"
    (work / _MODEL.name).write_bytes(_MODEL.read_bytes())
    source = _MODEL.with_suffix(".cfg").read_text(encoding="utf-8")
    config.write_text(
        source.replace('Mutation = "none"', f'Mutation = "{mutation}"'), encoding="utf-8"
    )
    return subprocess.run(
        [
            "java",
            "-cp",
            str(tlc),
            "tlc2.TLC",
            "-workers",
            "1",
            "-deadlock",
            "-metadir",
            f"states-{mutation}",
            "-config",
            config.name,
            _MODEL.stem,
        ],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tlc", required=True, type=Path, help="verified tla2tools.jar")
    args = parser.parse_args()
    tlc = args.tlc.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="permit-model-") as directory:
        work = Path(directory)
        baseline = _run(tlc, "none", work)
        if baseline.returncode != 0 or "No error has been found" not in baseline.stdout:
            raise SystemExit(baseline.stdout + baseline.stderr)
        print("Baseline passed:")
        for line in baseline.stdout.splitlines():
            if "states generated" in line or "No error has been found" in line:
                print(line)
        for mutation, violation in _MUTANTS.items():
            mutant = _run(tlc, mutation, work)
            if mutant.returncode == 0 or violation not in mutant.stdout:
                raise SystemExit(mutant.stdout + mutant.stderr)
            print(f"{mutation}: {violation}")


if __name__ == "__main__":
    main()

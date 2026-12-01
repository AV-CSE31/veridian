"""Run the preregistered synthetic contract checks against real policy engines."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import shutil
import subprocess
import tempfile
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

HERE = Path(__file__).resolve().parent
REGO = HERE / "comparison.rego"
TOOLS = ("opa", "cedar", "agent-governance-toolkit")
EXTENSION = "veridian-opa"


def run_json(command: list[str], input_value: Any) -> Any:
    completed = subprocess.run(
        command,
        input=json.dumps(input_value),
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=30,
    )
    if completed.returncode:
        raise RuntimeError(f"{Path(command[0]).name}: {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def opa_value(executable: str, data: dict[str, Any], field: str) -> Any:
    result = run_json(
        [
            executable,
            "eval",
            "--format",
            "json",
            "--fail",
            "--strict-builtin-errors",
            "--data",
            str(REGO),
            "--stdin-input",
            f"data.agentropy_comparison.{field}",
        ],
        data,
    )
    return result["result"][0]["expressions"][0]["value"]


def opa_report(executable: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    tool_version = (
        subprocess.run(
            [executable, "version"], check=True, text=True, capture_output=True, timeout=30
        )
        .stdout.splitlines()[0]
        .removeprefix("Version: ")
    )
    cases_report = {}
    for case in cases:
        value = opa_value(executable, case, "verdict")
        cases_report[case["id"]] = {"classification": "native", "verdict": value}
    return {"version": tool_version, "cases": cases_report}


async def agt_report(executable: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    from agent_control_specification import AgentControl, InterventionPoint

    policy_id = "verification_contract"
    manifest = {
        "agent_control_specification_version": "0.3.1-beta",
        "policies": {
            policy_id: {
                "type": "rego",
                "bundle": "./policy",
                "query": "data.agentropy_comparison.acs_verdict",
            }
        },
        "tools": {"verify_contract": {"type": "Tool", "id": "verify_contract"}},
        "intervention_points": {
            "pre_tool_call": {
                "policy": {"id": policy_id},
                "policy_target": "$.tool_call.args",
                "policy_target_kind": "tool_args",
                "tool_name_from": "$.tool_call.name",
            },
            "post_tool_call": {
                "policy": {"id": policy_id},
                "policy_target": "$.tool_result",
                "policy_target_kind": "tool_result",
                "tool_name_from": "$.tool_call.name",
            },
        },
    }

    opa_path = shutil.which(executable)
    if opa_path is None:
        raise ValueError(f"OPA executable not found: {executable}")
    os.environ["ACS_OPA_PATH"] = str(Path(opa_path).resolve())

    with tempfile.TemporaryDirectory(prefix="agentropy-policy-") as run_dir:
        directory = Path(run_dir)
        policy_dir = directory / "policy"
        policy_dir.mkdir()
        shutil.copyfile(REGO, policy_dir / REGO.name)
        manifest_file = directory / "manifest.json"
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        control = AgentControl.from_path(str(manifest_file))
        cases_report = {}
        outcome_checks = {
            "payment.settlement",
            "deployment.artifact_observed",
            "coding.test_evidence",
            "coding.delivery_result",
        }
        for case in cases:
            snapshot = {"tool_call": {"name": "verify_contract", "args": {"id": case["id"]}}}
            if case["id"] in outcome_checks:
                point = InterventionPoint.POST_TOOL_CALL
                snapshot["tool_result"] = case
            else:
                point = InterventionPoint.PRE_TOOL_CALL
                snapshot["tool_call"]["args"] = case
            reply = await control.evaluate_intervention_point(point, snapshot)
            verdict = reply.verdict
            if verdict.reason not in {"contract_evaluated", "contract_hold"}:
                raise RuntimeError(f"AGT failed to evaluate {case['id']}: {verdict.reason}")
            cases_report[case["id"]] = {
                "classification": "native",
                "verdict": "hold"
                if verdict.decision.value == "escalate"
                else verdict.decision.value,
                "engine_decision": verdict.decision.value,
                "intervention_point": point.value,
            }
    return {"version": version("agent-control-specification"), "cases": cases_report}


def veridian_report(executable: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    from veridian import __version__
    from veridian.assurance import (
        ActionSemanticsV1,
        AuthorizationEnvelope,
        EvidenceRef,
        EvidenceTrust,
        encode_profile_v1,
        sha256_digest,
    )
    from veridian.opa import OpaContract, OpaEvidence

    opa_path = shutil.which(executable)
    if opa_path is None:
        raise ValueError(f"OPA executable not found: {executable}")
    policy = REGO.read_bytes().replace(
        b"package agentropy_comparison", b"package agentropy.contract", 1
    )
    policy += b"""
pre := result if {
    fixture := {
        "id": input.action.action_type,
        "action": input.action.parameters,
        "state": input.state,
        "evidence": input.evidence.ev_agentropy_comparison.payload,
    }
    result := verdict with input as fixture
}
"""
    contract = OpaContract(Path(opa_path), policy)
    start = "2026-08-19T10:00:00Z"
    end = "2026-08-19T10:01:00Z"
    cases_report = {}
    for case in cases:
        action = ActionSemanticsV1(case["id"], "synthetic-comparison", case["action"])
        state = case["state"]
        authorization = AuthorizationEnvelope(
            semantic_kind="action",
            semantic_digest=action.digest,
            principal_id="synthetic-requester",
            delegation_chain=(),
            audience="synthetic-executor",
            purpose="policy-engine-comparison",
            nonce="comparison-0123456789abcdef",
            not_before=start,
            expires_at=end,
            state_digest=sha256_digest(encode_profile_v1(state)),
            policy_digest=contract.digest,
        )
        evidence_payload = encode_profile_v1(case["evidence"])
        reference = EvidenceRef(
            evidence_id="ev_agentropy_comparison",
            schema_id="synthetic-comparison.v1",
            media_type="application/json",
            producer_id="local-synthetic-fixture",
            observed_at=start,
            valid_until=end,
            trust=EvidenceTrust.ATTESTED,
            tenant_id="comparison-tenant",
            purpose=authorization.purpose,
            access_class="synthetic",
            retention_class="synthetic",
            commitment_scheme="sha256",
            commitment=sha256_digest(evidence_payload),
        )
        evidence = OpaEvidence(reference, evidence_payload)
        result = contract.decide(action, authorization, state, (evidence,), captured_at=start)
        cases_report[case["id"]] = {"verdict": result.decision.disposition.value}
    return {"version": __version__, "cases": cases_report}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opa", default="opa", help="Path to an OPA 1.x executable.")
    parser.add_argument(
        "--cedar-package", help="Path to the installed Cedar WASM package directory."
    )
    parser.add_argument("--node", default="node", help="Path to Node.js.")
    parser.add_argument("--engine", choices=("all", *TOOLS), default="all")
    parser.add_argument(
        "--with-extension", action="store_true", help="Also run Veridian's OPA contract."
    )
    parser.add_argument(
        "--repetitions", type=int, default=1, help="Time this many 12-fixture batches per path."
    )
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    fixture = json.loads((HERE / "scenarios.json").read_text(encoding="utf-8-sig"))
    cases = [
        {field: case[field] for field in ("id", "action", "state", "evidence")}
        for case in fixture["cases"]
    ]
    evaluators = {}
    if args.engine in {"all", "opa"}:
        evaluators["opa"] = lambda: opa_report(args.opa, cases)
    if args.engine in {"all", "cedar"}:
        cedar = [args.node, str(HERE / "cedar.mjs")]
        if args.cedar_package:
            cedar.append(args.cedar_package)
        evaluators["cedar"] = lambda: run_json(cedar, cases)
    if args.engine in {"all", "agent-governance-toolkit"}:
        evaluators["agent-governance-toolkit"] = lambda: asyncio.run(agt_report(args.opa, cases))
    if args.with_extension:
        evaluators[EXTENSION] = lambda: veridian_report(args.opa, cases)

    reports = {}
    mismatches = []
    timings: dict[str, list[float]] = {engine: [] for engine in evaluators}
    engines = list(evaluators)
    for repetition in range(args.repetitions):
        offset = repetition % len(engines)
        for engine in engines[offset:] + engines[:offset]:
            started = perf_counter()
            report = evaluators[engine]()
            timings[engine].append(1_000 * (perf_counter() - started))
            reports[engine] = report
            for case in fixture["cases"]:
                verdict = report["cases"][case["id"]]["verdict"]
                if verdict != case["expected"]:
                    mismatches.append(
                        {
                            "engine": engine,
                            "case": case["id"],
                            "expected": case["expected"],
                            "actual": verdict,
                            "repetition": repetition + 1,
                        }
                    )
    output: dict[str, Any] = {"engines": reports, "mismatches": mismatches}
    if args.repetitions > 1:
        output["latency"] = {
            "unit": "milliseconds per full fixture batch",
            "cases_per_batch": len(cases),
            "repetitions": args.repetitions,
            "platform": platform.system(),
            "machine": platform.machine(),
            "engines": {
                engine: {
                    "median": round(median(samples), 3),
                    "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 3),
                }
                for engine, samples in timings.items()
            },
        }
    if all(tool in reports for tool in TOOLS):
        shared_missing = Counter(
            case["mechanism"]
            for case in fixture["cases"]
            if all(
                reports[tool]["cases"][case["id"]]["classification"] == "cannot_express"
                for tool in TOOLS
            )
        )
        minimum = fixture["decision_rule"]["standalone_minimum"]
        output["gate"] = {
            "shared_missing_by_mechanism": dict(shared_missing),
            "standalone_kernel_threshold_met": max(shared_missing.values(), default=0) >= minimum,
        }
    print(json.dumps(output, indent=2))
    return bool(mismatches)


if __name__ == "__main__":
    raise SystemExit(main())

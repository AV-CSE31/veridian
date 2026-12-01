"""Run the preregistered synthetic contract checks against real policy engines."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REGO = HERE / "comparison.rego"
TOOLS = ("opa", "cedar", "agent-governance-toolkit")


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opa", default="opa", help="Path to an OPA 1.x executable.")
    parser.add_argument(
        "--cedar-package", help="Path to the installed Cedar WASM package directory."
    )
    parser.add_argument("--node", default="node", help="Path to Node.js.")
    parser.add_argument("--engine", choices=("all", *TOOLS), default="all")
    args = parser.parse_args()
    fixture = json.loads((HERE / "scenarios.json").read_text(encoding="utf-8-sig"))
    cases = [
        {field: case[field] for field in ("id", "action", "state", "evidence")}
        for case in fixture["cases"]
    ]
    reports = {}
    if args.engine in {"all", "opa"}:
        reports["opa"] = opa_report(args.opa, cases)
    if args.engine in {"all", "cedar"}:
        cedar = [args.node, str(HERE / "cedar.mjs")]
        if args.cedar_package:
            cedar.append(args.cedar_package)
        reports["cedar"] = run_json(cedar, cases)
    if args.engine in {"all", "agent-governance-toolkit"}:
        reports["agent-governance-toolkit"] = asyncio.run(agt_report(args.opa, cases))

    mismatches = [
        {"engine": engine, "case": case["id"], "expected": case["expected"]}
        for engine, report in reports.items()
        for case in fixture["cases"]
        if report["cases"][case["id"]]["verdict"] != case["expected"]
    ]
    output: dict[str, Any] = {"engines": reports, "mismatches": mismatches}
    if len(reports) == len(TOOLS):
        shared_missing = Counter(
            case["mechanism"]
            for case in fixture["cases"]
            if all(
                report["cases"][case["id"]]["classification"] == "cannot_express"
                for report in reports.values()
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

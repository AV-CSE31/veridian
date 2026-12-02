"""Evaluate an approved local Rego contract over Veridian's exact bindings."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from hashlib import file_digest
from pathlib import Path
from typing import BinaryIO, cast

from veridian.assurance import (
    ActionSemanticsV1,
    AssuranceVerificationError,
    AuthorizationEnvelope,
    ClauseResultV1,
    ClauseSeverity,
    ClauseStatus,
    DecisionPayloadV1,
    Disposition,
    EvidenceRef,
    EvidenceTrust,
    VerificationKeyProvider,
    VerificationSnapshotV1,
    VerifierExecutionMode,
    VerifierManifestV1,
    decode_profile_v1,
    encode_profile_v1,
    sha256_digest,
)
from veridian.assurance._model import parse_utc_second
from veridian.effects import ExecutionPermitV1, verify_effect_receipt

_MAX_DOCUMENT_BYTES = 256 * 1024
_PROCESS_TIMEOUT_SECONDS = 10
_PURE_BUILTINS = frozenset(
    {
        "abs",
        "all",
        "any",
        "array.concat",
        "array.slice",
        "concat",
        "contains",
        "count",
        "endswith",
        "eq",
        "equal",
        "gt",
        "gte",
        "internal.member_2",
        "internal.member_3",
        "is_array",
        "is_boolean",
        "is_null",
        "is_number",
        "is_object",
        "is_set",
        "is_string",
        "lt",
        "lte",
        "max",
        "min",
        "minus",
        "mul",
        "neq",
        "object.get",
        "object.keys",
        "plus",
        "product",
        "rem",
        "sort",
        "startswith",
        "sum",
        "to_number",
        "type_name",
    }
)
_PRE_STATUS = {
    Disposition.ALLOW: ClauseStatus.SATISFIED,
    Disposition.DENY: ClauseStatus.VIOLATED,
    Disposition.HOLD: ClauseStatus.UNKNOWN,
}


class OutcomeVerdict(StrEnum):
    VERIFIED = "verified"
    VIOLATED = "violated"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class OpaEvidence:
    """A host-verified evidence reference and its exact canonical payload."""

    reference: EvidenceRef
    payload: bytes


@dataclass(frozen=True)
class OpaDecision:
    decision: DecisionPayloadV1
    snapshot: VerificationSnapshotV1


def _bounded(data: bytes) -> bytes:
    if len(data) > _MAX_DOCUMENT_BYTES:
        raise AssuranceVerificationError("OPA contract document exceeds its byte limit")
    return data


def _read_contract_document(path: Path) -> bytes:
    with path.open("rb") as stream:
        return _bounded(stream.read(_MAX_DOCUMENT_BYTES + 1))


def _read_process_output(process: subprocess.Popen[bytes], stream: BinaryIO, channel: str) -> bytes:
    output = stream.read(_MAX_DOCUMENT_BYTES + 1)
    if len(output) > _MAX_DOCUMENT_BYTES:
        process.kill()
        raise AssuranceVerificationError(f"OPA {channel} exceeds its byte limit")
    return output


def _write_process_input(stream: BinaryIO, data: bytes) -> None:
    with suppress(BrokenPipeError), stream:
        stream.write(data)


class OpaContract:
    """A host-approved Rego source and OPA binary with an offline capability set."""

    def __init__(self, executable: Path, policy: bytes) -> None:
        try:
            self._executable = executable.resolve(strict=True)
            with self._executable.open("rb") as handle:
                build_digest = "sha256:" + file_digest(handle, "sha256").hexdigest()
        except OSError as exc:
            raise AssuranceVerificationError("cannot read the trusted OPA executable") from exc
        self._policy = _bounded(policy)
        self._digest = sha256_digest(policy)
        try:
            capabilities = json.loads(self._run(["capabilities", "--current"]))
            capabilities["builtins"] = [
                builtin for builtin in capabilities["builtins"] if builtin["name"] in _PURE_BUILTINS
            ]
            capabilities["allow_net"] = []
            self._capabilities = json.dumps(capabilities, sort_keys=True).encode("utf-8")
        except (KeyError, TypeError, ValueError) as exc:
            raise AssuranceVerificationError("invalid OPA capabilities document") from exc
        self._manifest = VerifierManifestV1(
            verifier_id="agentropy.opa-contract",
            semantic_version="1.0.0",
            build_digest=build_digest,
            config={
                "policy_digest": self._digest,
                "capabilities_digest": sha256_digest(self._capabilities),
            },
            input_schema_digest=sha256_digest(b"agentropy.opa-input.v1"),
            output_schema_digest=sha256_digest(b"agentropy.opa-verdict.v1"),
            deterministic=True,
            execution_mode=VerifierExecutionMode.ISOLATED,
            required_capabilities=(),
            resource_limits={
                "input_bytes": _MAX_DOCUMENT_BYTES,
                "output_bytes_per_stream": _MAX_DOCUMENT_BYTES,
                "wall_seconds": _PROCESS_TIMEOUT_SECONDS,
            },
        )

    @property
    def digest(self) -> str:
        """Exact policy and contract digest for the trusted host's authorization."""
        return self._digest

    @property
    def manifest(self) -> VerifierManifestV1:
        return self._manifest

    def _run(self, arguments: list[str], *, input_data: bytes | None = None) -> bytes:
        if input_data is not None:
            _bounded(input_data)
        environment = {
            key: value for key, value in os.environ.items() if not key.upper().startswith("OPA_")
        }
        try:
            with (
                subprocess.Popen(
                    [str(self._executable), *arguments],
                    stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=environment,
                ) as process,
                ThreadPoolExecutor(max_workers=3) as io,
            ):
                # Drain both streams while the child reads stdin. A reader kills the process
                # when its own cap is reached, so neither output pipe can grow our buffer.
                stdout = io.submit(
                    _read_process_output, process, cast(BinaryIO, process.stdout), "stdout"
                )
                stderr = io.submit(
                    _read_process_output, process, cast(BinaryIO, process.stderr), "stderr"
                )
                writer = (
                    io.submit(_write_process_input, cast(BinaryIO, process.stdin), input_data)
                    if input_data is not None
                    else None
                )
                try:
                    returncode = process.wait(timeout=_PROCESS_TIMEOUT_SECONDS)
                finally:
                    if process.returncode is None:
                        process.kill()
                output = stdout.result()
                stderr.result()
                if writer is not None:
                    writer.result()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AssuranceVerificationError("OPA process is unavailable or timed out") from exc
        if returncode != 0:
            raise AssuranceVerificationError(f"OPA rejected the contract query (exit {returncode})")
        return output

    def _evaluate(self, rule: str, facts: Mapping[str, object]) -> str:
        facts_bytes = _bounded(encode_profile_v1(facts))
        try:
            with tempfile.TemporaryDirectory(prefix="agentropy-opa-") as directory:
                policy = Path(directory) / "contract.rego"
                policy.write_bytes(self._policy)
                capabilities = Path(directory) / "capabilities.json"
                capabilities.write_bytes(self._capabilities)
                output = self._run(
                    [
                        "eval",
                        "--fail",
                        "--strict-builtin-errors",
                        "--format",
                        "raw",
                        "--capabilities",
                        str(capabilities),
                        "--data",
                        str(policy),
                        "--stdin-input",
                        f"data.agentropy.contract.{rule}",
                    ],
                    input_data=facts_bytes,
                )
        except OSError as exc:
            raise AssuranceVerificationError("could not prepare the local OPA policy") from exc
        return output.decode("utf-8", errors="replace").strip()

    @staticmethod
    def _state(state: Mapping[str, object], expected_digest: str) -> Mapping[str, object]:
        payload = _bounded(encode_profile_v1(state))
        if sha256_digest(payload) != expected_digest:
            raise AssuranceVerificationError("trusted state does not match authorization")
        return decode_profile_v1(payload)

    def decide(
        self,
        action: ActionSemanticsV1,
        authorization: AuthorizationEnvelope,
        state: Mapping[str, object],
        evidence: tuple[OpaEvidence, ...],
        *,
        captured_at: str,
    ) -> OpaDecision:
        """Bind the exact input and derive a permit-ready decision from the precondition."""
        if (
            authorization.semantic_kind != "action"
            or authorization.semantic_digest != action.digest
            or authorization.policy_digest != self.digest
        ):
            raise AssuranceVerificationError(
                "authorization does not bind the OPA policy and action"
            )
        current_state = self._state(state, authorization.state_digest)
        captured = parse_utc_second(captured_at, "captured_at")
        if not (
            parse_utc_second(authorization.not_before, "not_before")
            <= captured
            < parse_utc_second(authorization.expires_at, "expires_at")
        ):
            raise AssuranceVerificationError(
                "verification snapshot is outside authorization validity"
            )

        refs = []
        observations: dict[str, object] = {}
        for item in sorted(evidence, key=lambda record: record.reference.evidence_id):
            reference = item.reference
            if (
                reference.evidence_id in observations
                or reference.trust is EvidenceTrust.UNVERIFIED
                or reference.purpose != authorization.purpose
                or reference.commitment_scheme != "sha256"
                or reference.commitment != sha256_digest(_bounded(item.payload))
                or parse_utc_second(reference.observed_at, "observed_at") > captured
                or (
                    reference.valid_until is not None
                    and parse_utc_second(reference.valid_until, "valid_until") <= captured
                )
            ):
                raise AssuranceVerificationError(
                    "evidence is untrusted, stale, duplicated or unbound"
                )
            refs.append(reference.digest)
            observations[reference.evidence_id] = {
                "reference": decode_profile_v1(reference.to_bytes()),
                "payload": decode_profile_v1(item.payload),
            }

        manifests = (self.manifest.digest,)
        snapshot = VerificationSnapshotV1(
            authorization_envelope_digest=authorization.digest,
            state_digest=authorization.state_digest,
            evidence_ref_digests=tuple(refs),
            verifier_manifest_digests=manifests,
            captured_at=captured_at,
        )
        raw = self._evaluate(
            "pre",
            {
                "action": decode_profile_v1(action.to_bytes()),
                "state": current_state,
                "evidence": observations,
            },
        )
        try:
            verdict = Disposition(raw)
        except ValueError as exc:
            raise AssuranceVerificationError(
                "OPA returned an invalid precondition verdict"
            ) from exc
        decision = DecisionPayloadV1.decide(
            authorization_envelope_digest=authorization.digest,
            contract_digest=self.digest,
            snapshot_digest=snapshot.digest,
            clause_results=(
                ClauseResultV1(
                    clause_id="opa-precondition",
                    severity=ClauseSeverity.HARD,
                    status=_PRE_STATUS[verdict],
                    reason_code=f"OPA_{verdict.name}",
                    verifier_manifest_digest=self.manifest.digest,
                    evidence_ids=tuple(observations),
                    details={},
                ),
            ),
            policy_digests=(self.digest,),
            verifier_manifest_digests=manifests,
        )
        return OpaDecision(decision, snapshot)

    def verify_outcome(
        self,
        action: ActionSemanticsV1,
        permit: ExecutionPermitV1,
        signed_receipt: bytes,
        receipt_keys: VerificationKeyProvider,
        state: Mapping[str, object],
        result: bytes,
    ) -> OutcomeVerdict:
        """Verify a signed observation and evaluate the original postcondition."""
        receipt = verify_effect_receipt(_bounded(signed_receipt), keys=receipt_keys).receipt
        if (
            permit.contract_digest != self.digest
            or permit.policy_digest != self.digest
            or permit.semantic_digest != action.digest
            or receipt.semantic_digest != action.digest
            or receipt.permit_digest != permit.digest
            or receipt.authorization_envelope_digest != permit.authorization_envelope_digest
        ):
            raise AssuranceVerificationError(
                "effect receipt does not bind the original action and contract"
            )
        if not receipt.receipt_type.is_terminal:
            return OutcomeVerdict.UNRESOLVED
        if receipt.result_digest != sha256_digest(_bounded(result)):
            raise AssuranceVerificationError("effect receipt does not bind the observed result")
        raw = self._evaluate(
            "post",
            {
                "action": decode_profile_v1(action.to_bytes()),
                "state": self._state(state, permit.state_digest),
                "receipt": decode_profile_v1(receipt.to_bytes()),
                "result": decode_profile_v1(result),
            },
        )
        try:
            return OutcomeVerdict(raw)
        except ValueError as exc:
            raise AssuranceVerificationError(
                "OPA returned an invalid postcondition verdict"
            ) from exc

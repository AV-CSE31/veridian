"""Normative checks for the adopted permit protocol."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from veridian.assurance import (
    ActionSemanticsV1,
    AssuranceValidationError,
    AuthorizationEnvelope,
    ClauseResultV1,
    ClauseSeverity,
    ClauseStatus,
    DecisionPayloadV1,
    VerificationSnapshotV1,
    aggregate_disposition,
    decode_profile_v1,
)
from veridian.effects import EffectReceiptV1, ExecutionPermitV1

_VECTORS = json.loads(
    (Path(__file__).resolve().parents[2] / "spec" / "permit" / "vectors.json").read_text(
        encoding="utf-8"
    )
)
_WIRE_TYPES = {
    "action": ActionSemanticsV1,
    "authorization": AuthorizationEnvelope,
    "decision": DecisionPayloadV1,
    "snapshot": VerificationSnapshotV1,
    "permit": ExecutionPermitV1,
    "receipt": EffectReceiptV1,
}


@pytest.mark.parametrize("kind", _WIRE_TYPES)
def test_normative_wire_bytes_and_digest(kind: str) -> None:
    vector = _VECTORS["wire"][kind]
    wire = vector["text"].encode("utf-8")
    parsed = _WIRE_TYPES[kind].from_bytes(wire)
    assert parsed.to_bytes() == wire
    assert parsed.digest == vector["digest"]


@pytest.mark.parametrize("case", _VECTORS["invalid_canonical"])
def test_canonical_reader_fails_closed(case: dict[str, str]) -> None:
    with pytest.raises(AssuranceValidationError, match=case["reason"]):
        decode_profile_v1(case["text"].encode("utf-8"))


@pytest.mark.parametrize("case", _VECTORS["algebra"])
def test_normative_decision_algebra(case: dict[str, object]) -> None:
    statuses = case["statuses"]
    assert isinstance(statuses, list)
    clauses = tuple(
        ClauseResultV1(
            clause_id=str(index),
            severity=ClauseSeverity(severity),
            status=ClauseStatus(status),
            reason_code="VECTOR",
            verifier_manifest_digest="sha256:" + "3" * 64,
            evidence_ids=(),
            details={},
        )
        for index, (severity, status) in enumerate(statuses)
    )
    assert aggregate_disposition(clauses).value == case["expected"]


@pytest.mark.parametrize("case", _VECTORS["ed25519"]["cases"])
def test_signature_edge_cases(case: dict[str, object]) -> None:
    vectors = _VECTORS["ed25519"]
    public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(vectors["public_key"]))
    encoded = case["signature"]
    assert isinstance(encoded, str)
    signature = bytes.fromhex(encoded)
    message = bytes.fromhex(vectors["message_hex"])
    if case["valid"]:
        public_key.verify(signature, message)
    else:
        with pytest.raises(InvalidSignature):
            public_key.verify(signature, message)

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from veridian.assurance import (
    ActionSemanticsV1,
    AssuranceVerificationError,
    AuthorizationEnvelope,
    Disposition,
    Ed25519Signer,
    EvidenceRef,
    EvidenceTrust,
    StaticKeyProvider,
    encode_profile_v1,
    sha256_digest,
)
from veridian.effects import (
    DispatchRequest,
    DispatchResult,
    EffectReceiptType,
    ExecutionOutcome,
    ExecutionPermitV1,
    SqlitePermitStore,
    TrustedExecutor,
    sign_execution_permit,
)
from veridian.opa import OpaContract, OpaEvidence, OutcomeVerdict

_ROOT = Path(__file__).resolve().parents[2]
_NOW = "2026-08-19T10:00:10Z"
_STATE = {"balance_minor": 5000}


@pytest.fixture(scope="module")
def opa_binary() -> Path:
    executable = os.environ.get("OPA_EXECUTABLE") or shutil.which("opa")
    if executable is None:
        pytest.skip("set OPA_EXECUTABLE to run the installed-engine conformance tests")
    return Path(executable)


@pytest.fixture(scope="module")
def contract(opa_binary: Path) -> OpaContract:
    return OpaContract(opa_binary, (_ROOT / "benchmarks/agentropy_gate/ledger.rego").read_bytes())


def _inputs(
    contract: OpaContract, amount: int = 200
) -> tuple[ActionSemanticsV1, AuthorizationEnvelope, OpaEvidence]:
    action = ActionSemanticsV1("ledger.mock_debit", "synthetic-ledger", {"amount_minor": amount})
    auth = AuthorizationEnvelope(
        semantic_kind="action",
        semantic_digest=action.digest,
        principal_id="synthetic-requester",
        delegation_chain=(),
        audience="synthetic-executor",
        purpose="test-debit",
        nonce="authorization-0123456789abcdef",
        not_before="2026-08-19T10:00:01Z",
        expires_at="2026-08-19T10:01:00Z",
        state_digest=sha256_digest(encode_profile_v1(_STATE)),
        policy_digest=contract.digest,
    )
    payload = encode_profile_v1({"amount_minor": 200, "target": action.target})
    ref = EvidenceRef(
        evidence_id="ev_0123456789abcdef",
        schema_id="test.approval.v1",
        media_type="application/json",
        producer_id="test-approver",
        observed_at=auth.not_before,
        valid_until=auth.expires_at,
        trust=EvidenceTrust.ATTESTED,
        tenant_id="test-tenant",
        purpose=auth.purpose,
        access_class="test",
        retention_class="test",
        commitment_scheme="sha256",
        commitment=sha256_digest(payload),
    )
    return action, auth, OpaEvidence(ref, payload)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [(200, Disposition.ALLOW), (300, Disposition.HOLD), (6000, Disposition.DENY)],
)
def test_rego_decision_binds_the_exact_snapshot(
    contract: OpaContract, amount: int, expected: Disposition
) -> None:
    action, auth, evidence = _inputs(contract, amount)
    result = contract.decide(action, auth, _STATE, (evidence,), captured_at=_NOW)
    assert result.decision.disposition is expected
    assert result.decision.snapshot_digest == result.snapshot.digest
    assert result.snapshot.evidence_ref_digests == (evidence.reference.digest,)


def test_rego_rejects_unbound_evidence_and_state(contract: OpaContract) -> None:
    action, auth, evidence = _inputs(contract)
    with pytest.raises(AssuranceVerificationError, match="evidence"):
        contract.decide(
            action, auth, _STATE, (OpaEvidence(evidence.reference, b"{}"),), captured_at=_NOW
        )
    with pytest.raises(AssuranceVerificationError, match="state"):
        contract.decide(action, auth, {"balance_minor": 9999}, (evidence,), captured_at=_NOW)


@pytest.mark.parametrize(
    ("receipt_type", "result_value", "expected"),
    [
        (
            EffectReceiptType.COMMITTED,
            {"debited_minor": 200, "balance_minor": 4800},
            OutcomeVerdict.VERIFIED,
        ),
        (
            EffectReceiptType.COMMITTED,
            {"debited_minor": 100, "balance_minor": 4900},
            OutcomeVerdict.VIOLATED,
        ),
        (EffectReceiptType.ACKNOWLEDGED, {}, OutcomeVerdict.UNRESOLVED),
    ],
)
def test_opa_contract_covers_permit_execution_and_authenticated_outcome(
    tmp_path: Path,
    contract: OpaContract,
    receipt_type: EffectReceiptType,
    result_value: dict[str, object],
    expected: OutcomeVerdict,
) -> None:
    action, auth, evidence = _inputs(contract)
    authorized = contract.decide(action, auth, _STATE, (evidence,), captured_at=_NOW)
    permit = ExecutionPermitV1.issue(
        authorization=auth,
        decision=authorized.decision,
        snapshot=authorized.snapshot,
        permit_id="permit-opa-test",
        nonce="permit-nonce-0123456789abcdef",
        idempotency_key="synthetic-ledger-transaction",
        issued_at=_NOW,
        not_before=_NOW,
        expires_at=auth.expires_at,
    )
    signer = Ed25519Signer.generate("local-test-key")
    keys = StaticKeyProvider.from_signers(signer)
    result_bytes = encode_profile_v1(result_value)

    class MockLedger:
        adapter_id = "mock-ledger"
        enforces_permit_window = True

        def dispatch(self, request: DispatchRequest) -> DispatchResult:
            request.require_open(lambda: _NOW)
            return DispatchResult(
                producer_id="mock-ledger",
                receipt_type=receipt_type,
                observed_at=_NOW,
                external_reference_digest=request.payload_digest,
                result_digest=sha256_digest(result_bytes),
            )

    executor = TrustedExecutor(
        audience=auth.audience,
        store=SqlitePermitStore(tmp_path / "effects.db", clock=lambda: _NOW),
        permit_keys=keys,
        receipt_keys=keys,
        receipt_signer=signer,
        adapter=MockLedger(),
        state_provider=lambda _: (auth.state_digest, contract.digest),
    )
    executed = executor.execute(
        signed_permit=sign_execution_permit(permit, signer), semantics=action
    )
    assert isinstance(executed, ExecutionOutcome)
    assert (
        contract.verify_outcome(
            action, permit, executed.receipt_envelope, keys, _STATE, result_bytes
        )
        is expected
    )
    if expected is not OutcomeVerdict.UNRESOLVED:
        with pytest.raises(AssuranceVerificationError, match="result"):
            contract.verify_outcome(action, permit, executed.receipt_envelope, keys, _STATE, b"{}")


def test_opa_policy_cannot_read_ambient_time(opa_binary: Path) -> None:
    contract = OpaContract(
        opa_binary,
        b'package agentropy.contract\npre := "allow" if { time.now_ns() > 0 }',
    )
    action, auth, evidence = _inputs(contract)
    with pytest.raises(AssuranceVerificationError, match="OPA"):
        contract.decide(action, auth, _STATE, (evidence,), captured_at=_NOW)

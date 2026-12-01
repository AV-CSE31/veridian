from __future__ import annotations

import inspect
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

import pytest

from veridian.assurance import AuthorizationEnvelope, DecisionPayloadV1, verify_proof_bundle
from veridian.effects import (
    EffectExecutionError,
    EffectReceiptType,
    ExecutionPermitV1,
    PermitError,
    SqlitePermitStore,
    TrustedExecutor,
    sign_execution_permit,
)

_TEST_ROOT = Path(__file__).resolve().parents[1]


def _load_test_fixtures(relative_path: str) -> ModuleType:
    path = _TEST_ROOT / relative_path
    spec = spec_from_file_location(f"_regression_fixtures_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_proof_fixtures = _load_test_fixtures("assurance/test_attestation_contract.py")
_executor_fixtures = _load_test_fixtures("effects/test_trusted_executor_e2e.py")

_FIRST_EXECUTION = "2026-08-19T10:00:10Z"
_RETRY = "2026-08-19T10:00:11Z"
_AFTER_EXPIRY = "2026-08-19T10:02:01Z"
_ROTATED_DIGEST = "sha256:" + "6" * 64


@pytest.mark.xfail(
    strict=True,
    raises=PermitError,
    reason="D1: a proof-verified decision binds a different snapshot digest",
)
def test_proof_verified_decision_can_issue_a_permit() -> None:
    bundle, keys = _proof_fixtures._proof()
    assert verify_proof_bundle(bundle, keys).valid
    decision = DecisionPayloadV1.from_bytes(bundle.decision_bytes)

    permit = ExecutionPermitV1.issue(
        authorization=AuthorizationEnvelope.from_bytes(bundle.authorization_envelope_bytes),
        decision=decision,
        permit_id="permit_0123456789abcdef",
        nonce="permit-nonce-0123456789abcdef",
        idempotency_key="payment-PAY-9001",
        issued_at="2026-08-19T10:00:01Z",
        not_before="2026-08-19T10:00:01Z",
        expires_at="2026-08-19T10:02:00Z",
    )

    assert permit.decision_digest == decision.digest


@pytest.mark.parametrize(
    ("retry_at", "new_state", "new_policy"),
    (
        (_AFTER_EXPIRY, None, None),
        (_RETRY, _ROTATED_DIGEST, None),
        (_RETRY, None, _ROTATED_DIGEST),
    ),
    ids=("permit-expired", "state-changed", "policy-changed"),
)
@pytest.mark.xfail(
    strict=True,
    raises=PermitError,
    reason="D2: freshness checks reject recovery of a committed effect",
)
def test_committed_effect_receipt_is_recoverable(
    tmp_path: Path, retry_at: str, new_state: str | None, new_policy: str | None
) -> None:
    semantics, permit, signer = _executor_fixtures._authorized_action()
    signed_permit = sign_execution_permit(permit, signer)
    rail = _executor_fixtures.IdempotentBankRail(crash_once_after_commit=True)
    path = tmp_path / "effects.db"

    with pytest.raises(EffectExecutionError, match="adapter dispatch failed"):
        _executor_fixtures._executor(path, rail, signer).execute(
            signed_permit=signed_permit,
            semantics=semantics,
            current_state_digest=permit.state_digest,
            current_policy_digest=permit.policy_digest,
            executed_at=_FIRST_EXECUTION,
        )
    assert rail.economic_effects == 1
    assert len(SqlitePermitStore(path).pending_outbox()) == 1

    recovered = _executor_fixtures._executor(path, rail, signer).execute(
        signed_permit=signed_permit,
        semantics=semantics,
        current_state_digest=new_state or permit.state_digest,
        current_policy_digest=new_policy or permit.policy_digest,
        executed_at=retry_at,
    )

    assert recovered.receipt.receipt_type is EffectReceiptType.COMMITTED
    assert rail.economic_effects == 1
    assert SqlitePermitStore(path).pending_outbox() == ()


def test_expired_permit_cannot_start_a_new_effect(tmp_path: Path) -> None:
    semantics, permit, signer = _executor_fixtures._authorized_action()
    rail = _executor_fixtures.IdempotentBankRail()
    executor = _executor_fixtures._executor(tmp_path / "effects.db", rail, signer)

    with pytest.raises(PermitError, match="expired"):
        executor.execute(
            signed_permit=sign_execution_permit(permit, signer),
            semantics=semantics,
            current_state_digest=permit.state_digest,
            current_policy_digest=permit.policy_digest,
            executed_at=_AFTER_EXPIRY,
        )

    assert rail.attempts == 0


@pytest.mark.xfail(
    strict=True,
    raises=PermitError,
    reason="D4: the store requires a registered permit before revocation",
)
def test_revocation_before_registration_persists(tmp_path: Path) -> None:
    _, permit, _ = _executor_fixtures._authorized_action()
    path = tmp_path / "effects.db"
    SqlitePermitStore(path).revoke(
        permit.permit_id,
        reason="cancelled by the authorizing operator",
        revoked_at=permit.issued_at,
    )

    with pytest.raises(PermitError, match="revoked"):
        SqlitePermitStore(path).register(permit)


@pytest.mark.parametrize(
    "parameter",
    (
        pytest.param(
            "executed_at",
            marks=pytest.mark.xfail(
                strict=True, raises=AssertionError, reason="D3: time is a caller argument"
            ),
        ),
        pytest.param(
            "current_state_digest",
            marks=pytest.mark.xfail(
                strict=True, raises=AssertionError, reason="D5: state is a caller argument"
            ),
        ),
        pytest.param(
            "current_policy_digest",
            marks=pytest.mark.xfail(
                strict=True, raises=AssertionError, reason="D5: policy is a caller argument"
            ),
        ),
    ),
)
def test_execution_freshness_is_not_a_caller_parameter(parameter: str) -> None:
    assert parameter not in inspect.signature(TrustedExecutor.execute).parameters

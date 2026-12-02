from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from veridian.assurance import (
    ActionSemanticsV1,
    AuthorizationEnvelope,
    ClauseResultV1,
    ClauseSeverity,
    ClauseStatus,
    DecisionPayloadV1,
    Ed25519Signer,
    StaticKeyProvider,
    VerificationSnapshotV1,
    sha256_digest,
)
from veridian.effects import (
    Clock,
    DispatchRequest,
    DispatchResult,
    EffectAdapter,
    EffectExecutionError,
    EffectReason,
    EffectReceiptType,
    ExecutionOutcome,
    ExecutionPermitV1,
    PermitError,
    SqlitePermitStore,
    StateProvider,
    TrustedExecutor,
    sign_execution_permit,
    verify_effect_receipt,
)

_SEED = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
_STATE = "sha256:" + "5" * 64
_POLICY = "sha256:" + "9" * 64
_MANIFEST = "sha256:" + "7" * 64


class FakeClock:
    def __init__(self, timestamp: str) -> None:
        self.timestamp = timestamp
        self.reads = 0

    def __call__(self) -> str:
        self.reads += 1
        return self.timestamp


class FakeState:
    def __init__(self, state_digest: str, policy_digest: str) -> None:
        self.digests = (state_digest, policy_digest)
        self.reads = 0

    def __call__(self, _permit: ExecutionPermitV1) -> tuple[str, str]:
        self.reads += 1
        return self.digests


def _authorized_action() -> tuple[ActionSemanticsV1, ExecutionPermitV1, Ed25519Signer]:
    semantics = ActionSemanticsV1(
        "bank.transfer",
        "account:merchant-42",
        {"amount_minor": 12_500_000, "currency": "USD"},
    )
    authorization = AuthorizationEnvelope(
        semantic_kind="action",
        semantic_digest=semantics.digest,
        principal_id="agent:treasury-7",
        delegation_chain=("human:alice", "service:treasury"),
        audience="bank-executor:prod",
        purpose="invoice:INV-314",
        nonce="authorization-0123456789abcdef",
        not_before="2026-08-19T10:00:00Z",
        expires_at="2026-08-19T10:05:00Z",
        state_digest=_STATE,
        policy_digest=_POLICY,
    )
    clause = ClauseResultV1(
        clause_id="bank-controls",
        severity=ClauseSeverity.HARD,
        status=ClauseStatus.SATISFIED,
        reason_code="BANK_CONTROLS_SATISFIED",
        verifier_manifest_digest=_MANIFEST,
        evidence_ids=("ev_0123456789abcdef",),
        details={},
    )
    snapshot = VerificationSnapshotV1(
        authorization_envelope_digest=authorization.digest,
        state_digest=authorization.state_digest,
        evidence_ref_digests=(),
        verifier_manifest_digests=(_MANIFEST,),
        captured_at=authorization.not_before,
    )
    decision = DecisionPayloadV1.decide(
        authorization_envelope_digest=authorization.digest,
        contract_digest="sha256:" + "c" * 64,
        snapshot_digest=snapshot.digest,
        clause_results=(clause,),
        policy_digests=(_POLICY,),
        verifier_manifest_digests=(_MANIFEST,),
    )
    permit = ExecutionPermitV1.issue(
        authorization=authorization,
        decision=decision,
        snapshot=snapshot,
        permit_id="permit_0123456789abcdef",
        nonce="permit-nonce-0123456789abcdef",
        idempotency_key="payment-PAY-9001",
        issued_at="2026-08-19T10:00:01Z",
        not_before="2026-08-19T10:00:01Z",
        expires_at="2026-08-19T10:02:00Z",
    )
    signer = Ed25519Signer.from_private_bytes("executor-key-2026-08", _SEED)
    return semantics, permit, signer


class IdempotentBankRail:
    """Synthetic trusted adapter that models a rail honoring idempotency keys."""

    adapter_id = "synthetic-rtgs-v1"
    enforces_permit_window = True

    def __init__(
        self, *, crash_once_after_commit: bool = False, clock: Clock | None = None
    ) -> None:
        self._clock = clock or FakeClock("2026-08-19T10:00:10Z")
        self.crash_once_after_commit = crash_once_after_commit
        self.attempts = 0
        self.economic_effects = 0
        self._results: dict[str, DispatchResult] = {}
        self._lock = threading.Lock()

    def dispatch(self, request: DispatchRequest) -> DispatchResult:
        with self._lock:
            self.attempts += 1
            result = self._results.get(request.idempotency_key)
            if result is None:
                request.require_open(self._clock)
                self.economic_effects += 1
                result = DispatchResult(
                    producer_id="bank-simulator:rtgs",
                    receipt_type=EffectReceiptType.COMMITTED,
                    observed_at="2026-08-19T10:00:14Z",
                    external_reference_digest=sha256_digest(b"RTGS-ACK-9001"),
                    result_digest=sha256_digest(request.payload + b"|committed"),
                )
                self._results[request.idempotency_key] = result
                if self.crash_once_after_commit:
                    self.crash_once_after_commit = False
                    raise RuntimeError("simulated executor crash after rail commit")
            return result

    def lookup(self, request: DispatchRequest) -> DispatchResult | None:
        with self._lock:
            return self._results.get(request.idempotency_key)


def _executor(
    path: Path,
    rail: EffectAdapter,
    signer: Ed25519Signer,
    *,
    clock: Clock | None = None,
    state_provider: StateProvider | None = None,
) -> TrustedExecutor:
    keys = StaticKeyProvider.from_signers(signer)
    return TrustedExecutor(
        audience="bank-executor:prod",
        store=SqlitePermitStore(path, clock=clock or FakeClock("2026-08-19T10:00:10Z")),
        permit_keys=keys,
        receipt_keys=keys,
        receipt_signer=signer,
        adapter=rail,
        state_provider=state_provider or FakeState(_STATE, _POLICY),
    )


def test_agent_to_permit_to_trusted_executor_to_receipt_is_replay_safe(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    signed_permit = sign_execution_permit(permit, signer)
    rail = IdempotentBankRail()
    executor = _executor(tmp_path / "effects.db", rail, signer)
    first = executor.execute(
        signed_permit=signed_permit,
        semantics=semantics,
    )
    retry = executor.execute(
        signed_permit=signed_permit,
        semantics=semantics,
    )

    assert rail.economic_effects == 1
    assert rail.attempts == 1
    assert first.receipt == retry.receipt
    assert retry.replayed is True
    verified = verify_effect_receipt(
        retry.receipt_envelope,
        keys=StaticKeyProvider.from_signers(signer),
    )
    assert verified.receipt.permit_digest == permit.digest
    assert verified.receipt.semantic_digest == semantics.digest


def test_crash_after_external_commit_recovers_original_outbox_without_new_effect(
    tmp_path: Path,
) -> None:
    semantics, permit, signer = _authorized_action()
    signed_permit = sign_execution_permit(permit, signer)
    rail = IdempotentBankRail(crash_once_after_commit=True)
    path = tmp_path / "effects.db"

    with pytest.raises(EffectExecutionError, match="adapter dispatch failed"):
        _executor(path, rail, signer).execute(
            signed_permit=signed_permit,
            semantics=semantics,
        )

    assert len(SqlitePermitStore(path).pending_outbox()) == 1
    recovered = _executor(path, rail, signer).execute(
        signed_permit=signed_permit,
        semantics=semantics,
    )

    assert recovered.receipt.receipt_type is EffectReceiptType.COMMITTED
    assert rail.economic_effects == 1
    assert rail.attempts == 1
    assert SqlitePermitStore(path).pending_outbox() == ()


def test_invalid_semantics_never_reaches_credential_holding_adapter(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    rail = IdempotentBankRail()
    changed = ActionSemanticsV1(
        semantics.action_type,
        semantics.target,
        {"amount_minor": 12_500_001, "currency": "USD"},
    )

    with pytest.raises(PermitError, match="semantic"):
        _executor(tmp_path / "effects.db", rail, signer).execute(
            signed_permit=sign_execution_permit(permit, signer),
            semantics=changed,
        )

    assert rail.attempts == 0
    assert rail.economic_effects == 0


def test_concurrent_executors_preserve_one_economic_effect(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    signed_permit = sign_execution_permit(permit, signer)
    rail = IdempotentBankRail()
    executor = _executor(tmp_path / "effects.db", rail, signer)

    def execute(_: int) -> str | None:
        outcome = executor.execute(
            signed_permit=signed_permit,
            semantics=semantics,
        )
        return outcome.receipt.digest if isinstance(outcome, ExecutionOutcome) else None

    with ThreadPoolExecutor(max_workers=16) as pool:
        receipt_digests = tuple(pool.map(execute, range(64)))

    final = executor.execute(signed_permit=signed_permit, semantics=semantics)
    assert isinstance(final, ExecutionOutcome)
    assert {digest for digest in receipt_digests if digest is not None} == {final.receipt.digest}
    assert rail.attempts == 1
    assert rail.economic_effects == 1
    assert SqlitePermitStore(tmp_path / "effects.db").redemption_count(permit.permit_id) == 1


def test_expiry_between_redemption_and_dispatch_leaves_intent_pending(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    signed = sign_execution_permit(permit, signer)
    rail = IdempotentBankRail()
    dates = iter((permit.issued_at, permit.expires_at))
    path = tmp_path / "effects.db"

    with pytest.raises(PermitError, match="expired") as error:
        _executor(path, rail, signer, clock=lambda: next(dates)).execute(
            signed_permit=signed, semantics=semantics
        )

    assert error.value.reason is EffectReason.EXPIRED
    assert rail.attempts == 0
    assert SqlitePermitStore(path).redemption_count(permit.permit_id) == 1
    assert len(SqlitePermitStore(path).pending_outbox()) == 1


def test_late_destination_declines_the_effect(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    rail = IdempotentBankRail(clock=FakeClock(permit.expires_at))
    path = tmp_path / "effects.db"
    with pytest.raises(PermitError, match="expired"):
        _executor(path, rail, signer).execute(
            signed_permit=sign_execution_permit(permit, signer), semantics=semantics
        )
    assert rail.economic_effects == 0
    assert len(SqlitePermitStore(path).pending_outbox()) == 1


def test_acknowledged_effect_converges_to_a_stored_terminal_receipt(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    signed = sign_execution_permit(permit, signer)
    path = tmp_path / "effects.db"

    class AsyncRail:
        adapter_id = "async-bank-fixture"
        enforces_permit_window = True
        starts = 0
        outcome_ready = False

        def dispatch(self, request: DispatchRequest) -> DispatchResult:
            request.require_open(FakeClock(permit.issued_at))
            self.starts += 1
            return DispatchResult(
                producer_id=self.adapter_id,
                receipt_type=EffectReceiptType.ACKNOWLEDGED,
                observed_at=permit.issued_at,
                external_reference_digest=sha256_digest(b"synthetic rail identity"),
                result_digest=sha256_digest(b"acknowledged"),
            )

        def lookup(self, request: DispatchRequest) -> DispatchResult | None:
            if not self.outcome_ready:
                return None
            return DispatchResult(
                producer_id=self.adapter_id,
                receipt_type=EffectReceiptType.COMMITTED,
                observed_at=permit.expires_at,
                external_reference_digest=sha256_digest(b"synthetic rail identity"),
                result_digest=sha256_digest(b"committed"),
            )

    rail = AsyncRail()
    first = _executor(path, rail, signer).execute(signed_permit=signed, semantics=semantics)
    assert isinstance(first, ExecutionOutcome)
    assert first.receipt.receipt_type is EffectReceiptType.ACKNOWLEDGED
    assert SqlitePermitStore(path).pending_outbox() == (first.outbox,)

    late_clock = FakeClock(permit.expires_at)
    executor = _executor(path, rail, signer, clock=late_clock)
    again = executor.execute(signed_permit=signed, semantics=semantics)
    assert isinstance(again, ExecutionOutcome)
    assert again.receipt_envelope == first.receipt_envelope

    rail.outcome_ready = True
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = tuple(
            workers.map(
                lambda _: executor.execute(signed_permit=signed, semantics=semantics), range(8)
            )
        )
    assert rail.starts == 1 and late_clock.reads == 0
    for result in results:
        assert isinstance(result, ExecutionOutcome)
        assert result.receipt.receipt_type is EffectReceiptType.COMMITTED
        assert result.receipt.previous_receipt_digest == first.receipt.digest
        assert result.outbox.previous_receipt_envelope == first.receipt_envelope
        assert result.receipt_envelope == results[0].receipt_envelope
    assert SqlitePermitStore(path).pending_outbox() == ()


def test_pending_execution_can_recover_via_legacy_lookup_without_a_deadline_capability(
    tmp_path: Path,
) -> None:
    semantics, permit, signer = _authorized_action()
    signed = sign_execution_permit(permit, signer)
    rail = IdempotentBankRail(crash_once_after_commit=True)
    path = tmp_path / "effects.db"

    with pytest.raises(EffectExecutionError, match="adapter dispatch failed"):
        _executor(path, rail, signer).execute(signed_permit=signed, semantics=semantics)

    class LegacyLookup:
        adapter_id = rail.adapter_id

        def dispatch(self, request: DispatchRequest) -> DispatchResult:
            raise AssertionError("Recovery must not dispatch")

        def lookup(self, request: DispatchRequest) -> DispatchResult | None:
            return rail.lookup(request)

    expired = FakeClock(permit.expires_at)
    outcome = _executor(path, LegacyLookup(), signer, clock=expired).execute(  # type: ignore[arg-type]
        signed_permit=signed, semantics=semantics
    )
    assert isinstance(outcome, ExecutionOutcome)
    assert outcome.receipt.receipt_type is EffectReceiptType.COMMITTED
    assert expired.reads == 0
    assert rail.attempts == 1


def test_untrusted_deadline_adapter_cannot_consume_a_permit(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()

    class LegacyDispatch:
        adapter_id = "legacy-fixture"

        def dispatch(self, request: DispatchRequest) -> DispatchResult:
            raise AssertionError("Adapter must never be called")

    path = tmp_path / "effects.db"
    executor = _executor(path, LegacyDispatch(), signer)  # type: ignore[arg-type]
    with pytest.raises(PermitError) as error:
        executor.execute(signed_permit=sign_execution_permit(permit, signer), semantics=semantics)

    assert error.value.reason is EffectReason.DEADLINE_UNSUPPORTED
    store = SqlitePermitStore(path)
    assert store.redemption_count(permit.permit_id) == 0
    assert store.pending_outbox() == ()


def test_executor_fails_closed_when_the_trusted_clock_is_invalid(tmp_path: Path) -> None:
    semantics, permit, signer = _authorized_action()
    path = tmp_path / "effects.db"
    rail = IdempotentBankRail()
    executor = _executor(path, rail, signer, clock=lambda: "invalid timestamp")

    with pytest.raises(PermitError) as error:
        executor.execute(signed_permit=sign_execution_permit(permit, signer), semantics=semantics)

    assert error.value.reason is EffectReason.CLOCK_UNAVAILABLE
    assert rail.attempts == 0
    assert SqlitePermitStore(path).redemption_count(permit.permit_id) == 0

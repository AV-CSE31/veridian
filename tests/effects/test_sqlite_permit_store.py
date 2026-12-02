from __future__ import annotations

import sqlite3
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
    VerificationSnapshotV1,
)
from veridian.effects import (
    ExecutionPermitV1,
    OutboxStatus,
    PermitError,
    PermitReplayError,
    SqlitePermitStore,
)

_STATE = "sha256:" + "5" * 64
_POLICY = "sha256:" + "9" * 64
_CONTRACT = "sha256:" + "c" * 64
_MANIFEST = "sha256:" + "7" * 64


def _permit() -> ExecutionPermitV1:
    action = ActionSemanticsV1(
        "bank.transfer",
        "account:merchant-42",
        {"amount_minor": 12_500_000, "currency": "USD"},
    )
    authorization = AuthorizationEnvelope(
        semantic_kind="action",
        semantic_digest=action.digest,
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
        contract_digest=_CONTRACT,
        snapshot_digest=snapshot.digest,
        clause_results=(clause,),
        policy_digests=(_POLICY,),
        verifier_manifest_digests=(_MANIFEST,),
    )
    return ExecutionPermitV1.issue(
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


def _redeem(store: SqlitePermitStore, permit: ExecutionPermitV1) -> str:
    return store.redeem(
        permit,
        audience="bank-executor:prod",
        state_provider=lambda _: (_STATE, _POLICY),
        dispatch_payload=b'{"amount_minor":12500000,"currency":"USD"}',
    ).outbox_id


def test_redemption_and_outbox_creation_are_one_durable_transaction(tmp_path: Path) -> None:
    path = tmp_path / "effects.db"
    permit = _permit()
    store = SqlitePermitStore(path, clock=lambda: "2026-08-19T10:00:10Z")
    store.register(permit)

    outbox = store.redeem(
        permit,
        audience="bank-executor:prod",
        state_provider=lambda _: (_STATE, _POLICY),
        dispatch_payload=b'{"amount_minor":12500000,"currency":"USD"}',
    )

    assert outbox.permit_id == permit.permit_id
    assert outbox.idempotency_key == permit.idempotency_key
    assert outbox.status is OutboxStatus.PENDING

    # A fresh process can recover the exact committed dispatch intent.
    recovered = SqlitePermitStore(path).pending_outbox()
    assert recovered == (outbox,)


def test_concurrent_exact_retries_create_one_redemption_and_one_outbox(tmp_path: Path) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: "2026-08-19T10:00:10Z")
    permit = _permit()
    store.register(permit)

    with ThreadPoolExecutor(max_workers=16) as pool:
        outbox_ids = tuple(pool.map(lambda _: _redeem(store, permit), range(64)))

    assert len(set(outbox_ids)) == 1
    assert len(store.pending_outbox()) == 1
    assert store.redemption_count(permit.permit_id) == 1


def test_changed_replay_is_rejected_without_second_outbox(tmp_path: Path) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: "2026-08-19T10:00:10Z")
    permit = _permit()
    store.register(permit)
    _redeem(store, permit)

    with pytest.raises(PermitReplayError):
        store.redeem(
            permit,
            audience="bank-executor:prod",
            state_provider=lambda _: (_STATE, _POLICY),
            dispatch_payload=b'{"amount_minor":12500001,"currency":"USD"}',
        )

    assert len(store.pending_outbox()) == 1


@pytest.mark.parametrize(
    ("audience", "state_digest", "policy_digest", "redeemed_at", "match"),
    [
        ("bank-executor:staging", _STATE, _POLICY, "2026-08-19T10:00:10Z", "audience"),
        ("bank-executor:prod", "sha256:" + "0" * 64, _POLICY, "2026-08-19T10:00:10Z", "state"),
        ("bank-executor:prod", _STATE, "sha256:" + "0" * 64, "2026-08-19T10:00:10Z", "policy"),
        ("bank-executor:prod", _STATE, _POLICY, "2026-08-19T10:03:00Z", "expired"),
    ],
)
def test_context_mismatch_or_expiry_fails_before_consumption(
    tmp_path: Path,
    audience: str,
    state_digest: str,
    policy_digest: str,
    redeemed_at: str,
    match: str,
) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: redeemed_at)
    permit = _permit()
    store.register(permit)

    with pytest.raises(PermitError, match=match):
        store.redeem(
            permit,
            audience=audience,
            state_provider=lambda _: (state_digest, policy_digest),
            dispatch_payload=b"{}",
        )

    assert store.redemption_count(permit.permit_id) == 0
    assert store.pending_outbox() == ()


def test_revocation_is_fail_closed_and_idempotent(tmp_path: Path) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: "2026-08-19T10:00:10Z")
    permit = _permit()
    store.register(permit)

    store.revoke(
        permit.permit_id,
        reason="policy-replaced",
        revoked_at="2026-08-19T10:00:09Z",
    )
    store.revoke(
        permit.permit_id,
        reason="policy-replaced",
        revoked_at="2026-08-19T10:00:09Z",
    )

    with pytest.raises(PermitError, match="revoked"):
        _redeem(store, permit)


def test_redemption_is_terminal_for_revocation(tmp_path: Path) -> None:
    permit = _permit()
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: permit.issued_at)
    store.register(permit)
    _redeem(store, permit)
    with pytest.raises(PermitError, match="redeemed permit"):
        store.revoke(permit.permit_id, reason="cancelled", revoked_at=permit.issued_at)


def test_repeating_revocation_does_not_overwrite_its_reason(tmp_path: Path) -> None:
    permit = _permit()
    store = SqlitePermitStore(tmp_path / "effects.db")
    store.revoke(permit.permit_id, reason="cancelled", revoked_at=permit.issued_at)
    store.revoke(permit.permit_id, reason="cancelled", revoked_at=permit.issued_at)
    with pytest.raises(PermitError, match="conflicting"):
        store.revoke(permit.permit_id, reason="other reason", revoked_at=permit.issued_at)
    with pytest.raises(PermitError, match="revoked"):
        _redeem(store, permit)


@pytest.mark.parametrize("version", [1, 2, 3])
def test_store_upgrade_preserves_existing_permits(tmp_path: Path, version: int) -> None:
    permit = _permit()
    path = tmp_path / "effects.db"
    SqlitePermitStore(path).register(permit)
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE effect_outbox DROP COLUMN previous_receipt_envelope")
        if version < 3:
            connection.execute("DROP TABLE permit_tombstones")
        connection.execute("UPDATE store_metadata SET value = ?", (str(version),))
        if version == 1:
            connection.execute("ALTER TABLE effect_outbox DROP COLUMN external_reference_digest")
            connection.execute("ALTER TABLE effect_outbox DROP COLUMN receipt_envelope")
    connection.close()

    upgraded = SqlitePermitStore(path, clock=lambda: permit.issued_at)
    _redeem(upgraded, permit)
    assert upgraded.redemption_count(permit.permit_id) == 1


def test_store_rejects_an_unsupported_schema(tmp_path: Path) -> None:
    path = tmp_path / "effects.db"
    SqlitePermitStore(path)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE store_metadata SET value = '999'")
    connection.close()
    with pytest.raises(PermitError, match="unsupported permit-store schema"):
        SqlitePermitStore(path)


def test_store_requires_a_durable_location(tmp_path: Path) -> None:
    with pytest.raises(PermitError, match="durable file path"):
        SqlitePermitStore(":memory:")
    with pytest.raises(PermitError, match="positive"):
        SqlitePermitStore(tmp_path / "effects.db", busy_timeout_ms=0)
    with pytest.raises(PermitError, match="cannot open permit store"):
        SqlitePermitStore(tmp_path / "missing" / "effects.db")


def test_completion_requires_a_known_intent_and_complete_receipt(tmp_path: Path) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db")
    observed = "2026-08-19T10:00:12Z"
    digest = "sha256:" + "a" * 64
    with pytest.raises(PermitError, match="does not exist"):
        store.mark_dispatched("unknown", response_digest=digest, dispatched_at=observed)
    with pytest.raises(PermitError, match="supplied together"):
        store.mark_dispatched(
            "unknown", response_digest=digest, dispatched_at=observed, receipt_envelope=b"{}"
        )
    with pytest.raises(PermitError, match="non-empty bytes"):
        store.mark_dispatched(
            "unknown",
            response_digest=digest,
            dispatched_at=observed,
            receipt_envelope=b"",
            external_reference_digest=digest,
        )


@pytest.mark.parametrize("limit", [False, 0, -1])
def test_store_requires_a_positive_outbox_read_limit(tmp_path: Path, limit: int) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db")
    with pytest.raises(PermitError, match="positive integer"):
        store.pending_outbox(limit=limit)


def test_store_refuses_unavailable_trusted_state_without_redeeming(tmp_path: Path) -> None:
    permit = _permit()
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: permit.issued_at)
    store.register(permit)

    def unavailable(_: ExecutionPermitV1) -> tuple[str, str]:
        raise OSError("state source temporarily unavailable")

    with pytest.raises(PermitError, match="trusted freshness"):
        store.redeem(
            permit, audience=permit.audience, dispatch_payload=b"{}", state_provider=unavailable
        )
    assert store.redemption_count(permit.permit_id) == 0
    assert not store.pending_outbox()


def test_outbox_completion_is_idempotent_but_conflicts_fail_closed(tmp_path: Path) -> None:
    store = SqlitePermitStore(tmp_path / "effects.db", clock=lambda: "2026-08-19T10:00:10Z")
    permit = _permit()
    store.register(permit)
    outbox_id = _redeem(store, permit)
    response = "sha256:" + "a" * 64

    store.mark_dispatched(
        outbox_id,
        response_digest=response,
        dispatched_at="2026-08-19T10:00:12Z",
    )
    store.mark_dispatched(
        outbox_id,
        response_digest=response,
        dispatched_at="2026-08-19T10:00:12Z",
    )

    assert store.pending_outbox() == ()
    with pytest.raises(PermitError, match="conflicting"):
        store.mark_dispatched(
            outbox_id,
            response_digest="sha256:" + "b" * 64,
            dispatched_at="2026-08-19T10:00:13Z",
        )

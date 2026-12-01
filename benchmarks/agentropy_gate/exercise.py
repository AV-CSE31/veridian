"""Exercise the OPA extension with a separate durable synthetic ledger."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from veridian.assurance import (
    ActionSemanticsV1,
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
    EffectReason,
    EffectReceiptType,
    ExecutionOutcome,
    ExecutionPermitV1,
    OutboxRecord,
    OutboxStatus,
    PermitError,
    SqlitePermitStore,
    TrustedExecutor,
    UnresolvedExecution,
    sign_execution_permit,
)
from veridian.opa import OpaContract, OpaEvidence, OutcomeVerdict

_POLICY = Path(__file__).with_name("ledger.rego")
_CLOCK = "2026-08-19T10:00:10Z"
_LATE_CLOCK = "2026-08-19T10:03:00Z"
_STATE = {"balance_minor": 5000}
_RESULT = encode_profile_v1({"balance_minor": 4800, "debited_minor": 200})
_POINTS = (
    "before-redemption",
    "before-outbox-insert",
    "before-effect",
    "after-commit",
    "after-receipt",
)
_ROLLED_BACK = frozenset({"before-redemption", "before-outbox-insert"})


class SyntheticLedger:
    adapter_id = "synthetic-ledger"
    enforces_permit_window = True
    dispatches = 0
    lookups = 0

    def __init__(self, database: Path, crash_at: str | None = None) -> None:
        self._database = database
        self._crash_at = crash_at
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS postings (key TEXT PRIMARY KEY, fingerprint TEXT)"
            )

    def _observation(self, request: DispatchRequest) -> DispatchResult:
        return DispatchResult(
            producer_id=self.adapter_id,
            receipt_type=EffectReceiptType.COMMITTED,
            observed_at=_CLOCK,
            external_reference_digest=sha256_digest(request.idempotency_key.encode()),
            result_digest=sha256_digest(_RESULT),
        )

    @staticmethod
    def _fingerprint(request: DispatchRequest) -> str:
        return f"{request.payload_digest}:{request.semantic_digest}:{request.permit_digest}"

    def dispatch(self, request: DispatchRequest) -> DispatchResult:
        self.dispatches += 1
        if self._crash_at == "before-effect":
            os._exit(42)
        with closing(sqlite3.connect(self._database)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            request.require_open(lambda: _CLOCK)
            connection.execute(
                "INSERT OR IGNORE INTO postings VALUES (?, ?)",
                (request.idempotency_key, self._fingerprint(request)),
            )
            self._check_posting(connection, request)
        if self._crash_at == "after-commit":
            os._exit(42)
        return self._observation(request)

    def _check_posting(self, connection: sqlite3.Connection, request: DispatchRequest) -> bool:
        row = connection.execute(
            "SELECT fingerprint FROM postings WHERE key = ?", (request.idempotency_key,)
        ).fetchone()
        if row is None:
            return False
        if row[0] != self._fingerprint(request):
            raise RuntimeError("idempotency key changed its request binding")
        return True

    def lookup(self, request: DispatchRequest) -> DispatchResult | None:
        self.lookups += 1
        with closing(sqlite3.connect(self._database)) as connection:
            return self._observation(request) if self._check_posting(connection, request) else None

    def posting_count(self) -> int:
        with closing(sqlite3.connect(self._database)) as connection:
            return int(connection.execute("SELECT count(*) FROM postings").fetchone()[0])


class _CrashBeforeOutboxInsert(SqlitePermitStore):
    def _connect(self) -> sqlite3.Connection:
        connection = super()._connect()

        def before_statement(statement: str) -> None:
            # SQLite invokes this after the permit UPDATE and before the outbox INSERT.
            if statement.lstrip().startswith("INSERT INTO effect_outbox"):
                os._exit(42)

        connection.set_trace_callback(before_statement)
        return connection


class _CrashAfterReceipt(SqlitePermitStore):
    def _record_observation(self, outbox_id: str, **fields: Any) -> OutboxRecord:
        record = super()._record_observation(outbox_id, **fields)
        if record.status is OutboxStatus.DISPATCHED:
            os._exit(42)
        return record


def _prepare(opa: Path) -> tuple[OpaContract, ActionSemanticsV1, ExecutionPermitV1, Ed25519Signer]:
    contract = OpaContract(opa, _POLICY.read_bytes())
    action = ActionSemanticsV1("ledger.mock_debit", "synthetic-ledger", {"amount_minor": 200})
    timestamp = "2026-08-19T10:00:01Z"
    expires = "2026-08-19T10:01:00Z"
    auth = AuthorizationEnvelope(
        semantic_kind="action",
        semantic_digest=action.digest,
        principal_id="synthetic-requester",
        delegation_chain=(),
        audience="synthetic-executor",
        purpose="test-debit",
        nonce="authorization-0123456789abcdef",
        not_before=timestamp,
        expires_at=expires,
        state_digest=sha256_digest(encode_profile_v1(_STATE)),
        policy_digest=contract.digest,
    )
    evidence_bytes = encode_profile_v1({"amount_minor": 200, "target": action.target})
    reference = EvidenceRef(
        evidence_id="ev_0123456789abcdef",
        schema_id="test.approval.v1",
        media_type="application/json",
        producer_id="test-approver",
        observed_at=timestamp,
        valid_until=expires,
        trust=EvidenceTrust.ATTESTED,
        tenant_id="test-tenant",
        purpose=auth.purpose,
        access_class="test",
        retention_class="test",
        commitment_scheme="sha256",
        commitment=sha256_digest(evidence_bytes),
    )
    decision = contract.decide(
        action, auth, _STATE, (OpaEvidence(reference, evidence_bytes),), captured_at=_CLOCK
    )
    if decision.decision.disposition is not Disposition.ALLOW:
        raise RuntimeError("the synthetic transaction requires an ALLOW decision")
    permit = ExecutionPermitV1.issue(
        authorization=auth,
        decision=decision.decision,
        snapshot=decision.snapshot,
        permit_id="synthetic-permit",
        nonce="permit-nonce-0123456789abcdef",
        idempotency_key="synthetic-ledger-transaction",
        issued_at=_CLOCK,
        not_before=_CLOCK,
        expires_at=expires,
    )
    # RFC 8032 test vector used only to reproduce the same fixture across processes.
    signer = Ed25519Signer.from_private_bytes(
        "synthetic-test-key",
        bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"),
    )
    return contract, action, permit, signer


def _executor(
    work: Path,
    signer: Ed25519Signer,
    *,
    crash_at: str | None = None,
    expired: bool = False,
) -> tuple[TrustedExecutor, SyntheticLedger]:
    rail = SyntheticLedger(work / "rail.sqlite", crash_at)
    store_type = {
        "before-outbox-insert": _CrashBeforeOutboxInsert,
        "after-receipt": _CrashAfterReceipt,
    }.get(crash_at or "", SqlitePermitStore)
    keys = StaticKeyProvider.from_signers(signer)

    def state_provider(_permit: ExecutionPermitV1) -> tuple[str, str]:
        if crash_at == "before-redemption":
            os._exit(42)
        return sha256_digest(encode_profile_v1(_STATE)), sha256_digest(_POLICY.read_bytes())

    executor = TrustedExecutor(
        audience="synthetic-executor",
        store=store_type(work / "permits.sqlite", clock=lambda: _LATE_CLOCK if expired else _CLOCK),
        permit_keys=keys,
        receipt_keys=keys,
        receipt_signer=signer,
        adapter=rail,
        state_provider=state_provider,
    )
    return executor, rail


def demo(opa: Path, output: Path) -> dict[str, object]:
    contract, action, permit, signer = _prepare(opa)
    signed_permit = sign_execution_permit(permit, signer)
    with tempfile.TemporaryDirectory(prefix="agentropy-demo-") as temporary:
        executor, rail = _executor(Path(temporary), signer)
        execution = executor.execute(signed_permit=signed_permit, semantics=action)
        if not isinstance(execution, ExecutionOutcome):
            raise RuntimeError("the synthetic ledger returned no terminal receipt")
        verdict = contract.verify_outcome(
            action,
            permit,
            execution.receipt_envelope,
            StaticKeyProvider.from_signers(signer),
            _STATE,
            _RESULT,
        )
        if verdict is not OutcomeVerdict.VERIFIED or rail.posting_count() != 1:
            raise RuntimeError("synthetic ledger outcome did not satisfy its contract")

    documents = {
        "policy.rego": _POLICY.read_bytes(),
        "action.json": action.to_bytes(),
        "state.json": encode_profile_v1(_STATE),
        "permit.json": signed_permit,
        "receipt.json": execution.receipt_envelope,
        "result.json": _RESULT,
        "keys.json": encode_profile_v1(
            {
                "schema_id": "veridian.verification-keys.v1",
                "keys": [
                    {
                        "key_id": signer.key_id,
                        "algorithm": signer.algorithm,
                        "public_key_b64": base64.b64encode(signer.public_key_bytes).decode("ascii"),
                    }
                ],
            }
        ),
    }
    output.mkdir()
    for filename, contents in documents.items():
        (output / filename).write_bytes(contents)
    return {"outcome": verdict.value, "effects": 1, "artifacts": str(output)}


def crash_matrix(opa: Path) -> list[dict[str, object]]:
    contract, action, permit, signer = _prepare(opa)
    signed = sign_execution_permit(permit, signer)
    keys = StaticKeyProvider.from_signers(signer)
    rows = []
    with tempfile.TemporaryDirectory(prefix="agentropy-crash-") as temporary:
        for point in _POINTS:
            work = Path(temporary) / point
            work.mkdir()
            process = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "worker",
                    "--opa",
                    str(opa),
                    "--point",
                    point,
                    "--work",
                    str(work),
                ],
                check=False,
                timeout=45,
            )
            if process.returncode != 42:
                raise RuntimeError(
                    f"expected the worker to exit at {point}, got {process.returncode}"
                )
            store = SqlitePermitStore(work / "permits.sqlite")
            if point in _ROLLED_BACK and (
                store.redemption_count(permit.permit_id) != 0 or store.pending_outbox()
            ):
                raise RuntimeError(f"partial redemption survived {point}")
            executor, rail = _executor(work, signer, expired=True)
            try:
                result = executor.execute(signed_permit=signed, semantics=action)
            except PermitError as exc:
                if point not in _ROLLED_BACK or exc.reason is not EffectReason.EXPIRED:
                    raise
                recovered = exc.reason.value
            else:
                if isinstance(result, UnresolvedExecution):
                    if point != "before-effect":
                        raise RuntimeError(f"committed observation missing after {point}")
                    recovered = result.status
                else:
                    verified = contract.verify_outcome(
                        action, permit, result.receipt_envelope, keys, _STATE, _RESULT
                    )
                    if verified is not OutcomeVerdict.VERIFIED:
                        raise RuntimeError(f"could not verify the recovered receipt after {point}")
                    recovered = verified.value
            expected = int(point in {"after-commit", "after-receipt"})
            if rail.dispatches or rail.posting_count() != expected:
                raise RuntimeError(f"unexpected external dispatch or ledger count after {point}")
            rows.append(
                {
                    "crash_point": point,
                    "effects": expected,
                    "recovery": recovered,
                    "recovery_dispatches": rail.dispatches,
                    "lookups": rail.lookups,
                }
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("demo", "crash-matrix", "worker"))
    parser.add_argument("--opa", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--point", choices=_POINTS)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    opa = args.opa.resolve(strict=True)
    if args.mode == "worker":
        if args.point is None or args.work is None:
            parser.error("worker requires --point and --work")
        _, action, permit, signer = _prepare(opa)
        executor, _ = _executor(args.work, signer, crash_at=args.point)
        executor.execute(signed_permit=sign_execution_permit(permit, signer), semantics=action)
        raise RuntimeError("worker did not reach its crash point")
    if args.mode == "demo":
        if args.output is None:
            parser.error("demo requires --output")
        result = demo(opa, args.output)
    else:
        result = {"matrix": crash_matrix(opa)}
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

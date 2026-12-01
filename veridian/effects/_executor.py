"""Trusted executor that keeps credentials behind a signed permit boundary."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Literal, Protocol, runtime_checkable

from veridian.assurance import (
    ActionSemanticsV1,
    Signer,
    VerificationKeyProvider,
    sha256_digest,
)
from veridian.assurance._canonical import require_digest, require_string
from veridian.assurance._model import parse_utc_second

from ._attestation import (
    sign_effect_receipt,
    verify_effect_receipt,
    verify_permit_binding,
)
from ._errors import EffectExecutionError, EffectReason, EffectValidationError, PermitError
from ._freshness import Clock, StateProvider, read_clock, require_permit_window
from ._permit import ExecutionPermitV1
from ._receipt import EffectReceiptType, EffectReceiptV1
from ._store import OutboxRecord, OutboxStatus, SqlitePermitStore


@dataclass(frozen=True)
class DispatchRequest:
    """Narrow request passed to a credential-holding effect adapter."""

    outbox_id: str
    idempotency_key: str
    payload: bytes
    payload_digest: str
    semantic_digest: str
    permit_digest: str
    not_before: str
    expires_at: str

    def __post_init__(self) -> None:
        try:
            require_string(self.outbox_id, "outbox_id")
            require_string(self.idempotency_key, "idempotency_key")
            for field_name in ("payload_digest", "semantic_digest", "permit_digest"):
                require_digest(getattr(self, field_name), field_name)
            start = parse_utc_second(self.not_before, "not_before")
            end = parse_utc_second(self.expires_at, "expires_at")
            if start >= end:
                raise EffectValidationError("dispatch window must be non-empty")
        except Exception as exc:
            raise EffectValidationError(str(exc)) from exc
        if not isinstance(self.payload, bytes) or not self.payload:
            raise EffectValidationError("dispatch payload must be non-empty bytes")
        if sha256_digest(self.payload) != self.payload_digest:
            raise EffectValidationError("dispatch payload digest does not match exact bytes")

    def require_open(self, clock: Clock) -> None:
        """Require the signed permit window at the destination's effect boundary."""
        require_permit_window(self.not_before, self.expires_at, read_clock(clock))


@dataclass(frozen=True)
class DispatchResult:
    """Stable result an idempotent adapter returns for one idempotency key."""

    producer_id: str
    receipt_type: EffectReceiptType
    observed_at: str
    external_reference_digest: str
    result_digest: str

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "producer_id", require_string(self.producer_id, "producer_id"))
            parse_utc_second(self.observed_at, "observed_at")
            object.__setattr__(
                self,
                "external_reference_digest",
                require_digest(self.external_reference_digest, "external_reference_digest"),
            )
            object.__setattr__(
                self, "result_digest", require_digest(self.result_digest, "result_digest")
            )
        except Exception as exc:
            raise EffectValidationError(str(exc)) from exc
        if not isinstance(self.receipt_type, EffectReceiptType):
            raise EffectValidationError("receipt_type must be an EffectReceiptType")


class EffectAdapter(Protocol):
    """Credential-holding adapter with an atomic deadline and idempotency boundary.

    A new effect must start inside the request window, measured by a trusted
    destination clock. Local destinations can check with request.require_open
    in their guarded operation. Remote destinations must enforce the window
    as part of the side-effect request.
    """

    @property
    def adapter_id(self) -> str: ...

    @property
    def enforces_permit_window(self) -> bool: ...

    def dispatch(self, request: DispatchRequest) -> DispatchResult: ...


@runtime_checkable
class RecoverableEffectAdapter(EffectAdapter, Protocol):
    """Read a result for the exact request without creating an effect."""

    def lookup(self, request: DispatchRequest) -> DispatchResult | None: ...


@dataclass(frozen=True)
class ExecutionOutcome:
    """Authenticated result returned by the trusted executor."""

    permit: ExecutionPermitV1
    outbox: OutboxRecord
    receipt: EffectReceiptV1
    receipt_envelope: bytes
    verified_permit_key_ids: tuple[str, ...]
    replayed: bool


@dataclass(frozen=True)
class UnresolvedExecution:
    """A durable dispatch intent whose outcome is not yet known."""

    status: ClassVar[Literal["unknown"]] = "unknown"
    permit: ExecutionPermitV1
    outbox: OutboxRecord
    verified_permit_key_ids: tuple[str, ...]


class TrustedExecutor:
    """Verify, atomically consume, dispatch, and attest one exact action."""

    def __init__(
        self,
        *,
        audience: str,
        store: SqlitePermitStore,
        permit_keys: VerificationKeyProvider,
        receipt_keys: VerificationKeyProvider,
        receipt_signer: Signer,
        adapter: EffectAdapter,
        state_provider: StateProvider,
    ) -> None:
        try:
            self._audience = require_string(audience, "audience")
            require_string(adapter.adapter_id, "adapter.adapter_id")
            require_string(receipt_signer.key_id, "receipt_signer.key_id")
            require_string(receipt_signer.algorithm, "receipt_signer.algorithm")
        except Exception as exc:
            raise EffectExecutionError(str(exc)) from exc
        if not isinstance(store, SqlitePermitStore):
            raise EffectExecutionError("store must be a SqlitePermitStore")
        if receipt_keys.public_key(receipt_signer.key_id, receipt_signer.algorithm) is None:
            raise EffectExecutionError("receipt signer is absent from receipt verification keys")
        self._store = store
        self._permit_keys = permit_keys
        self._receipt_keys = receipt_keys
        self._receipt_signer = receipt_signer
        self._adapter = adapter
        self._state_provider = state_provider

    @staticmethod
    def _effect_id(permit: ExecutionPermitV1) -> str:
        return "eff_" + permit.digest.removeprefix("sha256:")[:32]

    @staticmethod
    def _receipt_id(outbox: OutboxRecord, result: DispatchResult) -> str:
        identity = sha256_digest(
            f"{outbox.outbox_id}\n{result.result_digest}\n{result.receipt_type.value}".encode()
        )
        return "er_" + identity.removeprefix("sha256:")[:32]

    def _verify_stored_receipt(
        self, envelope: bytes, permit: ExecutionPermitV1, outbox_id: str
    ) -> EffectReceiptV1:
        try:
            receipt = verify_effect_receipt(envelope, keys=self._receipt_keys).receipt
        except EffectValidationError as exc:
            raise EffectExecutionError(f"stored effect receipt is invalid: {exc}") from exc
        if (
            receipt.effect_id != self._effect_id(permit)
            or receipt.semantic_digest != permit.semantic_digest
            or receipt.authorization_envelope_digest != permit.authorization_envelope_digest
            or receipt.permit_digest != permit.digest
            or receipt.outbox_id != outbox_id
        ):
            raise EffectExecutionError("stored effect receipt does not bind the exact execution")
        return receipt

    def _stored_outcome(
        self,
        *,
        permit: ExecutionPermitV1,
        outbox: OutboxRecord,
        verified_key_ids: tuple[str, ...],
        replayed: bool = True,
    ) -> ExecutionOutcome:
        if outbox.receipt_envelope is None:
            raise EffectExecutionError(
                "dispatched outbox is missing its effect receipt",
                reason=EffectReason.OUTBOX_MISSING,
            )
        receipt = self._verify_stored_receipt(outbox.receipt_envelope, permit, outbox.outbox_id)
        if (
            receipt.result_digest != outbox.response_digest
            or receipt.external_reference_digest != outbox.external_reference_digest
            or (receipt.receipt_type.is_terminal and outbox.status is not OutboxStatus.DISPATCHED)
        ):
            raise EffectExecutionError("stored effect receipt does not match its outbox")
        previous_digest = None
        if outbox.previous_receipt_envelope is not None:
            previous = self._verify_stored_receipt(
                outbox.previous_receipt_envelope, permit, outbox.outbox_id
            )
            if previous.receipt_type.is_terminal or not receipt.receipt_type.is_terminal:
                raise EffectExecutionError("stored effect receipt has an invalid predecessor")
            previous_digest = previous.digest
        if receipt.previous_receipt_digest != previous_digest:
            raise EffectExecutionError("stored receipt does not match its signed predecessor")
        return ExecutionOutcome(
            permit=permit,
            outbox=outbox,
            receipt=receipt,
            receipt_envelope=outbox.receipt_envelope,
            verified_permit_key_ids=verified_key_ids,
            replayed=replayed,
        )

    def _record_result(
        self,
        result: DispatchResult,
        permit: ExecutionPermitV1,
        outbox: OutboxRecord,
        previous: ExecutionOutcome | None,
        verified_key_ids: tuple[str, ...],
        created: bool,
    ) -> ExecutionOutcome:
        terminal = result.receipt_type.is_terminal
        if previous is not None and not terminal:
            return previous
        # Only the first provisional receipt and its terminal successor are recorded.
        # If another executor records the provisional receipt first, bind it on retry.
        for _ in range(2):
            receipt = EffectReceiptV1(
                receipt_id=self._receipt_id(outbox, result),
                receipt_type=result.receipt_type,
                effect_id=self._effect_id(permit),
                semantic_digest=permit.semantic_digest,
                authorization_envelope_digest=permit.authorization_envelope_digest,
                permit_digest=permit.digest,
                outbox_id=outbox.outbox_id,
                producer_id=result.producer_id,
                observed_at=result.observed_at,
                external_reference_digest=result.external_reference_digest,
                result_digest=result.result_digest,
                previous_receipt_digest=previous.receipt.digest if previous is not None else None,
            )
            envelope = sign_effect_receipt(receipt, self._receipt_signer)
            saved = self._store._record_observation(
                outbox.outbox_id,
                response_digest=result.result_digest,
                dispatched_at=result.observed_at,
                external_reference_digest=result.external_reference_digest,
                receipt_envelope=envelope,
                terminal=terminal,
                expected_previous=previous.receipt_envelope if previous is not None else None,
            )
            outcome = self._stored_outcome(
                permit=permit,
                outbox=saved,
                verified_key_ids=verified_key_ids,
                replayed=not created or saved.receipt_envelope != envelope,
            )
            if not terminal:
                return outcome
            if not outcome.receipt.receipt_type.is_terminal:
                previous = outcome
                continue
            if (
                outcome.receipt.receipt_type != result.receipt_type
                or outcome.receipt.producer_id != result.producer_id
                or outcome.receipt.observed_at != result.observed_at
                or outcome.receipt.external_reference_digest != result.external_reference_digest
                or outcome.receipt.result_digest != result.result_digest
            ):
                raise EffectExecutionError(
                    "conflicting terminal effect observation", reason=EffectReason.RECEIPT_CONFLICT
                )
            return outcome
        raise EffectExecutionError(
            "provisional receipt changed during promotion", reason=EffectReason.RECEIPT_CONFLICT
        )

    def execute(
        self,
        *,
        signed_permit: bytes,
        semantics: ActionSemanticsV1,
    ) -> ExecutionOutcome | UnresolvedExecution:
        """Redeem a fresh permit or recover its exact, already-redeemed intent."""

        verified = verify_permit_binding(
            signed_permit,
            keys=self._permit_keys,
            semantics=semantics,
            expected_audience=self._audience,
        )
        permit = verified.permit
        self._store.register(permit)
        outbox, created = self._store._consume_or_recover(
            permit,
            audience=self._audience,
            dispatch_payload=semantics.to_bytes(),
            state_provider=self._state_provider,
            can_dispatch=getattr(self._adapter, "enforces_permit_window", False) is True,
        )
        previous = None
        if outbox.receipt_envelope is not None or outbox.status is OutboxStatus.DISPATCHED:
            previous = self._stored_outcome(
                permit=permit,
                outbox=outbox,
                verified_key_ids=verified.verified_key_ids,
            )
            if previous.receipt.receipt_type.is_terminal:
                return previous

        request = DispatchRequest(
            outbox_id=outbox.outbox_id,
            idempotency_key=outbox.idempotency_key,
            payload=outbox.dispatch_payload,
            payload_digest=outbox.payload_digest,
            semantic_digest=permit.semantic_digest,
            permit_digest=permit.digest,
            not_before=permit.not_before,
            expires_at=permit.expires_at,
        )
        if created:
            self._store._require_open_for_dispatch(permit)
        operation = "dispatch" if created else "lookup"
        try:
            if created:
                result: DispatchResult | None = self._adapter.dispatch(request)
            else:
                lookup = getattr(self._adapter, "lookup", None)
                result = lookup(request) if callable(lookup) else None
        except PermitError:
            raise
        except Exception as exc:
            reason = EffectReason.DISPATCH_FAILED if created else EffectReason.LOOKUP_FAILED
            raise EffectExecutionError(
                f"adapter {operation} failed for durable outbox {outbox.outbox_id}: {exc}",
                reason=reason,
            ) from exc
        if result is None and not created:
            if previous is not None:
                return previous
            return UnresolvedExecution(permit, outbox, verified.verified_key_ids)
        if not isinstance(result, DispatchResult):
            raise EffectExecutionError(
                "effect adapter returned a non-DispatchResult",
                reason=EffectReason.INVALID_OBSERVATION,
            )
        return self._record_result(
            result, permit, outbox, previous, verified.verified_key_ids, created
        )

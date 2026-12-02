"""Errors raised at the trusted effect boundary."""

from enum import StrEnum
from typing import ClassVar

from veridian.core.exceptions import VeridianError


class EffectReason(StrEnum):
    """Stable reason codes for effect and permit transition failures."""

    EFFECT_FAILURE = "effect_failure"
    INVALID_OBSERVATION = "invalid_observation"
    INVALID_PERMIT = "invalid_permit"
    CLOCK_UNAVAILABLE = "clock_unavailable"
    FRESHNESS_UNAVAILABLE = "freshness_unavailable"
    AUDIENCE_MISMATCH = "audience_mismatch"
    ACTION_MISMATCH = "action_mismatch"
    STATE_STALE = "state_stale"
    POLICY_STALE = "policy_stale"
    NOT_YET_VALID = "permit_not_yet_valid"
    EXPIRED = "permit_expired"
    REVOKED = "permit_revoked"
    NOT_REGISTERED = "permit_not_registered"
    ALREADY_REDEEMED = "permit_already_redeemed"
    REGISTRATION_CONFLICT = "registration_conflict"
    REVOCATION_CONFLICT = "revocation_conflict"
    REPLAY_CONFLICT = "permit_replay_conflict"
    DEADLINE_UNSUPPORTED = "dispatch_deadline_unsupported"
    DISPATCH_FAILED = "dispatch_failed"
    LOOKUP_FAILED = "lookup_failed"
    RECEIPT_CONFLICT = "receipt_conflict"
    OUTBOX_MISSING = "outbox_missing"


class EffectError(VeridianError):
    """Base class for effect authorization and execution failures."""

    _default_reason: ClassVar[EffectReason] = EffectReason.EFFECT_FAILURE

    def __init__(self, message: str, *, reason: EffectReason | None = None) -> None:
        super().__init__(message)
        self.reason = self._default_reason if reason is None else reason


class EffectValidationError(EffectError):
    """An effect event or trajectory violates the versioned protocol."""

    _default_reason = EffectReason.INVALID_OBSERVATION


class EffectExecutionError(EffectError):
    """The trusted executor could not dispatch or record an effect."""


class PermitError(EffectError):
    """A permit cannot be issued, validated, or redeemed."""

    _default_reason = EffectReason.INVALID_PERMIT


class PermitReplayError(PermitError):
    """A single-use permit was already redeemed."""

    _default_reason = EffectReason.REPLAY_CONFLICT

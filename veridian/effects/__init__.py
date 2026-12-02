"""Trusted side-effect authorization, execution, and audit primitives."""

from ._attestation import (
    VerifiedEffectReceipt,
    VerifiedExecutionPermit,
    sign_effect_receipt,
    sign_execution_permit,
    verify_effect_receipt,
    verify_execution_permit,
    verify_permit_binding,
)
from ._errors import (
    EffectError,
    EffectExecutionError,
    EffectReason,
    EffectValidationError,
    PermitError,
    PermitReplayError,
)
from ._events import EffectEventType, EffectEventV1, EffectState, EffectStatus, reduce_effects
from ._executor import (
    DispatchRequest,
    DispatchResult,
    EffectAdapter,
    ExecutionOutcome,
    RecoverableEffectAdapter,
    TrustedExecutor,
    UnresolvedExecution,
)
from ._freshness import Clock, StateProvider
from ._permit import ExecutionPermitV1
from ._receipt import EffectReceiptType, EffectReceiptV1
from ._store import OutboxRecord, OutboxStatus, SqlitePermitStore

__all__ = [
    "Clock",
    "DispatchRequest",
    "DispatchResult",
    "EffectAdapter",
    "EffectError",
    "EffectExecutionError",
    "EffectEventType",
    "EffectEventV1",
    "EffectReason",
    "EffectReceiptType",
    "EffectReceiptV1",
    "EffectState",
    "EffectStatus",
    "EffectValidationError",
    "ExecutionPermitV1",
    "ExecutionOutcome",
    "OutboxRecord",
    "OutboxStatus",
    "PermitError",
    "PermitReplayError",
    "RecoverableEffectAdapter",
    "SqlitePermitStore",
    "StateProvider",
    "TrustedExecutor",
    "UnresolvedExecution",
    "VerifiedEffectReceipt",
    "VerifiedExecutionPermit",
    "reduce_effects",
    "sign_effect_receipt",
    "sign_execution_permit",
    "verify_effect_receipt",
    "verify_execution_permit",
    "verify_permit_binding",
]

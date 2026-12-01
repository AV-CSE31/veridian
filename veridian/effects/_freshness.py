"""Trusted sources configured by the host at the redemption boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from veridian.assurance import AssuranceError
from veridian.assurance._model import parse_utc_second

from ._errors import EffectReason, PermitError

if TYPE_CHECKING:
    from ._permit import ExecutionPermitV1


class Clock(Protocol):
    """Return the current UTC time as a canonical, second-precision timestamp."""

    def __call__(self) -> str: ...


class StateProvider(Protocol):
    """Read current state and policy digests together from a trusted source."""

    def __call__(self, permit: ExecutionPermitV1, /) -> tuple[str, str]: ...


def system_clock() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_clock(clock: Clock) -> str:
    """Read the trusted clock and fail closed on an unavailable timestamp."""
    try:
        timestamp = clock()
        parse_utc_second(timestamp, "trusted_clock")
    except Exception as exc:
        raise PermitError(
            "trusted clock is unavailable", reason=EffectReason.CLOCK_UNAVAILABLE
        ) from exc
    return timestamp


def require_permit_window(not_before: str, expires_at: str, verified_at: str) -> None:
    try:
        now = parse_utc_second(verified_at, "verified_at")
        start = parse_utc_second(not_before, "permit.not_before")
        end = parse_utc_second(expires_at, "permit.expires_at")
    except AssuranceError as exc:
        raise PermitError(str(exc)) from exc
    if now < start:
        raise PermitError("permit is not yet valid", reason=EffectReason.NOT_YET_VALID)
    if now >= end:
        raise PermitError("permit has expired", reason=EffectReason.EXPIRED)

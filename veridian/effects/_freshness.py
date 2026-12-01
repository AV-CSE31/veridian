"""Trusted sources configured by the host at the redemption boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from ._permit import ExecutionPermitV1


class Clock(Protocol):
    """Return the current UTC time as a canonical, second-precision timestamp."""

    def __call__(self) -> str: ...


class StateProvider(Protocol):
    """Read current state and policy digests together from a trusted source."""

    def __call__(self, permit: ExecutionPermitV1, /) -> tuple[str, str]: ...


def system_clock() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

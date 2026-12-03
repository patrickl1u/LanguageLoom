"""Immutable capacity settings for bounded blocking work."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BlockingWorkConfig:
    """Per-process capacity for synchronous work offloaded from event loops."""

    max_workers: int
    max_pending: int

    def __post_init__(self) -> None:
        if self.max_workers <= 0:
            raise ValueError("max_workers must be positive")
        if self.max_pending < 0:
            raise ValueError("max_pending cannot be negative")


@dataclass(frozen=True)
class FairWorkConfig(BlockingWorkConfig):
    """Capacity for a lane with active and waiting per-user limits."""

    max_per_user: int
    max_pending_per_user: int = 1

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.max_per_user <= 0 or self.max_per_user > self.max_workers:
            raise ValueError("max_per_user must be between one and max_workers")
        if self.max_pending_per_user < 0:
            raise ValueError("max_pending_per_user cannot be negative")


@dataclass(frozen=True)
class LookupWorkConfig(FairWorkConfig):
    """Independent dictionary capacity and per-user fairness limits."""


@dataclass(frozen=True)
class ProviderWorkConfig(FairWorkConfig):
    """Capacity for network/model providers outside the dictionary lane."""


@dataclass(frozen=True)
class MutationWorkConfig(FairWorkConfig):
    """Capacity for user-owned Anki mutations."""

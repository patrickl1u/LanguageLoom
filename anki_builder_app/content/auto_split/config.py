"""Immutable operator-controlled availability for Auto-Split."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class AutoSplitExposureMode(StrEnum):
    """Closed operator-controlled audience for Auto-Split."""

    DISABLED = "disabled"
    ALLOWLIST = "allowlist"
    ALL_AUTHORIZED = "all_authorized"


@dataclass(frozen=True, slots=True)
class SenseAutoSplitConfig:
    enabled: bool
    allowed_user_ids: frozenset[int]
    ollama_base_url: str
    hanlp_model_path: Path | None
    cache_max_entries: int = 256
    exposure_mode: AutoSplitExposureMode = AutoSplitExposureMode.DISABLED
    max_pending: int = 2
    queue_timeout_seconds: float = 150.0
    execution_timeout_seconds: float = 65.0

    def allows_user(self, user_id: int | None) -> bool:
        """Check rollout audience after the caller authorizes the profile."""

        return self.enabled and user_id is not None and (
            self.exposure_mode is AutoSplitExposureMode.ALL_AUTHORIZED
            or (
                self.exposure_mode is AutoSplitExposureMode.ALLOWLIST
                and user_id in self.allowed_user_ids
            )
        )

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_user_ids", frozenset(self.allowed_user_ids))
        if not isinstance(self.exposure_mode, AutoSplitExposureMode):
            raise ValueError("Auto-Split exposure_mode is invalid")
        if self.cache_max_entries < 1:
            raise ValueError("Auto-Split cache_max_entries must be positive")
        if self.max_pending < 0:
            raise ValueError("Auto-Split max_pending cannot be negative")
        if self.queue_timeout_seconds <= 0:
            raise ValueError("Auto-Split queue timeout must be positive")
        if self.execution_timeout_seconds <= 0:
            raise ValueError("Auto-Split execution timeout must be positive")
        if self.enabled and not self.ollama_base_url.strip():
            raise ValueError(
                "SENSE_AUTO_SPLIT_OLLAMA_BASE_URL is required when Auto-Split is enabled"
            )
        if self.enabled and self.hanlp_model_path is None:
            raise ValueError(
                "SENSE_AUTO_SPLIT_HANLP_MODEL_PATH is required when Auto-Split is enabled"
            )
        if self.enabled and self.exposure_mode is AutoSplitExposureMode.DISABLED:
            raise ValueError(
                "enabled Auto-Split requires a non-disabled exposure mode"
            )
        if not self.enabled and self.exposure_mode is not AutoSplitExposureMode.DISABLED:
            raise ValueError("disabled Auto-Split cannot expose an audience")
        if (
            self.exposure_mode is AutoSplitExposureMode.ALLOWLIST
            and not self.allowed_user_ids
        ):
            raise ValueError("allowlisted Auto-Split requires at least one user")
        if (
            self.exposure_mode is AutoSplitExposureMode.ALL_AUTHORIZED
            and self.allowed_user_ids
        ):
            raise ValueError("all-authorized Auto-Split requires an empty allowlist")

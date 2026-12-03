"""Immutable configuration values for the Discord process adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DiscordRuntimeConfig:
    """Discord process identity and readiness publication settings."""

    release_revision: str
    readiness_file: Path

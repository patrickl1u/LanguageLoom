"""Discord runtime identity and Kubernetes readiness publication."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat


MAX_DISCORD_ACTIVITY_NAME_LENGTH = 128


@dataclass(frozen=True)
class DiscordRuntimeStatus:
    """User-visible identity for one running Discord bot process."""

    environment_name: str
    release_revision: str

    @property
    def short_revision(self) -> str:
        """Return a compact revision suitable for Discord activity text."""

        revision = self.release_revision.strip() or "development"
        return revision[:12]

    @property
    def has_release_revision(self) -> bool:
        """Return whether the image carries a deploy-specific revision."""

        return self.release_revision.strip().lower() not in {
            "",
            "development",
            "unknown",
        }

    @property
    def activity_name(self) -> str:
        """Return the bounded activity shown on the bot's Discord profile."""

        environment = self.environment_name.strip() or "unknown"
        if self.has_release_revision:
            suffix = f" | {self.short_revision} | ready"
        else:
            suffix = " | ready"
        environment_limit = (
            MAX_DISCORD_ACTIVITY_NAME_LENGTH - len(suffix)
        )
        return f"{environment[:environment_limit]}{suffix}"


class DiscordReadinessMarker:
    """Publish Discord gateway readiness through one atomic local file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def clear(self) -> None:
        """Remove a marker left by this process or an earlier container run."""

        self.path.unlink(missing_ok=True)

    def require_ready(self, expected: DiscordRuntimeStatus) -> None:
        """Require a bounded, regular marker for the exact expected runtime.

        A marker is process readiness, not a timestamp lease. The caller must
        separately establish that the container has not restarted or changed.
        Never include marker contents in a diagnostic.
        """

        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "rb") as marker:
                if not stat.S_ISREG(os.fstat(marker.fileno()).st_mode):
                    raise ValueError
                raw = marker.read(4097)
            if len(raw) > 4096:
                raise ValueError
            payload = json.loads(raw)
            if (
                not isinstance(payload, dict)
                or set(payload) != {"environment", "release_revision", "ready_at"}
                or payload["environment"] != expected.environment_name
                or payload["release_revision"] != expected.release_revision
                or not isinstance(payload["ready_at"], str)
                or datetime.fromisoformat(payload["ready_at"]).utcoffset() is None
            ):
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise ValueError(
                "Discord readiness marker is not ready for this runtime"
            ) from None

    def mark_ready(self, status: DiscordRuntimeStatus) -> None:
        """Atomically publish the current ready runtime identity."""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.tmp"
        )
        payload = {
            "environment": status.environment_name,
            "ready_at": datetime.now(timezone.utc).isoformat(),
            "release_revision": status.release_revision,
        }
        try:
            temporary_path.write_text(
                json.dumps(payload, separators=(",", ":"), sort_keys=True),
                encoding="utf-8",
            )
            temporary_path.replace(self.path)
        finally:
            temporary_path.unlink(missing_ok=True)

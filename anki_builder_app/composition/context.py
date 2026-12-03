"""Request context values passed into the Dishka request scope."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable

from anki_builder_app.anki_runtime import AnkiOperationPriority
from anki_builder_app.anki_runtime.admission import AnkiAdmissionProgress
from anki_builder_app.study_profiles.models import StudyProfileContext


@dataclass(frozen=True)
class AnkiRequestOperationIdentity:
    """Stable operation identity shared by one dependency-injection request."""

    operation_id: str


@dataclass(frozen=True)
class DiscordRequestContext:
    """Discord metadata needed to resolve profile-scoped dependencies."""

    user_id: int | None = None
    guild_id: int | None = None
    channel_id: int | None = None
    profile_id: str | None = None
    request_id: str | None = None
    operation_name: str = "discord_request"
    operation_priority: AnkiOperationPriority = AnkiOperationPriority.INTERACTIVE
    admission_wait_enabled: bool = False
    admission_progress: Callable[[AnkiAdmissionProgress], None] | None = None

    def to_profile_context(self) -> StudyProfileContext:
        """Return the profile resolver context for this Discord request."""

        return StudyProfileContext(
            user_id=self.user_id,
            guild_id=self.guild_id,
            channel_id=self.channel_id,
            profile_id=self.profile_id,
        )

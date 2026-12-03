"""Profile-scoped Anki readiness status operation."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.models import StudyProfile


@dataclass(frozen=True)
class AnkiStatusWorkflow:
    """Check AnkiConnect readiness for one resolved study profile."""

    profile: StudyProfile
    repository: AnkiNoteRepository

    def check_status(self) -> str:
        """Return a human-readable Anki status message."""

        self.repository.ensure_ready()
        version = self.repository.version()
        return (
            f"AnkiConnect: ok (v{version})\n"
            f"Profile: {self.profile.display_name} ({self.profile.profile_id})\n"
            f"Write deck: {self.profile.deck_name}\n"
            f"Lookup deck: {self.profile.resolved_lookup_deck_name}\n"
            f"Model: {self.profile.model_name}"
        )

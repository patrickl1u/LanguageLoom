"""Trusted administrator access to the shared study-target lifecycle."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.study_targets.lifecycle import (
    DeletedStudyTarget,
    StudyTargetLifecycleService,
)

from .actor import AdministrationActor
from .errors import (
    AdministrationConflictError,
    AdministrationForbiddenError,
    AdministrationNotFoundError,
)


@dataclass(frozen=True, slots=True)
class TargetAdministrationService:
    """Delete another user's target metadata without touching Anki content."""

    lifecycle: StudyTargetLifecycleService

    def delete(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        target_id: str,
    ) -> DeletedStudyTarget:
        try:
            return self.lifecycle.delete_target_as_admin(
                administrator_discord_user_id=actor.user_id,
                operator_session=actor.session_fingerprint,
                owner_discord_user_id=subject_discord_user_id,
                target_id=target_id,
            )
        except LookupError as exc:
            raise AdministrationNotFoundError(str(exc)) from exc
        except PermissionError as exc:
            raise AdministrationForbiddenError(str(exc)) from exc
        except ValueError as exc:
            raise AdministrationConflictError(str(exc)) from exc

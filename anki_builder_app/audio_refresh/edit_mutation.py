"""Preserve manual audio before writes and record confirmed origins afterward.

The measured card-provider assembly remains unchanged. This feature is injected
by its own provider, following the manual editor's existing override boundary.
"""

from dataclasses import dataclass
import logging
from pathlib import Path

from anki_builder_app.deck_content.mutation_results import EditMutationResult, MutationIdentity
from anki_builder_app.deck_content.workflows.editing.note_mutation import EditNoteMutationService
from anki_builder_app.deck_content.workflows.note_state import NoteEditState

from .provenance_port import AudioProvenanceRecorder

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProvenanceEditNoteMutationService(EditNoteMutationService):
    audio_provenance: AudioProvenanceRecorder

    def update_fields(
        self, state: NoteEditState, fields: dict[str, str],
        media_paths: list[Path] | None = None, sync: bool = True, *,
        mutation_identity: MutationIdentity, audio_origin: str = "generated",
    ) -> EditMutationResult:
        if (
            audio_origin != "generated" and media_paths
            and self.repository.profile.language_pack_id == "chinese"
            and self.repository.profile.owner_user_id is not None
        ):
            if self.repository.operation_context is None:
                raise ValueError("Manual audio preservation requires its bound operation.")
            if state.profile_id and state.profile_id != self.repository.profile.profile_id:
                raise ValueError("Manual audio profile does not match its write.")
            self.audio_provenance.prepare_manual_audio(
                profile=self.repository.profile, operation=self.repository.operation_context,
                note_id=state.note_id, fields=fields, paths=media_paths,
                mutation_identity=mutation_identity,
            )
        result = super().update_fields(
            state, fields, media_paths, sync, mutation_identity=mutation_identity,
            audio_origin=audio_origin,
        )
        if sync and media_paths and self.repository.operation_context is not None:
            try:
                if state.profile_id and state.profile_id != self.repository.profile.profile_id:
                    raise ValueError("Audio provenance profile does not match its write.")
                self.audio_provenance.record_updated_audio(
                    profile=self.repository.profile, operation=self.repository.operation_context,
                    note_id=state.note_id, state_fields=state.fields, fields=fields,
                    paths=media_paths, mutation=result.mutation, origin=audio_origin,
                )
            except Exception as error:
                # Anki has already committed. A metadata error must not invite
                # the caller to repeat its known persistent write.
                LOGGER.warning("Audio provenance unavailable failure_type=%s", type(error).__name__)
        return result

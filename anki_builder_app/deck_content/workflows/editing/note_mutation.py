"""Optimistic note mutation and synchronization operations."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    EditMutationResult,
    MutationIdentity,
    MutationResult,
    MutationSyncCoordinator,
    MutationWriteGuard,
    armed_mutation,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository

from .media import image_field_html, require_edit_media


@dataclass(frozen=True)
class EditNoteMutationService:
    """Persist note fields, media, tags, and sync through one repository."""

    repository: AnkiNoteRepository
    sync_coordinator: MutationSyncCoordinator

    def update_fields(
        self,
        state: NoteEditState,
        fields: dict[str, str],
        media_paths: list[Path] | None = None,
        sync: bool = True,
        *,
        mutation_identity: MutationIdentity,
        audio_origin: str = "generated",
    ) -> EditMutationResult:
        require_edit_media(media_paths or [])
        pre_sync = self.sync_coordinator.preflight(self.repository)
        self.repository.ensure_note_revision(state.note_id, state.revision)
        mutation = armed_mutation(
            mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            self.repository,
            mutation,
            error_factory=lambda completed: EditMutationRecoveryRequiredError(
                EditMutationResult(fields=dict(fields), mutation=completed)
            ),
        )
        if media_paths:
            for path in media_paths:
                mutation_guard.run(
                    partial(self.repository.store_media_path, path),
                    may_write=True,
                )
        state.revision = mutation_guard.run(
            lambda: self.repository.update_note_fields_after_revision_check(
                state.note_id,
                fields,
                expected_revision=state.revision,
            ),
            may_write=True,
        )
        state.fields.update(fields)
        mutation = mutation_guard.mutation
        if sync:
            mutation = self.complete(mutation)
        return EditMutationResult(fields=dict(fields), mutation=mutation)

    def update_image_field(
        self,
        state: NoteEditState,
        field_name: str,
        filename: str,
        image_data: bytes,
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        pre_sync = self.sync_coordinator.preflight(self.repository)
        self.repository.ensure_note_revision(state.note_id, state.revision)
        field_html = image_field_html(filename)
        data = base64.b64encode(image_data).decode("ascii")
        fields = {field_name: field_html}
        mutation = armed_mutation(
            mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            self.repository,
            mutation,
            error_factory=lambda completed: EditMutationRecoveryRequiredError(
                EditMutationResult(fields=fields, mutation=completed)
            ),
        )
        mutation_guard.run(
            lambda: self.repository.store_media_data(filename, data),
            may_write=True,
        )
        state.revision = mutation_guard.run(
            lambda: self.repository.update_note_fields_after_revision_check(
                state.note_id,
                fields,
                expected_revision=state.revision,
            ),
            may_write=True,
        )
        state.fields[field_name] = field_html
        mutation = self.complete(mutation_guard.mutation)
        return EditMutationResult(
            fields=fields,
            mutation=mutation,
        )

    def add_tags(
        self,
        state: NoteEditState,
        tags: list[str],
        sync: bool = True,
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        """Add tags through the same armed edit boundary as field writes."""

        pre_sync = self.sync_coordinator.preflight(self.repository)
        self.repository.ensure_note_revision(state.note_id, state.revision)
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            self.repository,
            armed_mutation(mutation_identity, pre_sync=pre_sync),
            error_factory=lambda completed: EditMutationRecoveryRequiredError(
                EditMutationResult(fields={}, mutation=completed)
            ),
        )
        state.revision = mutation_guard.run(
            lambda: self.repository.add_tags_after_revision_check(
                state.note_id,
                tags,
                expected_revision=state.revision,
            ),
            may_write=True,
        )
        mutation = mutation_guard.mutation
        if sync:
            mutation = self.complete(mutation)
        return EditMutationResult(fields={}, mutation=mutation)

    def block(
        self,
        mutation: MutationResult,
        *,
        fields: dict[str, str],
        cause: Exception,
    ) -> EditMutationResult:
        """Durably block a compound edit that already made its first write."""

        error_text = (
            "Anki write may have partially committed; recovery required "
            f"({type(cause).__name__})"
        )
        return EditMutationResult(
            fields=dict(fields),
            mutation=self.sync_coordinator.block(
                self.repository,
                mutation,
                error_text=error_text,
            ),
        )

    def sync(self, *, mutation_identity: MutationIdentity) -> MutationResult:
        pre_sync = self.sync_coordinator.preflight(self.repository)
        mutation = self.sync_coordinator.arm(
            self.repository,
            armed_mutation(mutation_identity, pre_sync=pre_sync),
        )
        return self.complete(mutation)

    def complete(self, mutation: MutationResult) -> MutationResult:
        """Complete one already-started compound edit mutation."""

        return self.sync_coordinator.complete(self.repository, mutation)

"""Short, background-priority Anki critical sections for audio refresh."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from functools import partial

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory, AnkiOperationAccessMode, AnkiOperationContext,
    AnkiOperationPriority, AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.mutation_postconditions import build_note_cards_postcondition
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, MutationResult, MutationWriteGuard, armed_mutation,
)
from anki_builder_app.deck_content.templates import CardTemplate, CardTemplateRegistry
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.users.models import AnkiAccount

from .models import AudioRefreshJob, AudioRefreshStoppedError
from .sync import AudioRefreshPostWriteSyncCoordinator


@dataclass(frozen=True)
class AudioRefreshNote:
    """One read snapshot. It is never persisted in progress or diagnostics."""

    state: NoteEditState
    template: CardTemplate


@dataclass(frozen=True)
class GatewayAudioRefreshRuntime:
    gateway: AnkiGatewayClientFactory
    profiles: StudyProfileRepository
    settings: ProfileSettingsService
    templates: CardTemplateRegistry
    unit_of_work: CanonicalUnitOfWorkFactory
    audit: AuditEventSink
    sync_after_write: bool

    def binding(self, job: AudioRefreshJob) -> tuple[StudyProfile, AnkiAccount]:
        """Recheck the captured physical account/target without opening Anki."""
        snap = job.snapshot
        profile = self.profiles.profile_by_id(snap.profile_id)
        with self.unit_of_work.open() as work:
            user = work.identities.user_by_id(snap.app_user_id)
            target = work.targets.target_by_id(snap.profile_id)
            account = work.accounts.account_for_user(snap.app_user_id)
            if (
                profile is None or user is None or user.status != "active"
                or target is None or not target.enabled or target.app_user_id != snap.app_user_id
                or account is None or account.registration_status != "registered"
                or account.account_id != snap.account_id
                or account.anki_runtime_id != snap.runtime_id
                or account.anki_profile_name != snap.anki_profile_name
                or profile.anki_runtime_id != snap.runtime_id
                or profile.deck_name != snap.deck_name or profile.model_name != snap.model_name
                or profile.card_template_id != snap.card_template_id
                or profile.language_pack_id != snap.language_pack_id
            ):
                raise AudioRefreshStoppedError("account_binding_changed")
        if self.settings.read(profile).voice_id != snap.voice_id:
            raise AudioRefreshStoppedError("voice_changed")
        return profile, account

    @contextmanager
    def repository(
        self, job: AudioRefreshJob, *, operation_id: str, read_only: bool,
    ) -> Iterator[AnkiNoteRepository]:
        profile, account = self.binding(job)
        template = self.templates.get(job.snapshot.card_template_id)
        operation = AnkiOperationContext(
            operation_id=operation_id,
            operation_name="audio_refresh_read" if read_only else "audio_refresh_commit",
            runtime_id=job.snapshot.runtime_id,
            profile_name=job.snapshot.anki_profile_name,
            account_id=job.snapshot.account_id,
            app_user_id=job.snapshot.app_user_id,
            actor_user_id=profile.owner_user_id,
            profile_id=job.snapshot.profile_id,
            priority=AnkiOperationPriority.BACKGROUND,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            access_mode=AnkiOperationAccessMode.READ_ONLY if read_only else AnkiOperationAccessMode.NORMAL,
            profile_sync_state=account.required_sync_state(),
        )
        context = AuditContext(
            operation_id=operation_id, profile_id=profile.profile_id,
            actor_user_id=profile.owner_user_id, subject_user_id=profile.owner_user_id,
        )
        with self.gateway.open_session(operation) as client:
            yield AnkiNoteRepository(
                profile=profile, client=client, required_fields=template.required_fields,
                note_key_field=template.note_key_field, audit_logger=self.audit,
                audit_context=context, operation_id=operation_id,
                operation_context=operation, sync_after_write=self.sync_after_write,
            )

    def inventory(self, job: AudioRefreshJob) -> list[int]:
        with self.repository(job, operation_id=new_operation_id(), read_only=True) as repository:
            return repository.find_note_ids_in_deck(job.snapshot.deck_name)

    def read(self, job: AudioRefreshJob, note_id: int) -> AudioRefreshNote:
        with self.repository(job, operation_id=new_operation_id(), read_only=True) as repository:
            if not repository.note_id_in_deck(note_id, job.snapshot.deck_name):
                raise AnkiConflictError("refresh note is outside the captured deck")
            rows = repository.notes_info([note_id])
            row = next((row for row in rows if row.get("noteId") == note_id), None)
            if row is None or row.get("modelName") != job.snapshot.model_name:
                raise AnkiConflictError("refresh note no longer matches its captured model")
            fields = {name: str(value["value"]) for name, value in row["fields"].items()}
            template = self.templates.get(job.snapshot.card_template_id)
            state = NoteEditState.from_template(
                note_id=note_id, fields=fields, revision=note_revision_from_info(row),
                card_template=template, profile_id=job.snapshot.profile_id,
            )
            return AudioRefreshNote(state, template)

    def commit(
        self, job: AudioRefreshJob, note: AudioRefreshNote, *,
        updates: Mapping[str, str], media: tuple[Path, ...], mutation_id: str,
        before_write: Callable[[], None],
    ) -> MutationResult:
        """Keep the ordinary preflight, intent, revision and sync contracts intact."""
        allowed_fields = {note.template.word_audio_field, note.template.sentence_audio_field} - {None}
        if not updates or not set(updates).issubset(allowed_fields):
            raise ValueError("audio refresh may change only the template audio fields")
        if any(not value.strip() for value in updates.values()):
            raise ValueError("audio refresh cannot clear existing audio")
        if any(not path.is_file() or path.stat().st_size == 0 for path in media):
            raise ValueError("audio refresh requires nonempty prepared media")
        with self.repository(job, operation_id=mutation_id, read_only=False) as repository:
            coordinator = AudioRefreshPostWriteSyncCoordinator(
                self.unit_of_work, job.snapshot.app_user_id, "audio_refresh_commit",
            )
            preflight = coordinator.preflight(repository)
            if not repository.note_id_in_deck(note.state.note_id, job.snapshot.deck_name):
                raise AnkiConflictError("refresh note left the captured deck")
            repository.ensure_note_revision(note.state.note_id, note.state.revision)
            before_write()
            guard = MutationWriteGuard(
                coordinator, repository,
                armed_mutation(MutationIdentity(mutation_id), pre_sync=preflight),
            )
            for path in media:
                guard.run(partial(repository.store_media_path, path), may_write=True)
            guard.run(
                lambda: repository.update_note_fields_after_revision_check(
                    note.state.note_id, dict(updates), expected_revision=note.state.revision,
                ),
                may_write=True,
            )
            postcondition = build_note_cards_postcondition(
                repository.profile, note_key_field=note.template.note_key_field,
                targets=((note.state.note_id, note.state.note_key, True, updates),),
                # A note can have cards in several child decks. Membership was
                # checked above; this operation never moves a card.
                expected_deck_names={note.state.note_id: None},
            )
            return coordinator.complete_background(repository, guard.mutation, postcondition=postcondition)

    def media_digest(self, job: AudioRefreshJob, filename: str) -> str | None:
        """Read only a specifically recognized file when provenance needs proof."""
        import base64
        import hashlib

        if Path(filename).name != filename or not filename:
            return None
        with self.repository(job, operation_id=new_operation_id(), read_only=True) as repository:
            encoded = repository.client.invoke("retrieveMediaFile", {"filename": filename})
        if not isinstance(encoded, str) or len(encoded) > 32 * 1024 * 1024:
            return None
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            return None
        return hashlib.sha256(data).hexdigest() if data else None

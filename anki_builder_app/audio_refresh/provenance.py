"""Durably guard manual audio and record confirmed edits without spoken content."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.models import AudioRole
from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.deck_content.mutation_results import MutationCommitState, MutationIdentity, MutationResult
from anki_builder_app.deck_content.templates import CardTemplateRegistry
from anki_builder_app.deck_content.workflows.editing.media import parse_sound_filename
from anki_builder_app.languages import LanguagePackRegistry
from anki_builder_app.libs.tts.indextts import IndexTtsBackend
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.models import StudyProfile

from .models import AudioRecording, AudioRefreshSnapshot
from .recognition import (
    audio_field_sha256, audio_media_sha256, recognize_audio, record_generated_audio, standard_audio_requests,
)


@dataclass(frozen=True)
class SqliteAudioProvenanceRecorder:
    unit_of_work: CanonicalUnitOfWorkFactory
    templates: CardTemplateRegistry
    languages: LanguagePackRegistry
    index_backend: IndexTtsBackend
    settings: ProfileSettingsService
    profiles: StudyProfileRepository

    def prepare_manual_audio(
        self, *, profile: StudyProfile, operation: AnkiOperationContext,
        note_id: int, fields: Mapping[str, str], paths: Sequence[Path],
        mutation_identity: MutationIdentity,
    ) -> None:
        """Durably preserve exact manual candidates before their first Anki write."""
        snapshot = self._snapshot(profile, operation)
        if snapshot is None:
            raise ValueError("Manual audio preservation requires a current bound target.")
        template = self.templates.get(profile.card_template_id)
        roles = {AudioRole.WORD: template.word_audio_field,
                 AudioRole.SENTENCE: template.sentence_audio_field}
        by_filename = {path.name: path for path in paths}
        recordings = {}
        for role, field_name in roles.items():
            if field_name is None or field_name not in fields:
                continue
            sound_field = fields[field_name]
            filename = parse_sound_filename(sound_field)
            path = by_filename.get(filename or "")
            if path is None:
                raise ValueError("Manual audio preservation requires complete media.")
            recordings[role.value] = AudioRecording(
                "manual", "manual-audio-v1", "", audio_field_sha256(sound_field),
                audio_media_sha256(path), "", mutation_identity.operation_id,
            )
        if recordings:
            with self.unit_of_work.open() as work:
                work.audio_refresh.prepare_manual_recordings(snapshot, note_id, recordings)

    def record_updated_audio(
        self, *, profile: StudyProfile, operation: AnkiOperationContext,
        note_id: int, state_fields: Mapping[str, str],
        fields: Mapping[str, str], paths: Sequence[Path], mutation: MutationResult, origin: str,
    ) -> None:
        if mutation.commit_state is not MutationCommitState.COMMITTED or not paths:
            return
        snapshot = self._snapshot(profile, operation)
        if snapshot is None:
            return
        template = self.templates.get(profile.card_template_id)
        roles = {AudioRole.WORD: template.word_audio_field,
                 AudioRole.SENTENCE: template.sentence_audio_field}
        if not any(field_name in fields for field_name in roles.values()):
            return
        values = template.parse_existing_fields(state_fields)
        requests = standard_audio_requests(
            self.languages.get(profile.language_pack_id), values,
            example_html=template.field_value(state_fields, template.example_field),
        )
        try:
            identity = self.index_backend.cache_identity()
        except (OSError, ValueError):
            identity = None
        recordings = {}
        by_filename = {path.name: path for path in paths}
        for role, field_name in roles.items():
            if field_name is None or field_name not in fields:
                continue
            sound_field = fields[field_name]
            filename = parse_sound_filename(sound_field)
            path = by_filename.get(filename or "")
            if path is None or not path.is_file() or path.stat().st_size == 0:
                continue
            digest = audio_media_sha256(path)
            request = requests.get(role)
            recognition = recognize_audio(request, sound_field, index_voice_identity=identity) if request else None
            if origin == "generated" and request is not None and recognition is not None and recognition.eligible:
                recordings[role.value] = record_generated_audio(
                    request, sound_field, voice_id=recognition.voice_id,
                    recipe_id=recognition.recipe_id, media_sha256=digest,
                    mutation_id=mutation.identity.operation_id,
                )
            else:
                # Unknown/manual shapes are deliberately not reconstructed from
                # card text. Persist only their exact current media identity.
                recordings[role.value] = AudioRecording(
                    "manual", "manual-audio-v1", "",
                    audio_field_sha256(sound_field), digest, "",
                    mutation.identity.operation_id,
                )
        if not recordings:
            return
        with self.unit_of_work.open() as work:
            work.audio_refresh.record_confirmed_recordings(snapshot, note_id, recordings)

    def _snapshot(self, profile: StudyProfile, operation: AnkiOperationContext) -> AudioRefreshSnapshot | None:
        """Bind observation to the physical collection that actually received the edit."""
        if (
            profile.language_pack_id != "chinese" or profile.owner_user_id is None
            or operation.app_user_id is None or operation.profile_id != profile.profile_id
        ):
            return None
        current_profile = self.profiles.profile_by_id(profile.profile_id)
        if current_profile is None or any(
            getattr(current_profile, name) != getattr(profile, name)
            for name in (
                "owner_user_id", "anki_runtime_id", "deck_name", "model_name",
                "language_pack_id", "card_template_id",
            )
        ):
            return None
        voice = self.settings.read(profile)
        with self.unit_of_work.open() as work:
            target = work.targets.target_by_id(profile.profile_id)
            if target is None or target.app_user_id is None or target.app_user_id != operation.app_user_id:
                return None
            account = work.accounts.account_for_user(target.app_user_id)
            if (
                account is None
                or target.anki_account_id != operation.account_id
                or account.account_id != operation.account_id
                or account.anki_runtime_id != operation.runtime_id
                or account.anki_profile_name != operation.profile_name
                or profile.anki_runtime_id != operation.runtime_id
            ):
                return None
            return AudioRefreshSnapshot(
                app_user_id=target.app_user_id, profile_id=profile.profile_id,
                account_id=account.account_id, runtime_id=account.anki_runtime_id,
                anki_profile_name=account.anki_profile_name, deck_name=profile.deck_name,
                model_name=profile.model_name, card_template_id=profile.card_template_id,
                voice_id=voice.voice_id, settings_revision=voice.revision,
            )

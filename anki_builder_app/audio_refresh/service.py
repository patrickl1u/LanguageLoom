"""Owner authorization and atomic start/stop for existing-note audio refresh."""

from dataclasses import dataclass

from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, voice_preset
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWorkFactory,
    ProfileSettingsReader,
    ProfileSettingsReadScope,
)
from anki_builder_app.study_profiles.models import StudyProfileContext
from anki_builder_app.study_profiles.preferences import ProfilePreferences
from anki_builder_app.study_profiles.projection import profile_from_target
from anki_builder_app.study_profiles.resolution import can_use_profile
from anki_builder_app.study_profiles.settings import ProfileSettings
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER

from .models import AudioRefreshJob, AudioRefreshSnapshot, StaleAudioRefreshRequestError
from .ports import AudioRefreshReader


@dataclass(frozen=True, slots=True)
class AudioRefreshService:
    """Explicit user starts; reads never claim work or call Anki/TTS."""

    unit_of_work: CanonicalUnitOfWorkFactory
    reader: ProfileSettingsReader
    repository: AudioRefreshReader

    def snapshot_for_owner(
        self, context: StudyProfileContext, *, expected_settings: ProfileSettings,
    ) -> AudioRefreshSnapshot:
        with self.reader.open() as work:
            return _snapshot(work, context, expected_settings)

    def start(
        self, context: StudyProfileContext, *, expected_settings: ProfileSettings,
        expected_snapshot: AudioRefreshSnapshot,
    ) -> AudioRefreshJob:
        with self.unit_of_work.open() as work:
            snapshot = _snapshot(work, context, expected_settings)
            if snapshot != expected_snapshot:
                raise StaleAudioRefreshRequestError(
                    "The profile, account, deck, or voice changed. Review the refresh again."
                )
            return work.audio_refresh.enqueue(snapshot)

    def status_for_owner(
        self, context: StudyProfileContext, job_id: str | None = None,
    ) -> AudioRefreshJob | None:
        with self.reader.open() as work:
            target = _owned_target(work, context)
            assert target.app_user_id is not None
            if job_id is None:
                return self.repository.latest_for_owner(target.app_user_id, target.target_id)
            job = self.repository.get_job(job_id)
            if job is not None:
                _require_job_owner(job, target)
            return job

    def cancel_for_owner(self, context: StudyProfileContext, job_id: str) -> AudioRefreshJob:
        with self.unit_of_work.open() as work:
            target = _owned_target(work, context)
            job = work.audio_refresh.get_job(job_id)
            if job is None:
                raise LookupError("The audio refresh was not found.")
            _require_job_owner(job, target)
            assert target.app_user_id is not None
            return work.audio_refresh.cancel(job_id, app_user_id=target.app_user_id)

    def retry_failed_for_owner(self, context: StudyProfileContext, job_id: str) -> AudioRefreshJob:
        with self.unit_of_work.open() as work:
            target = _owned_target(work, context)
            job = work.audio_refresh.get_job(job_id)
            if job is None:
                raise LookupError("The audio refresh was not found.")
            _require_job_owner(job, target)
            assert target.app_user_id is not None
            return work.audio_refresh.retry_failed(job_id, app_user_id=target.app_user_id)


def _require_job_owner(job: AudioRefreshJob, target: StudyTarget) -> None:
    if job.snapshot.app_user_id != target.app_user_id or job.snapshot.profile_id != target.target_id:
        raise PermissionError("This audio refresh belongs to another profile or owner.")


def _owned_target(work: ProfileSettingsReadScope, context: StudyProfileContext) -> StudyTarget:
    target = work.targets.target_by_id(context.profile_id or "")
    user = work.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, str(context.user_id))
    if target is None:
        raise LookupError("The personal profile is no longer available.")
    if user is None or user.status != "active" or target.app_user_id != user.id:
        raise PermissionError("Open audio refresh for your own personal profile.")
    profile = profile_from_target(target, identities=work.identities, accounts=work.accounts)
    if not can_use_profile(profile, context):
        raise PermissionError("This profile is unavailable in this context.")
    return target


def _snapshot(
    work: ProfileSettingsReadScope, context: StudyProfileContext, expected: ProfileSettings,
) -> AudioRefreshSnapshot:
    target = _owned_target(work, context)
    if not target.enabled or target.language_pack_id != "chinese":
        raise ValueError("Audio refresh requires an enabled personal Chinese profile.")
    assert target.app_user_id is not None
    account = work.accounts.account_for_user(target.app_user_id)
    if account is None or account.account_id != target.anki_account_id or account.registration_status != "registered":
        raise PermissionError("Connect this profile's Anki account before refreshing audio.")
    saved = work.profile_preferences.get(target.target_id)
    if saved is None:
        seed = work.voice_seeds.get(target.app_user_id, "zh")
        saved = ProfilePreferences(seed or CHINESE_DEFAULT_VOICE.preset_id)
    current = ProfileSettings(
        target.target_id, saved.voice_id, target.example_difficulty,
        saved.chinese_display, saved.revision,
    )
    if current != expected:
        raise StaleAudioRefreshRequestError("Settings changed. Review the saved voice before refreshing audio.")
    voice_preset(current.voice_id, "zh")
    return AudioRefreshSnapshot(
        app_user_id=target.app_user_id, profile_id=target.target_id,
        account_id=account.account_id, runtime_id=account.anki_runtime_id,
        anki_profile_name=account.anki_profile_name, deck_name=target.deck_name,
        model_name=target.model_name, card_template_id=target.card_template_id,
        voice_id=current.voice_id, settings_revision=current.revision,
    )

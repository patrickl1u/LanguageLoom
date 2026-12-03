"""Real canonical persistence with synthetic owners for refresh owner tests."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE
from anki_builder_app.audio_refresh.models import AudioRefreshCounts, AudioRefreshJob, AudioRefreshSnapshot
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository
from anki_builder_app.audio_refresh.service import AudioRefreshService
from anki_builder_app.persistence.unit_of_work import SqliteProfileSettingsReader
from anki_builder_app.study_profiles.models import StudyProfile, StudyProfileContext
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from tests.helpers.canonical_users import CanonicalUserAdapters, canonical_user_adapters


@dataclass
class RefreshClock:
    now: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@dataclass
class RefreshFixture:
    users: CanonicalUserAdapters
    repository: SqliteAudioRefreshRepository
    service: AudioRefreshService
    settings: ProfileSettingsService
    profile: StudyProfile
    context: StudyProfileContext
    clock: RefreshClock

    def start(self):
        expected = self.settings.read(self.profile)
        snapshot = self.service.snapshot_for_owner(self.context, expected_settings=expected)
        return self.service.start(self.context, expected_settings=expected, expected_snapshot=snapshot)


def refresh_fixture(path: Path) -> RefreshFixture:
    return refresh_fixture_for_users(canonical_user_adapters(path))


def refresh_fixture_for_users(users: CanonicalUserAdapters) -> RefreshFixture:
    profile = StudyProfile("refresh-one", "Personal Chinese", "primary", "Chinese", "Chinese JSON Vocab+++", owner_user_id=101)
    users.profile_repository().upsert_profile(profile)
    target = users.targets.target_by_id(profile.profile_id)
    assert target is not None and target.app_user_id is not None
    account = users.accounts.account_for_user(target.app_user_id)
    assert account is not None
    users.accounts.upsert_account(replace(account, registration_status="registered", registration_payload_json='{"syncKey":"synthetic"}'))
    reader = SqliteProfileSettingsReader(users.database)
    clock = RefreshClock()
    repository = SqliteAudioRefreshRepository(users.database, clock=clock)
    return RefreshFixture(
        users, repository, AudioRefreshService(users.unit_of_work, reader, repository),
        ProfileSettingsService(users.unit_of_work, reader), profile,
        StudyProfileContext(user_id=101, profile_id=profile.profile_id), clock,
    )


def audio_job(**changes):
    """An immutable content-free progress row for transport presentation tests."""
    snapshot = AudioRefreshSnapshot(
        app_user_id=1, profile_id="one", account_id="account-one",
        runtime_id="primary", anki_profile_name="User 1", deck_name="Deck",
        model_name="Chinese JSON Vocab+++", card_template_id="chinese-vocab-v1",
        voice_id=CHINESE_DEFAULT_VOICE.preset_id, settings_revision=0,
    )
    return replace(AudioRefreshJob(
        id="refresh-one", snapshot=snapshot, state="queued", generation_state="pending",
        sync_state="not_required", counts=AudioRefreshCounts(), total_notes=None,
        processed_notes=0, cancel_requested=False, reason_code="",
        created_at="2026-10-17T10:00:00Z", updated_at="2026-10-17T10:00:00Z",
    ), **changes)

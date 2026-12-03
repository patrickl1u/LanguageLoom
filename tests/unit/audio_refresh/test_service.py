"""Explicit refresh confirmation and owner isolation use real canonical state."""

from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.audio_refresh.models import AudioRefreshStoppedError, StaleAudioRefreshRequestError
from anki_builder_app.audio.voices import CHINESE_VOICES
from tests.helpers.audio_refresh import refresh_fixture


class AudioRefreshServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = refresh_fixture(Path(self.directory.name) / "users.sqlite3")

    def test_start_requires_current_reviewed_settings_and_exact_target(self):
        fixture = self.fixture
        settings = fixture.settings.read(fixture.profile)
        snapshot = fixture.service.snapshot_for_owner(fixture.context, expected_settings=settings)
        fixture.users.profile_repository().upsert_profile(replace(fixture.profile, deck_name="Other deck"))
        with self.assertRaises(StaleAudioRefreshRequestError):
            fixture.service.start(fixture.context, expected_settings=settings, expected_snapshot=snapshot)
        self.assertEqual(fixture.repository.list_jobs(), ())

    def test_owner_scope_covers_start_status_cancel_and_retry(self):
        fixture = self.fixture
        job = fixture.start()
        other = replace(fixture.context, user_id=999)
        settings = fixture.settings.read(fixture.profile)
        for operation in (
            lambda: fixture.service.snapshot_for_owner(other, expected_settings=settings),
            lambda: fixture.service.status_for_owner(other, job.id),
            lambda: fixture.service.cancel_for_owner(other, job.id),
            lambda: fixture.service.retry_failed_for_owner(other, job.id),
        ):
            with self.subTest(operation=operation), self.assertRaises(PermissionError):
                operation()
        self.assertEqual(fixture.service.status_for_owner(fixture.context).id, job.id)
        self.assertFalse(fixture.repository.get_job(job.id).cancel_requested)

    def test_start_cannot_attach_an_old_job_after_target_routing_changes(self):
        fixture = self.fixture
        original = fixture.start()
        changed_profile = replace(fixture.profile, deck_name="Different reviewed deck")
        fixture.users.profile_repository().upsert_profile(changed_profile)
        current = fixture.settings.read(changed_profile)
        snapshot = fixture.service.snapshot_for_owner(fixture.context, expected_settings=current)
        with self.assertRaises(AudioRefreshStoppedError):
            fixture.service.start(fixture.context, expected_settings=current, expected_snapshot=snapshot)
        self.assertEqual(fixture.repository.get_job(original.id).snapshot.deck_name, original.snapshot.deck_name)

    def test_voice_save_atomically_stops_future_work_but_other_settings_do_not(self):
        fixture = self.fixture
        job = fixture.start()
        claim = fixture.repository.claim_next()
        current = fixture.settings.read(fixture.profile)
        changed = fixture.settings.save(fixture.context, expected=current, voice_id=current.voice_id, example_difficulty="beginner", chinese_display="both")
        self.assertFalse(fixture.repository.get_job(job.id).cancel_requested)
        fixture.settings.save(fixture.context, expected=changed, voice_id=CHINESE_VOICES[1].preset_id, example_difficulty="beginner", chinese_display="both")
        stopped = fixture.repository.get_job(job.id)
        self.assertEqual((stopped.state, stopped.reason_code), ("cancel_requested", "voice_changed"))
        with self.assertRaises(AudioRefreshStoppedError):
            fixture.repository.assert_claim(claim)

    def test_failed_settings_write_rolls_back_cancellation_too(self):
        fixture = self.fixture
        job = fixture.start()
        current = fixture.settings.read(fixture.profile)
        with fixture.users.database.connect() as connection:
            connection.execute("CREATE TRIGGER reject_refresh_preferences BEFORE INSERT ON profile_preferences BEGIN SELECT RAISE(ABORT,'failure'); END")
            connection.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            fixture.settings.save(fixture.context, expected=current, voice_id=CHINESE_VOICES[1].preset_id, example_difficulty=current.example_difficulty, chinese_display=current.chinese_display)
        self.assertEqual(fixture.settings.read(fixture.profile), current)
        self.assertFalse(fixture.repository.get_job(job.id).cancel_requested)

    def test_system_and_japanese_profiles_cannot_start_and_account_drift_stops_claim(self):
        fixture = self.fixture
        job = fixture.start()
        account = fixture.users.accounts.account_for_user(job.snapshot.app_user_id)
        fixture.users.accounts.upsert_account(replace(account, anki_profile_name="replacement"))
        self.assertIsNone(fixture.repository.claim_next())
        self.assertEqual(fixture.repository.get_job(job.id).state, "cancelled")
        japanese = replace(fixture.profile, profile_id="japanese", language_pack_id="japanese", target_language="ja")
        fixture.users.profile_repository().upsert_profile(japanese)
        with self.assertRaises(ValueError):
            fixture.service.snapshot_for_owner(replace(fixture.context, profile_id="japanese"), expected_settings=fixture.settings.read(fixture.profile))
        system = replace(fixture.profile, profile_id="shared-system", owner_user_id=None)
        fixture.users.profile_repository().upsert_profile(system)
        with self.assertRaises(PermissionError):
            fixture.service.snapshot_for_owner(replace(fixture.context, profile_id=system.profile_id), expected_settings=fixture.settings.read(fixture.profile))


if __name__ == "__main__":
    unittest.main()

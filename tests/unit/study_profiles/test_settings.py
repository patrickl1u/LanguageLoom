"""Settings saves preserve ownership, atomicity, and independent profile state."""

from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.audio.voices import (
    CHINESE_DEFAULT_VOICE,
    CHINESE_INDEX_VOICE,
    CHINESE_VOICES,
)
from anki_builder_app.persistence.unit_of_work import SqliteCanonicalUnitOfWorkFactory
from anki_builder_app.persistence.unit_of_work import SqliteProfileSettingsReader
from anki_builder_app.study_profiles.models import StudyProfile, StudyProfileContext
from anki_builder_app.study_profiles.repository import CanonicalStudyProfileRepository
from anki_builder_app.study_profiles.settings import (
    ProfileSettingsService,
    StaleProfileSettingsError,
)
from anki_builder_app.study_targets.repository import SqliteStudyTargetRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import SqliteUserIdentityRepository
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository


class ProfileSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "profiles.sqlite3"
        self.database = RuntimeDatabase.initialize(self.path)
        self.work = SqliteCanonicalUnitOfWorkFactory(self.database)
        self.profiles = CanonicalStudyProfileRepository(
            SqliteUserIdentityRepository(self.database),
            SqliteAnkiAccountRepository(self.database),
            SqliteStudyTargetRepository(self.database),
            self.work,
        )
        self.service = ProfileSettingsService(self.work, SqliteProfileSettingsReader(self.database))
        self.profile = StudyProfile(
            "one",
            "Chinese",
            "primary",
            "Deck",
            "Chinese JSON Vocab+++",
            owner_user_id=123,
            example_difficulty="beginner",
        )
        self.profiles.upsert_profile(self.profile)
        self.context = StudyProfileContext(user_id=123, profile_id="one")

    def save(self, **changes):
        current = self.service.read(self.profile)
        values = dict(
            voice_id=current.voice_id,
            example_difficulty=current.example_difficulty,
            chinese_display=current.chinese_display,
        )
        values.update(changes)
        return self.service.save(self.context, expected=current, **values)

    def test_reads_remain_available_while_another_writer_has_uncommitted_changes(self):
        original = self.service.read(self.profile)
        connect = RuntimeDatabase.connect

        def bounded_connect(database, **kwargs):
            connection = connect(database, **kwargs)
            connection.execute("PRAGMA busy_timeout = 1")
            return connection

        with self.database.connect(isolation_level=None) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE study_targets SET example_difficulty = 'advanced'")
            try:
                with patch.object(RuntimeDatabase, "connect", bounded_connect):
                    self.assertEqual(self.service.read(self.profile), original)
                    self.assertEqual(self.service.for_owner(self.context)[1], original)
            finally:
                writer.rollback()

    def test_profiles_and_users_are_independent_and_survive_restart(self):
        second = replace(self.profile, profile_id="two")
        third = replace(self.profile, profile_id="three", owner_user_id=456)
        for profile in (second, third):
            self.profiles.upsert_profile(profile)
        saved = self.save(
            voice_id=CHINESE_INDEX_VOICE.preset_id,
            example_difficulty="advanced",
            chinese_display="traditional",
        )
        restarted = ProfileSettingsService(
            SqliteCanonicalUnitOfWorkFactory(RuntimeDatabase.open(self.path)),
            SqliteProfileSettingsReader(RuntimeDatabase.open(self.path))
        )
        self.assertEqual(restarted.read(self.profile), saved)
        for profile in (second, third):
            settings = restarted.read(profile)
            self.assertEqual(
                (settings.voice, settings.example_difficulty, settings.chinese_display),
                (CHINESE_DEFAULT_VOICE, "beginner", "both"),
            )

    def test_switching_active_profile_does_not_redirect_save_and_stale_save_fails(self):
        self.profiles.upsert_profile(replace(self.profile, profile_id="two"))
        original = self.service.read(self.profile)
        self.profiles.select_profile_for_user(123, "two")
        saved = self.save(chinese_display="simplified")
        with self.assertRaises(StaleProfileSettingsError):
            self.service.save(
                self.context,
                expected=original,
                voice_id=CHINESE_VOICES[1].preset_id,
                example_difficulty="advanced",
                chinese_display="traditional",
            )
        self.assertEqual(self.service.read(self.profile), saved)

    def test_atomic_rollback_on_preference_failure(self):
        original = self.service.read(self.profile)
        with self.database.connect() as connection:
            connection.execute(
                "CREATE TRIGGER reject_preferences BEFORE INSERT ON profile_preferences BEGIN SELECT RAISE(ABORT, 'failure'); END"
            )
            connection.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(example_difficulty="advanced", chinese_display="simplified")
        self.assertEqual(self.service.read(self.profile), original)

    def test_owner_language_availability_and_lifecycle_validation(self):
        original = self.service.read(self.profile)
        for context in (
            replace(self.context, user_id=456),
            replace(self.context, profile_id="missing"),
        ):
            with self.assertRaises((PermissionError, LookupError)):
                self.service.for_owner(context)
        japanese = replace(
            self.profile,
            profile_id="japanese",
            language_pack_id="japanese",
            target_language="ja",
        )
        self.profiles.upsert_profile(japanese)
        with self.assertRaises(ValueError):
            self.service.for_owner(replace(self.context, profile_id="japanese"))
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE anki_accounts SET registration_status = 'maintenance'"
            )
            connection.commit()
        with self.assertRaises(PermissionError):
            self.save(chinese_display="simplified")
        self.assertEqual(self.service.read(self.profile), original)
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE study_targets SET enabled = 0 WHERE target_id = 'one'"
            )
            connection.commit()
        with self.assertRaises(LookupError):
            self.service.for_owner(self.context)

    def test_migration_preserves_seed_difficulty_and_defaults_both(self):
        # Recreate only the new table through the genuine migration on a v34 DB.
        with self.database.connect() as connection:
            connection.execute("DROP TABLE profile_preferences")
            connection.execute("DELETE FROM schema_migrations WHERE version = 35")
            connection.execute(
                "INSERT INTO user_voice_preferences SELECT id, 'zh', ? FROM app_users",
                (CHINESE_INDEX_VOICE.preset_id,),
            )
            connection.commit()
        database = RuntimeDatabase.initialize(self.path)
        service = ProfileSettingsService(SqliteCanonicalUnitOfWorkFactory(database), SqliteProfileSettingsReader(database))
        settings = service.read(self.profile)
        self.assertEqual(
            (settings.voice, settings.example_difficulty, settings.chinese_display),
            (CHINESE_INDEX_VOICE, "beginner", "both"),
        )
        self.assertEqual(
            RuntimeDatabase.initialize(self.path).migration_result.applied_versions, ()
        )

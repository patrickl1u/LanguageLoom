"""Web and Discord share settings ownership, revisions and persistence."""

from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from anki_builder_app.interfaces.web.profile_settings_api import ProfileSettingsBinding, settings_router
from anki_builder_app.persistence.unit_of_work import SqliteCanonicalUnitOfWorkFactory, SqliteProfileSettingsReader
from anki_builder_app.study_profiles.models import StudyProfile, StudyProfileContext
from anki_builder_app.study_profiles.repository import CanonicalStudyProfileRepository
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.study_targets.repository import SqliteStudyTargetRepository
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import SqliteUserIdentityRepository


class ProfileSettingsHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        database = RuntimeDatabase.initialize(Path(self.directory.name) / 'settings.sqlite3')
        work = SqliteCanonicalUnitOfWorkFactory(database)
        self.profiles = CanonicalStudyProfileRepository(
            SqliteUserIdentityRepository(database), SqliteAnkiAccountRepository(database),
            SqliteStudyTargetRepository(database), work,
        )
        self.service = ProfileSettingsService(work, SqliteProfileSettingsReader(database))
        self.profile = StudyProfile('one', 'Chinese', 'primary', 'Deck', 'Chinese JSON Vocab+++', owner_user_id=123)
        self.profiles.upsert_profile(self.profile)
        self.profiles.upsert_profile(replace(self.profile, profile_id='other', owner_user_id=456))
        self.binding = ProfileSettingsBinding(self.service, self.profiles, lambda request: 123, 'Isolated test account')
        app = FastAPI()
        app.include_router(settings_router(self.binding))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def change(self, snapshot):
        return dict(expected=snapshot, voice_id='zh-edge-yunxi', example_difficulty='beginner', chinese_display='traditional')

    def test_web_write_is_read_by_discord_service_and_other_owner_is_denied(self):
        overview = self.client.get('/api/profile-settings').json()
        self.assertEqual([p['id'] for p in overview['profiles']], ['one'])
        snapshot = self.client.get('/api/profile-settings/one').json()['settings']
        response = self.client.post('/api/profile-settings/one', json=self.change(snapshot))
        self.assertEqual(response.status_code, 200)
        saved = self.service.for_owner(StudyProfileContext(user_id=123, profile_id='one'))[1]
        self.assertEqual(saved.chinese_display, 'traditional')
        self.assertEqual(saved.voice_id, 'zh-edge-yunxi')
        self.assertEqual(saved.example_difficulty, 'beginner')
        self.assertEqual(self.client.get('/api/profile-settings/other').status_code, 403)
        other = asdict(self.service.read(replace(self.profile, profile_id='other')))
        self.assertEqual(self.client.post('/api/profile-settings/other', json=self.change(other)).status_code, 403)

    def test_discord_change_rejects_stale_web_draft_and_profile_mismatch(self):
        saved = self.service.read(self.profile)
        self.service.save(StudyProfileContext(user_id=123, profile_id='one'), expected=saved,
                          voice_id=saved.voice_id, example_difficulty='advanced', chinese_display='simplified')
        response = self.client.post('/api/profile-settings/one', json=self.change(asdict(saved)))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.service.read(self.profile).chinese_display, 'simplified')
        self.assertEqual(self.client.post('/api/profile-settings/other', json=self.change(asdict(saved))).status_code, 409)

    def test_missing_binding_is_explicit_and_cannot_write(self):
        app = FastAPI()
        app.include_router(settings_router(None))
        with TestClient(app) as client:
            self.assertFalse(client.get('/api/profile-settings').json()['available'])
            self.assertEqual(client.post('/api/profile-settings/one', json=self.change(asdict(self.service.read(self.profile)))).status_code, 503)

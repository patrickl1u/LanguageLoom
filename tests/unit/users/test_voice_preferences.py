"""Legacy voice preferences are initialization seeds only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.voice_preferences import SqliteVoicePreferenceRepository


class VoiceSeedTests(unittest.TestCase):
    def test_reads_existing_seed_and_missing_user(self):
        with TemporaryDirectory() as directory:
            database = RuntimeDatabase.initialize(Path(directory) / "users.sqlite3")
            with database.connect() as connection:
                connection.execute("INSERT INTO app_users(id, display_name) VALUES (1, 'Existing')")
                connection.execute("INSERT INTO user_voice_preferences VALUES (1, 'zh', 'zh-index-current')")
                connection.commit()
            seeds = SqliteVoicePreferenceRepository(database)
            self.assertEqual(seeds.get(1, "zh"), "zh-index-current")
            self.assertIsNone(seeds.get(2, "zh"))

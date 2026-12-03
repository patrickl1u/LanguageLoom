"""Real SQLite fixture composition retains isolation, validation and cleanup."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.users.database import RuntimeDatabase
from tests.helpers.canonical_users import (
    CanonicalDatabaseTemplate,
    canonical_user_adapters_for_database,
)


class DatabaseFixtureTests(unittest.TestCase):
    def test_backups_have_independent_data_and_leave_template_unchanged(self):
        class Owner(unittest.TestCase):
            pass

        self.addCleanup(Owner.doClassCleanups)
        template = CanonicalDatabaseTemplate(Owner)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = template.copy(root / "one.sqlite3")
            second = template.copy(root / "two.sqlite3")
            first.identities.create_user("Only in first copy")
            self.assertEqual(second.identities.list_users(), [])
            source = canonical_user_adapters_for_database(RuntimeDatabase.open(template.path))
            self.assertEqual(source.identities.list_users(), [])
            with self.assertRaises(FileExistsError):
                template.copy(root / "one.sqlite3")
            self.assertEqual(len(first.identities.list_users()), 1)
        Owner.doClassCleanups()
        self.assertFalse(template.path.parent.exists())

    def test_failed_initialization_still_cleans_owned_directory(self):
        class Owner(unittest.TestCase):
            pass

        self.addCleanup(Owner.doClassCleanups)
        paths = []

        def fail(path):
            paths.append(path)
            raise RuntimeError("synthetic migration failure")

        with patch.object(RuntimeDatabase, "initialize", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "synthetic migration failure"):
                CanonicalDatabaseTemplate(Owner)
        Owner.doClassCleanups()
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].parent.exists())

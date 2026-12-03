"""Tests for request-local read models on the administration pages."""

from __future__ import annotations

from types import SimpleNamespace
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.interfaces.web.admin.presentation import admin_user_rows
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import AnkiAccount, AnkiRuntime
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from tests.helpers.canonical_users import CanonicalDatabaseTemplate


class AdministrationPresentationTests(unittest.TestCase):
    def test_user_rows_load_the_global_profile_inventory_once(self) -> None:
        profiles = [
            _profile("default-chinese", None),
            *[_profile(f"owned-{user_id}", user_id) for user_id in range(1, 101)],
            _profile("shared-last", None),
        ]
        repository = Mock()
        repository.list_profiles.return_value = profiles
        targets = Mock()
        targets.selected_target.return_value = None
        identities = Mock()
        identities.list_users.return_value = [
            SimpleNamespace(id=user_id, display_name=f"User {user_id}", status="active")
            for user_id in range(1, 101)
        ]
        identities.identity_for_user.side_effect = lambda user_id, _provider: (
            SimpleNamespace(provider_subject=str(user_id))
        )
        disabled_runtime = AnkiRuntime(
            "primary", "Disabled", "http://disabled:8765", False, "", ""
        )
        runtimes = Mock()
        runtimes.list_runtimes.side_effect = lambda include_disabled=False: (
            [disabled_runtime] if include_disabled else []
        )
        dependencies = SimpleNamespace(
            profiles=repository,
            targets=targets,
            identities=identities,
            accounts=SimpleNamespace(list_accounts=lambda **_kwargs: []),
            sync_queue=SimpleNamespace(list_jobs=lambda **_kwargs: []),
            runtimes=runtimes,
            bot_config=object(),
        )
        request = SimpleNamespace(state=SimpleNamespace(web_selected_user_id=""))

        with patch(
            "anki_builder_app.interfaces.web.admin.presentation.default_study_profile",
            return_value=profiles[0],
        ):
            rows = admin_user_rows(request, dependencies)

        self.assertEqual(len(rows), 100)
        self.assertEqual(repository.list_profiles.call_count, 1)
        self.assertEqual(identities.identity_for_user.call_count, 100)
        self.assertEqual(targets.selected_target.call_count, 100)
        repository.selected_profile_for_user.assert_not_called()
        runtimes.list_runtimes.assert_called_once_with(include_disabled=True)
        self.assertEqual(
            rows[0]["endpoints"][0]["anki_connect_url"], "http://disabled:8765"
        )
        self.assertEqual(
            [profile.profile_id for profile in rows[0]["profiles"]],
            ["default-chinese", "owned-1", "shared-last"],
        )
        self.assertEqual(
            [profile.profile_id for profile in rows[-1]["profiles"]],
            ["default-chinese", "owned-100", "shared-last"],
        )


class AdministrationSqliteReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = CanonicalDatabaseTemplate(cls)

    def _seed(self, count):
        directory = self.enterContext(TemporaryDirectory())
        users = self.template.copy(Path(directory) / "users.sqlite3")
        with users.unit_of_work.open() as work:
            work.runtimes.upsert_runtime(AnkiRuntime("primary", "Disabled", "http://unused.invalid", False, "", ""))
            for index in range(count):
                user = work.identities.ensure_user_for_identity("discord", str(100000 + index), f"User {index}")
                account = work.accounts.upsert_account(AnkiAccount(
                    f"account-{index}", user.id, f"Account {index}", "primary", f"profile-{index}",
                    "registered", "idle", "", "", "{}", "", "",
                ))
                for suffix in range(3):
                    target = work.targets.upsert_target(StudyTarget(
                        f"target-{index}-{suffix}", user.id, account.account_id,
                        f"Target {index}-{suffix}", "en", "zh", "chinese", "chinese-vocab",
                        "Chinese", "", "Chinese JSON Vocab+++", True, False, None, None, "", "",
                    ))
                work.targets.select_target(user.id, target.target_id)
                if index < 3:
                    work.sync_queue.enqueue(app_user_id=user.id, profile_count=3)
        return users

    def _dependencies(self, users):
        return SimpleNamespace(
            identities=users.identities, accounts=users.accounts, targets=users.targets,
            profiles=users.profile_repository(), runtimes=users.runtimes,
            sync_queue=SqliteAnkiUserSyncQueueRepository(users.database),
            bot_config=SimpleNamespace(anki_runtime_id="primary", anki_deck_name="Chinese",
                                      anki_model_name="Chinese JSON Vocab+++", anki_lookup_deck_name=""),
        )

    def _rows(self, dependencies):
        return admin_user_rows(SimpleNamespace(state=SimpleNamespace(web_selected_user_id="")), dependencies)

    def test_queries_scale_with_owners_not_profiles_or_jobs(self):
        for count in (1, 100, 1000):
            with self.subTest(users=count):
                users = self._seed(count)
                statements = []
                connect = RuntimeDatabase.connect

                def observed_connect(database, *, connect=connect, statements=statements, **kwargs):
                    connection = connect(database, **kwargs)
                    connection.set_trace_callback(statements.append)
                    return connection

                with patch.object(RuntimeDatabase, "connect", observed_connect):
                    rows = self._rows(self._dependencies(users))
                selects = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]
                self.assertEqual(len(selects), 3 * count + 6)
                self.assertEqual(len(rows), count)
                self.assertEqual([row["user_id"] for row in rows], list(range(100000, 100000 + count)))
                for index, row in enumerate(rows):
                    self.assertEqual(row["selected_profile_id"], f"target-{index}-2")
                    self.assertEqual(len(row["profiles"]), 4)  # Configured default plus three owned targets.
                    self.assertEqual(len(row["jobs"]), int(index < 3))
                    self.assertEqual(row["endpoints"][0]["anki_connect_url"], "http://unused.invalid")
                    self.assertTrue(all(p.owner_user_id in (None, row["user_id"]) for p in row["profiles"]))

    def test_shared_selection_orphan_identity_disabled_and_foreign_selections(self):
        users = self._seed(2)
        dependencies = self._dependencies(users)
        shared = _profile("shared", None)
        dependencies.profiles.upsert_profile(shared)
        owner = users.identities.user_for_identity("discord", "100000")
        other = users.identities.user_for_identity("discord", "100001")
        users.targets.select_target(owner.id, "shared")
        self.assertEqual(self._rows(dependencies)[0]["selected_profile_id"], "shared")

        # A malformed retained selection must not select another user's target.
        with closing(users.database.connect()) as connection, connection:
            connection.execute("UPDATE study_target_selections SET target_id = ? WHERE app_user_id = ?",
                               ("target-1-0", owner.id))
        self.assertEqual(self._rows(dependencies)[0]["selected_profile_id"], "default-chinese")
        users.targets.select_target(owner.id, "target-0-2")
        users.targets.upsert_target(replace(users.targets.target_by_id("target-0-2"), enabled=False))
        self.assertEqual(self._rows(dependencies)[0]["selected_profile_id"], "default-chinese")

        with closing(users.database.connect()) as connection, connection:
            connection.execute("DELETE FROM external_identities WHERE app_user_id = ?", (other.id,))
        rows = self._rows(dependencies)
        self.assertEqual([row["user_id"] for row in rows], [100000])
        self.assertNotIn("target-1-0", [p.profile_id for p in rows[0]["profiles"]])
        self.assertIn("shared", [p.profile_id for p in rows[0]["profiles"]])

    def test_global_inventory_rejects_account_owner_mismatch(self):
        users = self._seed(2)
        with closing(users.database.connect()) as connection, connection:
            connection.execute("UPDATE study_targets SET anki_account_id = 'account-1' WHERE target_id = 'target-0-0'")
        with self.assertRaisesRegex(PermissionError, "account owner"):
            self._rows(self._dependencies(users))


def _profile(profile_id: str, owner_user_id: int | None) -> StudyProfile:
    return StudyProfile(
        profile_id=profile_id,
        display_name=profile_id,
        anki_runtime_id="primary",
        deck_name="Chinese",
        model_name="Chinese JSON Vocab+++",
        owner_user_id=owner_user_id,
    )


if __name__ == "__main__":
    unittest.main()

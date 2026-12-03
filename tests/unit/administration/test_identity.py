"""Tests for trusted Discord identity migration."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import (
    AdministrationConflictError,
    AdministrationNotFoundError,
)
from anki_builder_app.administration.identity import (
    DiscordIdentityMigrationService,
)


def _unit_of_work() -> tuple[MagicMock, MagicMock]:
    factory = MagicMock()
    work = MagicMock()
    factory.open.return_value.__enter__.return_value = work
    return factory, work


class DiscordIdentityMigrationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.factory, self.work = _unit_of_work()
        self.audit = MagicMock()
        self.actor = AdministrationActor.trusted_web_session("admin-session")
        self.service = DiscordIdentityMigrationService(
            unit_of_work=self.factory,
            audit=self.audit,
        )

    def test_migrates_identity_atomically_and_audits(self) -> None:
        old_user = SimpleNamespace(id=7)
        self.work.identities.user_for_identity.side_effect = [old_user, None]

        self.service.migrate(
            actor=self.actor,
            old_discord_user_id=22,
            new_discord_user_id=33,
        )

        self.work.identities.replace_identity_subject.assert_called_once_with(
            "discord",
            "22",
            "33",
        )
        event = self.work.audit.record.call_args
        self.assertEqual(
            event.args,
            ("administration.discord_identity.migrated",),
        )
        self.assertEqual(event.kwargs["details"]["app_user_id"], 7)

    def test_same_identity_is_audited_without_replacing_subject(self) -> None:
        user = SimpleNamespace(id=7)
        self.work.identities.user_for_identity.side_effect = [user, user]

        self.service.migrate(
            actor=self.actor,
            old_discord_user_id=22,
            new_discord_user_id=22,
        )

        self.work.identities.replace_identity_subject.assert_not_called()
        self.work.audit.record.assert_called_once()

    def test_rejects_missing_and_conflicting_identity(self) -> None:
        self.work.identities.user_for_identity.side_effect = [None]
        with self.assertRaises(AdministrationNotFoundError):
            self.service.migrate(
                actor=self.actor,
                old_discord_user_id=22,
                new_discord_user_id=33,
            )

        self.setUp()
        self.work.identities.user_for_identity.side_effect = [
            SimpleNamespace(id=7),
            SimpleNamespace(id=8),
        ]
        with self.assertRaises(AdministrationConflictError):
            self.service.migrate(
                actor=self.actor,
                old_discord_user_id=22,
                new_discord_user_id=33,
            )


if __name__ == "__main__":
    unittest.main()

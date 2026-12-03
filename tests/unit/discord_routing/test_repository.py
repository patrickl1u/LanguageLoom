"""Durable explicit Discord server routing tests."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.discord_routing import (
    AUTO_ADD_ROUTE,
    AUTO_TRANSLATE_ROUTE,
    DiscordServerRoutingService,
    SqliteDiscordServerRoutingRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class DiscordServerRoutingRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        database = RuntimeDatabase.initialize(
            Path(self.temp_dir.name) / "profiles.sqlite3"
        )
        self.repository = SqliteDiscordServerRoutingRepository(database)
        self.service = DiscordServerRoutingService(self.repository)

    def test_new_servers_are_disabled_and_same_named_channels_do_not_match(self) -> None:
        first = self.repository.routing_for_guild(100)
        second = self.repository.routing_for_guild(200)

        self.assertFalse(first.allows(AUTO_ADD_ROUTE, 300))
        self.assertFalse(second.allows(AUTO_ADD_ROUTE, 300))

        configured = self.service.configure(
            guild_id=100,
            route_kind=AUTO_ADD_ROUTE,
            channel_id=300,
            enabled=True,
            actor_discord_user_id=400,
            actor_can_manage_guild=True,
        )

        self.assertTrue(configured.allows(AUTO_ADD_ROUTE, 300))
        self.assertFalse(
            self.repository.routing_for_guild(200).allows(
                AUTO_ADD_ROUTE, 300,
            )
        )

    def test_configuration_requires_manage_server_and_is_idempotent(self) -> None:
        with self.assertRaisesRegex(PermissionError, "Manage Server"):
            self.service.configure(
                guild_id=100,
                route_kind=AUTO_TRANSLATE_ROUTE,
                channel_id=301,
                enabled=True,
                actor_discord_user_id=400,
                actor_can_manage_guild=False,
            )

        for _ in range(2):
            routing = self.service.configure(
                guild_id=100,
                route_kind=AUTO_TRANSLATE_ROUTE,
                channel_id=301,
                enabled=True,
                actor_discord_user_id=400,
                actor_can_manage_guild=True,
            )
        self.assertEqual(routing.auto_translate_channel_ids, frozenset({301}))
        disabled = self.service.configure(
            guild_id=100,
            route_kind=AUTO_TRANSLATE_ROUTE,
            channel_id=301,
            enabled=False,
            actor_discord_user_id=400,
            actor_can_manage_guild=True,
        )
        self.assertEqual(disabled.auto_translate_channel_ids, frozenset())

    def test_legacy_migration_runs_once_and_never_reenables_removed_routes(self) -> None:
        self.assertTrue(self.repository.migrate_legacy_routes(
            guild_id=100,
            auto_add_channel_ids=frozenset({300, 301}),
            auto_translate_channel_ids=frozenset({302}),
        ))
        self.service.configure(
            guild_id=100,
            route_kind=AUTO_ADD_ROUTE,
            channel_id=300,
            enabled=False,
            actor_discord_user_id=400,
            actor_can_manage_guild=True,
        )

        self.assertFalse(self.repository.migrate_legacy_routes(
            guild_id=100,
            auto_add_channel_ids=frozenset({300, 301}),
            auto_translate_channel_ids=frozenset({302}),
        ))
        routing = self.repository.routing_for_guild(100)
        self.assertEqual(routing.auto_add_channel_ids, frozenset({301}))
        self.assertEqual(routing.auto_translate_channel_ids, frozenset({302}))

    def test_manager_disable_before_bootstrap_is_not_undone(self) -> None:
        self.service.configure(
            guild_id=100, route_kind=AUTO_ADD_ROUTE, channel_id=300,
            enabled=False, actor_discord_user_id=400, actor_can_manage_guild=True,
        )
        self.assertFalse(self.repository.migrate_legacy_routes(
            guild_id=100, auto_add_channel_ids=frozenset({300}),
            auto_translate_channel_ids=frozenset(),
        ))
        self.assertFalse(self.repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300))


class LegacyProfileRoutingUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "legacy.sqlite3"
        SqliteMigrationRunner(self.path, USER_MIGRATIONS[:31]).run()
        with sqlite3.connect(self.path) as connection:
            connection.execute("INSERT INTO app_users(id, display_name) VALUES (1, 'Owner')")
            connection.execute("INSERT INTO external_identities VALUES (1, 'discord', '400', CURRENT_TIMESTAMP)")
            connection.execute("""
                INSERT INTO anki_accounts(account_id, app_user_id, anki_runtime_id, anki_profile_name)
                VALUES ('account', 1, 'primary', 'Owner')
            """)
            connection.execute("""
                INSERT INTO study_targets(target_id, app_user_id, anki_account_id, display_name,
                    source_language, target_language, language_pack_id, card_template_id,
                    deck_name, model_name, guild_id, channel_id)
                VALUES ('owned', 1, 'account', 'Owner', 'en', 'zh', 'chinese',
                    'chinese-vocab-v1', 'Deck', 'Model', NULL, '300')
            """)

    def upgrade(self) -> SqliteDiscordServerRoutingRepository:
        return SqliteDiscordServerRoutingRepository(RuntimeDatabase.initialize(self.path))

    def test_upgrade_preserves_owner_only_routes_and_defers_unknown_channels(self) -> None:
        repository = self.upgrade()
        self.assertEqual(repository.pending_legacy_channel_ids(), frozenset({300}))
        self.assertFalse(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))
        # A later ready/restart can resolve the channel, without a new snapshot.
        repository = self.upgrade()
        repository.resolve_legacy_channel(channel_id=300, guild_id=100)
        routing = repository.routing_for_guild(100)
        self.assertTrue(routing.allows(AUTO_ADD_ROUTE, 300, user_id=400))
        self.assertFalse(routing.allows(AUTO_ADD_ROUTE, 300, user_id=401))
        self.assertFalse(routing.allows(AUTO_ADD_ROUTE, 300))
        self.assertFalse(repository.routing_for_guild(200).allows(AUTO_ADD_ROUTE, 300, user_id=400))

    def test_changed_target_binding_cannot_reuse_snapshot_grant(self) -> None:
        repository = self.upgrade()
        repository.resolve_legacy_channel(channel_id=300, guild_id=100)
        for update in ("enabled = 0", "app_user_id = NULL", "guild_id = '200'", "channel_id = '301'"):
            with self.subTest(update=update), sqlite3.connect(self.path) as connection:
                connection.execute("UPDATE study_targets SET " + update)
                connection.commit()
                self.assertFalse(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))
                connection.execute("UPDATE study_targets SET enabled=1, app_user_id=1, guild_id=NULL, channel_id='300'")

    def test_disable_removes_pending_grants_across_restart(self) -> None:
        self._assert_disable_survives_restart(resolved=False)

    def test_disable_removes_resolved_grants_across_restart(self) -> None:
        self._assert_disable_survives_restart(resolved=True)

    def _assert_disable_survives_restart(self, *, resolved: bool) -> None:
        repository = self.upgrade()
        if resolved:
            repository.resolve_legacy_channel(channel_id=300, guild_id=100)
            self.assertTrue(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))
        repository.configure_route(guild_id=100, route_kind=AUTO_ADD_ROUTE,
            channel_id=300, enabled=False, configured_by_discord_user_id=400)
        repository = self.upgrade()
        repository.resolve_legacy_channel(channel_id=300, guild_id=100)
        self.assertFalse(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))
        self.assertEqual(repository.pending_legacy_channel_ids(), frozenset())

    def test_previously_initialized_guild_does_not_restore_possible_disabled_routes(self) -> None:
        with sqlite3.connect(self.path) as connection:
            connection.execute("INSERT INTO discord_server_routing_migrations VALUES ('100', CURRENT_TIMESTAMP)")
        repository = self.upgrade()
        repository.resolve_legacy_channel(channel_id=300, guild_id=100)
        self.assertFalse(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))
        repository.configure_route(guild_id=100, route_kind=AUTO_ADD_ROUTE,
            channel_id=300, enabled=True, configured_by_discord_user_id=400)
        self.assertTrue(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=401))

    def test_new_profiles_do_not_grant_routes_and_missing_identity_is_not_shared(self) -> None:
        repository = self.upgrade()
        with sqlite3.connect(self.path) as connection:
            connection.execute("DELETE FROM external_identities")
            connection.execute("""
                INSERT INTO study_targets(target_id, app_user_id, anki_account_id, display_name,
                    source_language, target_language, language_pack_id, card_template_id,
                    deck_name, model_name, channel_id)
                VALUES ('new', 1, 'account', 'New', 'en', 'zh', 'chinese',
                    'chinese-vocab-v1', 'Deck', 'Model', '301')
            """)
        repository = self.upgrade()
        self.assertEqual(repository.pending_legacy_channel_ids(), frozenset({300}))
        repository.resolve_legacy_channel(channel_id=300, guild_id=100)
        repository.resolve_legacy_channel(channel_id=301, guild_id=100)
        self.assertEqual(repository.routing_for_guild(100).auto_add_channel_ids, frozenset())
        self.assertFalse(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 301, user_id=400))
        with sqlite3.connect(self.path) as connection:
            connection.execute("INSERT INTO external_identities VALUES (1, 'discord', '400', CURRENT_TIMESTAMP)")
        self.assertTrue(repository.routing_for_guild(100).allows(AUTO_ADD_ROUTE, 300, user_id=400))


if __name__ == "__main__":
    unittest.main()

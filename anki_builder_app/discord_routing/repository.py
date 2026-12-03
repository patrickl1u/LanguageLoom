"""SQLite persistence for exact per-guild Discord routes."""

from __future__ import annotations

from anki_builder_app.users.sqlite_base import SqliteRepository

from .models import (
    AUTO_ADD_ROUTE,
    AUTO_TRANSLATE_ROUTE,
    ROUTE_KINDS,
    DiscordServerRouting,
)


class SqliteDiscordServerRoutingRepository(SqliteRepository):
    """Persist routing shared by every bot process."""

    def routing_for_guild(self, guild_id: int) -> DiscordServerRouting:
        resolved_guild_id = _positive_id(guild_id, "guild")
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT route_kind, channel_id
                FROM discord_server_routes
                WHERE guild_id = ?
                ORDER BY route_kind, channel_id
                """,
                (str(resolved_guild_id),),
            ).fetchall()
            legacy = connection.execute(
                """
                SELECT r.channel_id, r.app_user_id, i.provider_subject
                FROM discord_legacy_auto_add_routes r
                JOIN study_targets t ON t.target_id = r.target_id
                LEFT JOIN external_identities i ON i.app_user_id = r.app_user_id
                    AND i.provider = 'discord'
                WHERE r.resolved_guild_id = ? AND t.enabled = 1
                  AND t.app_user_id IS r.app_user_id
                  AND t.anki_account_id = r.anki_account_id
                  AND t.guild_id IS r.source_guild_id
                  AND t.channel_id = r.channel_id
                """,
                (str(resolved_guild_id),),
            ).fetchall()
        by_kind: dict[str, set[int]] = {
            AUTO_ADD_ROUTE: set(),
            AUTO_TRANSLATE_ROUTE: set(),
        }
        for row in rows:
            by_kind[str(row["route_kind"])].add(int(row["channel_id"]))
        owned: set[tuple[int, int]] = set()
        for row in legacy:
            if row["app_user_id"] is None:
                by_kind[AUTO_ADD_ROUTE].add(int(row["channel_id"]))
            elif row["provider_subject"] is not None:
                owned.add((int(row["channel_id"]), int(row["provider_subject"])))
        return DiscordServerRouting(
            guild_id=resolved_guild_id,
            auto_add_channel_ids=frozenset(by_kind[AUTO_ADD_ROUTE]),
            auto_translate_channel_ids=frozenset(
                by_kind[AUTO_TRANSLATE_ROUTE]
            ),
            owner_auto_add_channels=frozenset(owned),
        )

    def pending_legacy_channel_ids(self) -> frozenset[int]:
        """Resolve only the migration's immutable snapshot, never new profiles."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT channel_id FROM discord_legacy_auto_add_routes "
                "WHERE resolved_guild_id = ''"
            ).fetchall()
        return frozenset(int(row["channel_id"]) for row in rows)

    def resolve_legacy_channel(self, *, channel_id: int, guild_id: int) -> None:
        channel = _positive_id(channel_id, "channel")
        guild = _positive_id(guild_id, "guild")
        with self.connection() as connection:
            connection.execute(
                """
                UPDATE discord_legacy_auto_add_routes SET resolved_guild_id = ?
                WHERE channel_id = ? AND resolved_guild_id = ''
                  AND (source_guild_id IS NULL OR source_guild_id = ?)
                  AND NOT EXISTS (
                      SELECT 1 FROM discord_server_routing_migrations
                      WHERE guild_id = ? AND profile_import_blocked = 1
                  )
                """, (str(guild), str(channel), str(guild), str(guild)),
            )
            self.commit(connection)

    def configure_route(
        self,
        *,
        guild_id: int,
        route_kind: str,
        channel_id: int,
        enabled: bool,
        configured_by_discord_user_id: int,
    ) -> DiscordServerRouting:
        guild = _positive_id(guild_id, "guild")
        channel = _positive_id(channel_id, "channel")
        actor = _positive_id(configured_by_discord_user_id, "Discord user")
        kind = _route_kind(route_kind)
        with self.connection() as connection:
            # Explicit manager configuration takes precedence over subsequent
            # name-based bootstrap, including a disable before the first ready.
            connection.execute(
                "INSERT OR IGNORE INTO discord_server_routing_migrations "
                "(guild_id, migrated_at) VALUES (?, CURRENT_TIMESTAMP)",
                (str(guild),),
            )
            if enabled:
                connection.execute(
                    """
                    INSERT INTO discord_server_routes (
                        guild_id, route_kind, channel_id,
                        configured_by_discord_user_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(guild_id, route_kind, channel_id) DO UPDATE SET
                        configured_by_discord_user_id = excluded.configured_by_discord_user_id,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (str(guild), kind, str(channel), str(actor)),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM discord_server_routes
                    WHERE guild_id = ? AND route_kind = ? AND channel_id = ?
                    """,
                    (str(guild), kind, str(channel)),
                )
                if kind == AUTO_ADD_ROUTE:
                    # Channel IDs are globally unique. Remove unresolved grants
                    # too, so delayed discovery cannot undo a manager's disable.
                    connection.execute(
                        "DELETE FROM discord_legacy_auto_add_routes WHERE channel_id = ?",
                        (str(channel),),
                    )
            self.commit(connection)
        return self.routing_for_guild(guild)

    def migrate_legacy_routes(
        self,
        *,
        guild_id: int,
        auto_add_channel_ids: frozenset[int],
        auto_translate_channel_ids: frozenset[int],
    ) -> bool:
        """Seed one configured guild once; an empty marker stays fail-closed."""

        guild = _positive_id(guild_id, "guild")
        routes = (
            (AUTO_ADD_ROUTE, auto_add_channel_ids),
            (AUTO_TRANSLATE_ROUTE, auto_translate_channel_ids),
        )
        for _kind, channel_ids in routes:
            for channel_id in channel_ids:
                _positive_id(channel_id, "channel")
        with self.connection() as connection:
            inserted = connection.execute(
                """
                INSERT OR IGNORE INTO discord_server_routing_migrations (
                    guild_id, migrated_at
                ) VALUES (?, CURRENT_TIMESTAMP)
                """,
                (str(guild),),
            ).rowcount
            if inserted != 1:
                self.commit(connection)
                return False
            for kind, channel_ids in routes:
                connection.executemany(
                    """
                    INSERT INTO discord_server_routes (
                        guild_id, route_kind, channel_id,
                        configured_by_discord_user_id, created_at, updated_at
                    ) VALUES (?, ?, ?, '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (
                        (str(guild), kind, str(channel_id))
                        for channel_id in sorted(channel_ids)
                    ),
                )
            self.commit(connection)
        return True


def _positive_id(value: int, label: str) -> int:
    resolved = int(value)
    if resolved <= 0:
        raise ValueError(f"{label} id must be positive")
    return resolved


def _route_kind(value: str) -> str:
    resolved = str(value).strip().lower()
    if resolved not in ROUTE_KINDS:
        raise ValueError("unsupported Discord route kind")
    return resolved

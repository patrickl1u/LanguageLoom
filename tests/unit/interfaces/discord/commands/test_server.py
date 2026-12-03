"""Tests for permission-aware Discord server routing commands."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from discord import app_commands

from anki_builder_app.discord_routing import (
    AUTO_ADD_ROUTE,
    DiscordServerRouting,
    DiscordServerRoutingService,
)
from anki_builder_app.interfaces.discord.commands.server import (
    _configure,
    _status,
    register_server_command,
)


class ServerCommandTests(unittest.TestCase):
    def test_configure_passes_permission_and_exact_server_channel_ids(self) -> None:
        service = _Service()
        message = _configure(
            _Container(service),
            guild_id=100,
            route_kind=AUTO_ADD_ROUTE,
            channel_id=200,
            enabled=True,
            actor_discord_user_id=300,
            actor_can_manage_guild=True,
        )

        self.assertEqual(
            service.configure_calls,
            [(100, AUTO_ADD_ROUTE, 200, True, 300, True)],
        )
        self.assertIn("enabled for <#200>", message)
        self.assertIn("Card previews: <#200>", message)

    def test_status_does_not_expose_user_accounts(self) -> None:
        service = _Service()
        message = _status(_Container(service), guild_id=100)

        self.assertEqual(service.status_calls, [100])
        self.assertEqual(
            message,
            "Automatic message routing:\n"
            "- Card previews: disabled\n"
            "- Migrated owner-only previews: disabled\n"
            "Automatic previews require a completed personal Anki connection and confirmation to save.\n"
            "- Translation: <#201>",
        )


class ServerCommandBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_manager_cannot_configure_another_guild_channel(self) -> None:
        bot = SimpleNamespace(tree=SimpleNamespace(add_command=Mock()))
        register_server_command(bot)
        group = bot.tree.add_command.call_args.args[0]
        interaction = SimpleNamespace(
            guild_id=100, response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            permissions=SimpleNamespace(manage_guild=True), user=SimpleNamespace(id=400),
        )
        await group.get_command("configure").callback(interaction,
            app_commands.Choice(name="Card previews", value=AUTO_ADD_ROUTE),
            SimpleNamespace(id=300, guild=SimpleNamespace(id=200)), True)
        interaction.followup.send.assert_awaited_once_with("Choose a channel in this server.", ephemeral=True)


class _Service:
    def __init__(self) -> None:
        self.configure_calls: list[tuple[object, ...]] = []
        self.status_calls: list[int] = []

    def configure(self, **kwargs) -> DiscordServerRouting:
        self.configure_calls.append((
            kwargs["guild_id"], kwargs["route_kind"], kwargs["channel_id"],
            kwargs["enabled"], kwargs["actor_discord_user_id"],
            kwargs["actor_can_manage_guild"],
        ))
        return DiscordServerRouting(100, frozenset({200}), frozenset({201}))

    def status(self, *, guild_id: int) -> DiscordServerRouting:
        self.status_calls.append(guild_id)
        return DiscordServerRouting(guild_id, frozenset(), frozenset({201}))


class _Container:
    def __init__(self, service: _Service) -> None:
        self.service = service

    def get(self, dependency_type):
        if dependency_type is DiscordServerRoutingService:
            return self.service
        raise LookupError(dependency_type)


if __name__ == "__main__":
    unittest.main()

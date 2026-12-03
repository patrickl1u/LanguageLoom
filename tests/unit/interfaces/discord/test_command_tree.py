"""Discord command synchronization with an existing Activity."""

import unittest
from unittest.mock import AsyncMock, patch

import discord

from anki_builder_app.interfaces.discord.command_tree import ActivityCommandTree


def remote_command(command_id: str, name: str, kind: int, **fields: object) -> dict:
    return {
        "id": command_id, "application_id": "100", "name": name,
        "description": "Remote command", "type": kind, **fields,
    }


class ActivityCommandTreeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.client = discord.Client(intents=discord.Intents.none(), application_id=100)
        self.tree = ActivityCommandTree(self.client)

        @self.tree.command(description="Look up a word")
        async def lookup(interaction: discord.Interaction) -> None:
            pass

    async def test_syncs_managed_commands_while_discord_keeps_the_existing_launch(self) -> None:
        launch = remote_command("1", "launch", 4, handler=2, contexts=[0, 1, 2])
        commands = [launch, remote_command("2", "old", 1), remote_command("3", "lookup", 1)]
        with (
            patch.object(self.client.http, "get_global_commands", AsyncMock(return_value=commands)),
            patch.object(self.client.http, "bulk_upsert_global_commands", AsyncMock()) as bulk,
            patch.object(self.client.http, "upsert_global_command", AsyncMock(
                return_value=remote_command("3", "lookup", 1)
            )) as upsert,
            patch.object(self.client.http, "delete_global_command", AsyncMock()) as delete,
        ):
            synced = await self.tree.sync()

        bulk.assert_not_called()
        upsert.assert_awaited_once()
        self.assertEqual(upsert.await_args.args[0], 100)
        self.assertEqual(upsert.await_args.args[1]["name"], "lookup")
        self.assertEqual(upsert.await_args.args[1]["description"], "Look up a word")
        delete.assert_awaited_once_with(100, 2)
        self.assertEqual([(command.id, command.name) for command in synced], [(3, "lookup")])
        self.assertEqual(launch["handler"], 2)

    async def test_failed_upsert_leaves_existing_commands_in_place(self) -> None:
        commands = [remote_command("1", "launch", 4), remote_command("2", "old", 1)]
        with (
            patch.object(self.client.http, "get_global_commands", AsyncMock(return_value=commands)),
            patch.object(self.client.http, "upsert_global_command", AsyncMock(
                side_effect=RuntimeError("Discord update failed")
            )),
            patch.object(self.client.http, "delete_global_command", AsyncMock()) as delete,
        ):
            with self.assertRaisesRegex(RuntimeError, "Discord update failed"):
                await self.tree.sync()
        delete.assert_not_called()

    async def test_applications_without_an_activity_keep_native_bulk_sync(self) -> None:
        with (
            patch.object(self.client.http, "get_global_commands", AsyncMock(return_value=[])),
            patch.object(self.client.http, "bulk_upsert_global_commands", AsyncMock(
                return_value=[remote_command("3", "lookup", 1)]
            )) as bulk,
        ):
            synced = await self.tree.sync()
        bulk.assert_awaited_once()
        self.assertEqual([command.name for command in synced], ["lookup"])

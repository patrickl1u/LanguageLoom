"""Sync Discord commands while preserving the application's Activity entry point."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import discord
from discord import app_commands
if TYPE_CHECKING:
    from discord.types.command import ApplicationCommand


# discord.py 2.7 does not expose PRIMARY_ENTRY_POINT in AppCommandType.
PRIMARY_ENTRY_POINT = 4
MANAGED_COMMAND_TYPES = frozenset({
    discord.AppCommandType.chat_input.value,
    discord.AppCommandType.user.value,
    discord.AppCommandType.message.value,
})


class ActivityCommandTree(app_commands.CommandTree):
    async def sync(
        self, *, guild: discord.abc.Snowflake | None = None
    ) -> list[app_commands.AppCommand]:
        if guild is not None:
            return await super().sync(guild=guild)

        application_id = self.client.application_id
        if application_id is None:
            raise app_commands.MissingApplicationID

        http = self.client.http
        remote = await http.get_global_commands(application_id)
        if all(int(command["type"]) != PRIMARY_ENTRY_POINT for command in remote):
            return await super().sync()

        # A bulk update requires an entry point payload that discord.py cannot
        # serialize. Sync ordinary commands by identity through the single-command API.
        translator = self.translator
        commands = self.get_commands()
        payloads = [
            await command.get_translated_payload(self, translator)
            if translator else command.to_dict(self)
            for command in commands
        ]
        identities = {(payload["type"], payload["name"]) for payload in payloads}
        synced = [
            await http.upsert_global_command(application_id, cast("ApplicationCommand", payload))
            for payload in payloads
        ]
        for command in remote:
            identity = (command["type"], command["name"])
            if command["type"] in MANAGED_COMMAND_TYPES and identity not in identities:
                await http.delete_global_command(application_id, int(command["id"]))

        return [app_commands.AppCommand(data=command, state=self._state) for command in synced]

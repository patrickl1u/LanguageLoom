"""Tests for the discord.py presentation adapter."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, Mock

import discord

from anki_builder_app.interfaces.discord.presentation.adapter import (
    edit_discord_payload,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.models import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)


class DiscordPresentationAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_discord_payload_projects_embeds_and_options(self) -> None:
        sender = _AsyncRecorder()
        payload = DiscordMessagePayload(
            content="hello",
            embeds=(
                DiscordEmbedSpec(
                    title="Title",
                    description="Body",
                    color=0x336699,
                    fields=(DiscordEmbedFieldSpec("", "", inline=True),),
                    footer="footer",
                ),
            ),
        )

        await send_discord_payload(sender, payload, view="view", files=["file"], ephemeral=True)

        self.assertEqual(sender.calls[0]["args"], ("hello",))
        self.assertEqual(sender.calls[0]["kwargs"]["view"], "view")
        self.assertEqual(sender.calls[0]["kwargs"]["files"], ["file"])
        self.assertTrue(sender.calls[0]["kwargs"]["ephemeral"])
        embed = sender.calls[0]["kwargs"]["embeds"][0]
        self.assertEqual(embed.title, "Title")
        self.assertEqual(embed.description, "Body")
        self.assertEqual(embed.fields[0].name, "\u200b")
        self.assertEqual(embed.fields[0].value, "\u200b")

    async def test_send_discord_payload_omits_absent_optional_arguments(self) -> None:
        sender = _AsyncRecorder()

        await send_discord_payload(
            sender,
            DiscordMessagePayload(content="hello"),
            files=[],
            ephemeral=None,
        )

        self.assertEqual(sender.calls, [{"args": ("hello",), "kwargs": {}}])

    async def test_edit_discord_payload_uses_keyword_content(self) -> None:
        editor = _AsyncRecorder()

        await edit_discord_payload(editor, DiscordMessagePayload(content="updated"), view="view")

        self.assertEqual(editor.calls[0]["args"], ())
        self.assertEqual(
            editor.calls[0]["kwargs"], {"content": "updated", "view": "view"}
        )

    async def test_edit_can_explicitly_clear_previous_embeds(self) -> None:
        visible = {"embeds": [discord.Embed(title="Previous source")]}

        async def edit(**kwargs):
            visible.update(kwargs)

        await edit_discord_payload(
            edit, DiscordMessagePayload(content="No examples found."), replace_embeds=True,
        )
        self.assertEqual(visible, {"content": "No examples found.", "embeds": []})

    async def test_deferred_view_receives_editable_delivered_message_for_send_and_edit(
        self,
    ):
        payload = DiscordMessagePayload(content="preview")
        for adapter in (send_discord_payload, edit_discord_payload):
            for callback_response in (False, True):
                with self.subTest(adapter=adapter.__name__, callback=callback_response):
                    message = Mock(spec=["edit"])
                    message.edit = AsyncMock()
                    response = message
                    if callback_response:
                        response = Mock(spec=discord.InteractionCallbackResponse)
                        response.resource = message
                    view = Mock(spec=["after_delivery"])
                    returned = await adapter(
                        AsyncMock(return_value=response), payload, view=view
                    )
                    self.assertIs(returned, response)
                    view.after_delivery.assert_called_once_with(message.edit, payload)
                    message.edit.assert_not_called()

    async def test_no_deferred_load_without_editable_message_or_successful_delivery(
        self,
    ):
        payload = DiscordMessagePayload(content="preview")
        for adapter in (send_discord_payload, edit_discord_payload):
            view = Mock(spec=["after_delivery"])
            await adapter(AsyncMock(return_value=None), payload, view=view)
            response = Mock(spec=discord.InteractionCallbackResponse)
            response.resource = None
            await adapter(AsyncMock(return_value=response), payload, view=view)
            with self.assertRaises(RuntimeError):
                await adapter(
                    AsyncMock(side_effect=RuntimeError("not delivered")),
                    payload,
                    view=view,
                )
            view.after_delivery.assert_not_called()


class _AsyncRecorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        return "sent"


if __name__ == "__main__":
    unittest.main()

"""Tests for Discord payload budgeting."""

from __future__ import annotations

import unittest

from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    MAX_EMBED_FIELDS,
    TARGET_TOTAL_EMBED_CHARS,
    fit_discord_payload,
    payload_embed_char_count,
)


class DiscordPayloadBudgetTests(unittest.TestCase):
    def test_budgeter_summarizes_overflow_fields_and_trims_total_chars(self) -> None:
        payload = DiscordMessagePayload(
            content="x" * 2005,
            embeds=(
                DiscordEmbedSpec(
                    title="T" * 300,
                    description="D" * 4500,
                    fields=tuple(
                        DiscordEmbedFieldSpec(f"field {index}", "V" * 1200)
                        for index in range(30)
                    ),
                ),
            ),
        )

        fitted = fit_discord_payload(payload)

        self.assertLessEqual(len(fitted.content), 1900)
        self.assertLessEqual(len(fitted.embeds[0].title), 256)
        self.assertLessEqual(len(fitted.embeds[0].description), 4096)
        self.assertLessEqual(len(fitted.embeds[0].fields), MAX_EMBED_FIELDS)
        self.assertEqual(fitted.embeds[0].fields[-1].name, "More")
        self.assertLessEqual(payload_embed_char_count(fitted), TARGET_TOTAL_EMBED_CHARS)
        self.assertIn("omitted", fitted.embeds[-1].footer)

    def test_budgeter_drops_small_fields_when_names_exceed_total_budget(self) -> None:
        payload = DiscordMessagePayload(
            embeds=(
                DiscordEmbedSpec(
                    title="Selection",
                    fields=tuple(
                        DiscordEmbedFieldSpec(f"{index} " + "N" * 240, "ok")
                        for index in range(25)
                    ),
                ),
            ),
        )

        fitted = fit_discord_payload(payload)

        self.assertLess(len(fitted.embeds[0].fields), 25)
        self.assertLessEqual(payload_embed_char_count(fitted), TARGET_TOTAL_EMBED_CHARS)
        self.assertIn("omitted", fitted.embeds[-1].footer)


if __name__ == "__main__":
    unittest.main()

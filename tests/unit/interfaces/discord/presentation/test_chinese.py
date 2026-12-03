"""Script choices change Discord presentation without changing action data."""

from dataclasses import replace
import unittest
from unittest.mock import AsyncMock

from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from anki_builder_app.interfaces.discord.presentation.adapter import (
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.models import (
    DiscordMessagePayload,
    DiscordEmbedSpec,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_preview_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    example_option_label,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
)
from tests.helpers.selective_add_views import selective_preview


class ChineseDisplayTests(unittest.IsolatedAsyncioTestCase):
    def test_adjacent_links_protect_only_destinations_and_titles(self):
        samples = (
            "[學習](https://example.org/a)與[讀書](https://example.org/b)",
            "[學習](https://example.org/學習_(甲))與[讀書](https://example.org/b)",
            r"[學習](https://example.org/學習_\(甲\))與[讀書](https://example.org/b)",
            '[學習](https://example.org/a "標題(甲)")與[讀書](https://example.org/b)',
            "[學習](<https://example.org/學習>)與[讀書](https://example.org/b)",
        )
        for value in samples:
            with self.subTest(value=value):
                converted = ChineseDisplayFormatter("simplified", "zh").text(value)
                self.assertEqual(
                    converted,
                    value.replace("[學習]", "[学习]").replace("與[讀書]", "与[读书]"),
                )
                self.assertEqual(
                    ChineseDisplayFormatter("both", "zh").text(value), value
                )
                self.assertEqual(
                    ChineseDisplayFormatter("simplified", "ja").text(value), value
                )
        traditional = ChineseDisplayFormatter("traditional", "zh")
        self.assertEqual(
            traditional.text(
                "[学习](https://example.org/学习)与[读书](https://example.org/b)"
            ),
            "[學習](https://example.org/学习)與[讀書](https://example.org/b)",
        )

    def test_forms_sentences_links_readings_and_identical_forms(self):
        for mode, word, sentence in (
            ("both", "學習 / 学习", "我喜歡學習。"),
            ("simplified", "学习", "我喜欢学习。"),
            ("traditional", "學習", "我喜歡學習。"),
        ):
            with self.subTest(mode=mode):
                display = ChineseDisplayFormatter(mode, "zh")
                self.assertEqual(display.word("學習", "学习"), word)
                self.assertEqual(display.word("人", "人"), "人")
                self.assertEqual(display.text("我喜歡學習。"), sentence)
                self.assertEqual(
                    display.text("xué xí / xue2 xi2 · learn **English**"),
                    "xué xí / xue2 xi2 · learn **English**",
                )
                self.assertEqual(
                    display.text("[學習](https://example.org/學習)"),
                    f"[{display.text('學習')}](https://example.org/學習)",
                )
                self.assertEqual(
                    display.text("https://example.org/學習 <@123>"),
                    "https://example.org/學習 <@123>",
                )
        self.assertEqual(
            ChineseDisplayFormatter("traditional", "zh").word("", "学习"), "學習"
        )
        self.assertEqual(
            ChineseDisplayFormatter("simplified", "zh").word("學習", ""), "学习"
        )
        # The dictionary knows which traditional form this word uses.
        self.assertEqual(
            ChineseDisplayFormatter("traditional", "zh").word("乾", "干"), "乾"
        )
        self.assertEqual(
            ChineseDisplayFormatter("traditional", "zh").word("幹", "干"), "幹"
        )

    def test_japanese_is_unchanged_and_long_options_convert_before_truncation(self):
        source = "學習 / 学习 " * 30
        self.assertEqual(
            ChineseDisplayFormatter("traditional", "ja").text(source), source
        )
        display = ChineseDisplayFormatter("simplified", "zh")
        # Collapsing pairs before sizing fits more complete words.
        self.assertEqual(display.option(source, 12), "学习 学习 学习...")

    def test_example_labels_leave_candidate_identity_and_audio_input_intact(self):
        candidate = SelectiveExampleCandidate(
            "original:學習",
            "我喜歡學習。",
            "I like learning.",
            "Corpus",
            "corpus",
            "Corpus",
            "",
        )
        display = ChineseDisplayFormatter("simplified", "zh")
        self.assertEqual(
            example_option_label(candidate, display=display), "我喜欢学习。"
        )
        self.assertEqual(candidate.option_id, "original:學習")
        self.assertEqual(candidate.text, "我喜歡學習。")

    async def test_real_add_payload_and_adapter_preserve_original_preview(self):
        preview = replace(
            selective_preview(), term="學習", primary="學習", secondary="学习"
        )
        original = preview
        for mode, label in (
            ("both", "學習 / 学习"),
            ("simplified", "学习"),
            ("traditional", "學習"),
        ):
            display = ChineseDisplayFormatter(mode, "zh")
            send = AsyncMock()
            await send_discord_payload(
                send,
                selective_preview_payload(preview, display=display),
                display=display,
            )
            self.assertIn(label, send.await_args.kwargs["embeds"][0].title)
        self.assertEqual(preview, original)
        self.assertEqual(preview.primary, "學習")
        self.assertEqual(preview.secondary, "学习")

    async def test_message_budget_and_identifiers(self):
        display = ChineseDisplayFormatter("simplified", "zh")
        payload = DiscordMessagePayload(
            embeds=(
                DiscordEmbedSpec(
                    title="學習 / 学习",
                    description="學習" * 2400,
                    footer="profile=學習 note=123",
                ),
            )
        )
        send = AsyncMock()
        await send_discord_payload(send, payload, display=display)
        embed = send.await_args.kwargs["embeds"][0]
        self.assertEqual(embed.title, "学习")
        self.assertLessEqual(len(embed.description), 4096)
        self.assertNotIn("學", embed.description)
        self.assertEqual(embed.footer.text, "profile=學習 note=123")
        self.assertEqual(payload.embeds[0].title, "學習 / 学习")

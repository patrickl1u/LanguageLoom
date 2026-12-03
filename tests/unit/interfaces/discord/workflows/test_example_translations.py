"""Display translation batching, fallback and pending-work contracts."""

import unittest

from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)


from tests.helpers.example_translations import (
    Translator,
    Executor,
    HeldExecutor,
    service,
)


class ExampleTranslationTests(unittest.IsolatedAsyncioTestCase):
    async def test_count_and_utf8_byte_limits_preserve_order_and_exact_boundaries(self):
        translator = Translator()
        translations, cache = service(translator), ExampleTranslationCache()
        first, second = "學" * 16666, "習" * 16666  # Each JSON string is 50,000 bytes.
        small = tuple(f"句{i}" for i in range(51))
        oversized = "文" * 40000
        await translations.prepare(cache, (first, second, oversized, *small), user_id=123)
        self.assertEqual(
            [call[0] for call in translator.calls],
            [(first, second), small[:50], small[50:]],
        )
        self.assertEqual(cache.english[oversized], "")
        self.assertFalse(cache.pending)

    async def test_whole_choice_set_uses_one_ordered_list_and_only_new_text_is_translated(
        self,
    ):
        translator = Translator()
        translations, cache = service(translator), ExampleTranslationCache()
        texts = tuple(f"學習{i}。" for i in range(12))
        await translations.prepare(cache, (*texts, texts[0]), user_id=123)
        await translations.prepare(cache, texts, user_id=123)
        await translations.prepare(cache, (texts[1], "新句子。"), user_id=123)
        self.assertEqual(
            translator.calls, [(texts, "ZH", "en-US"), (("新句子。",), "ZH", "en-US")]
        )
        self.assertEqual(cache.english[texts[7]], f"English {texts[7]}")

    async def test_timeout_retains_one_pending_operation_and_reuses_late_result(self):
        translator, executor, cache = (
            Translator(),
            HeldExecutor(),
            ExampleTranslationCache(),
        )
        translations = service(translator, executor, wait_seconds=0)
        await translations.prepare(cache, ("學習。",), user_id=123)
        await executor.started.wait()
        await translations.prepare(cache, ("學習。",), user_id=123)
        self.assertEqual(executor.users, [123])
        self.assertFalse(executor.cancelled)
        executor.release.set()
        await translations.aclose()
        await translations.prepare(cache, ("學習。",), user_id=123)
        self.assertEqual(len(translator.calls), 1)
        self.assertEqual(cache.english, {"學習。": "English 學習。"})

    async def test_missing_credentials_errors_malformed_and_blank_results_do_not_retry(
        self,
    ):
        for translator in (
            None,
            Translator(RuntimeError("quota")),
            Translator(("one",)),
            Translator(("  ", "second")),
            Translator((1, "second")),
        ):
            with self.subTest(translator=translator):
                translations, cache = service(translator), ExampleTranslationCache()
                await translations.prepare(cache, ("甲。", "乙。"), user_id=123)
                await translations.prepare(cache, ("甲。", "乙。"), user_id=123)
                self.assertEqual(cache.english["甲。"], "")
                self.assertFalse(cache.pending)
                if translator:
                    self.assertEqual(len(translator.calls), 1)

    async def test_sessions_are_isolated_and_oversized_text_is_not_sent_or_truncated(
        self,
    ):
        translator, executor = Translator(), Executor()
        translations = service(translator, executor)
        for user in (123, 456):
            await translations.prepare(
                ExampleTranslationCache(), ("學習。",), user_id=user
            )
        self.assertEqual(executor.users, [123, 456])
        cache = ExampleTranslationCache()
        text = "學" * 50000
        await translations.prepare(cache, (text,), user_id=123)
        self.assertEqual(len(translator.calls), 2)
        self.assertEqual(cache.english[text], "")

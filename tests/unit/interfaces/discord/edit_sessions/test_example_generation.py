"""Manual generation retains corpus evidence and confirmed draft choices."""

from dataclasses import replace
import unittest

from anki_builder_app.deck_content.workflows.selective_add_models import custom_selective_example_candidate
from anki_builder_app.interfaces.discord.edit_sessions.example_generation import ManualExampleGeneration


class ManualExampleGenerationTests(unittest.TestCase):
    def test_replacement_batches_preserve_corpus_and_confirmed_ai_identity(self):
        state = ManualExampleGeneration()
        corpus = custom_selective_example_candidate("corpus", "我每天学习中文。")
        generated = replace(corpus, option_id="llm:0", text="她正在学习汉字。", source_label="AI generated")
        pool = state.publish("sense", (corpus,), (generated,), corpus)
        confirmed = state.visible("sense", pool)[0]
        self.assertEqual(confirmed.text, generated.text)
        self.assertEqual(confirmed.source_label, generated.source_label)
        state.switch("sense")
        self.assertEqual(state.visible("sense", pool), (corpus,))
        self.assertEqual(state.alternate_label("sense", pool), "Show AI examples")
        replacement = replace(generated, text="我们一起学习吧。")
        pool = state.publish("sense", pool, (replacement,), confirmed)
        newest = state.visible("sense", pool)[0]
        self.assertNotEqual(newest.option_id, confirmed.option_id)
        self.assertIn(confirmed, pool)
        self.assertIs(pool[0], corpus)
        self.assertEqual(state.visible("other-sense", pool), pool)

    def test_duplicates_empty_and_changed_lookup_do_not_replace_original_records(self):
        state = ManualExampleGeneration()
        corpus = custom_selective_example_candidate("corpus", "我买了一本书。")
        duplicate = replace(corpus, option_id="ai", source_label="AI generated")
        self.assertEqual(state.publish("sense", (corpus,), (duplicate,), None), (corpus,))
        generated = replace(duplicate, text="他买了一个苹果。")
        pool = state.publish("sense", (corpus,), (generated,), None)
        changed = (replace(corpus, text="她买了两张票。"),)
        self.assertEqual(state.visible("sense", changed), changed)
        self.assertEqual(state.alternate_label("sense", changed), "")
        self.assertEqual(state.publish("sense", pool, (), None), pool)

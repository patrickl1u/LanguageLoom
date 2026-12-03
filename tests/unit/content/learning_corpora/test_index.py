"""Round trips, purpose boundaries, grade labels and bounded multilingual search."""

from dataclasses import replace
import time
import unittest

from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index, sentence_identity
from anki_builder_app.content.learning_corpora.models import LearningSentence


class LearningCorpusIndexTests(unittest.TestCase):
    def test_round_trip_deduplicates_per_source_preserves_original_and_reopens(self):
        row = LearningSentence("hsk19", "我喜欢学习中文。", "", "教材/2级/a.txt#line-1", "A：我喜欢学习中文。", "2")
        rows = [row, replace(row, ref="duplicate"), replace(row, source_id="cft", ref="story:1")]
        payload = build_index(rows, purpose="bot", inputs={"fixture": "abc"})
        self.assertEqual(payload, build_index(rows, purpose="bot", inputs={"fixture": "abc"}))
        for _ in range(2):
            index = LearningCorpusIndex(payload, purpose="bot")
            try:
                found = index.lookup(("學習", "学习"), deadline_monotonic=time.monotonic()+2, prefer_low_levels=True)
                self.assertEqual({r.source_id for r in found}, {"hsk19", "cft"})
                self.assertEqual(next(r for r in found if r.source_id == "hsk19"), row)
                self.assertEqual(index.lookup(("不存在",), deadline_monotonic=time.monotonic()+2, prefer_low_levels=True), ())
                self.assertEqual(index.lookup(("学习",), deadline_monotonic=0, prefer_low_levels=True), ())
                self.assertEqual(sentence_identity(found[0]), sentence_identity(found[0]))
            finally:
                index.close()

    def test_research_supports_all_four_but_cannot_be_loaded_by_bot(self):
        rows = [LearningSentence(source, "我喜欢学习中文。", "", source, "我喜欢学习中文。") for source in ("hsk19", "hsk-annotated", "cft", "c3")]
        payload = build_index(rows, purpose="research", inputs={})
        research = LearningCorpusIndex(payload, purpose="research")
        try:
            self.assertEqual(set(research.source_ids), {row.source_id for row in rows})
        finally:
            research.close()
        with self.assertRaisesRegex(ValueError, "purpose/schema mismatch"):
            LearningCorpusIndex(payload, purpose="bot")
        bot = LearningCorpusIndex(build_index(rows, purpose="bot", inputs={}), purpose="bot")
        try:
            self.assertEqual(set(bot.source_ids), {row.source_id for row in rows})
        finally:
            bot.close()

    def test_beginner_retrieval_gives_low_level_labels_room_in_a_bounded_pool(self):
        hard = LearningSentence("hsk19", "我喜欢学习语言。", "", "advanced", "original", "6")
        low = LearningSentence("hsk19", "我每天都喜欢学习中文。", "", "beginner", "original", "2")
        index = LearningCorpusIndex(build_index([hard, low], purpose="bot", inputs={}), purpose="bot")
        try:
            self.assertEqual(index.lookup(("学习",), deadline_monotonic=time.monotonic()+2, prefer_low_levels=True, per_source=1), (low,))
            self.assertEqual(index.lookup(("学习",), deadline_monotonic=time.monotonic()+2, prefer_low_levels=False, per_source=1), (hard,))
        finally:
            index.close()

    def test_source_selection_limits_lookup_without_widening_empty_or_unknown_filters(self):
        rows = [LearningSentence(source, "我喜欢学习中文。", "", source, "我喜欢学习中文。")
                for source in ("hsk19", "hsk-annotated", "cft", "c3")]
        index = LearningCorpusIndex(build_index(rows, purpose="bot", inputs={}), purpose="bot")
        self.addCleanup(index.close)
        for source in index.source_ids:
            with self.subTest(source=source):
                found = index.lookup(
                    ("学习",), deadline_monotonic=time.monotonic()+2,
                    prefer_low_levels=False, source_ids=frozenset({source}),
                )
                self.assertEqual(found, tuple(row for row in rows if row.source_id == source))
        for source_ids in (frozenset(), frozenset({"unknown"}), frozenset({"hsk19", "unknown"})):
            with self.subTest(source_ids=source_ids):
                self.assertEqual(index.lookup(
                    ("学习",), deadline_monotonic=time.monotonic()+2,
                    prefer_low_levels=True, source_ids=source_ids,
                ), ())
        self.assertEqual(
            {row.source_id for row in index.lookup(
                ("学习",), deadline_monotonic=time.monotonic()+2,
                prefer_low_levels=True, source_ids=None,
            )},
            set(index.source_ids),
        )

    def test_retains_distinct_written_forms_until_dictionary_checks(self):
        rows = [LearningSentence("cft", text, "", f"story:{i}", text)
                for i, text in enumerate(("他太丑了。", "他太醜了。"))]
        index = LearningCorpusIndex(build_index(rows, purpose="bot", inputs={}), purpose="bot")
        try:
            result = index.lookup(("丑",), deadline_monotonic=time.monotonic()+2, prefer_low_levels=True)
            self.assertEqual({r.text for r in result}, {r.text for r in rows})
        finally:
            index.close()


if __name__ == "__main__":
    unittest.main()

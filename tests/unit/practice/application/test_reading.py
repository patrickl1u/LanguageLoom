"""Tests for practice reading drill generation."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.practice.application.reading import (
    LLMReadingDrillProvider,
    _all_answers_are_unknown,
    _build_generation_prompt,
    _build_grading_prompt,
    _loads_json_object,
    _normalize_answer_count,
    _parse_grade_items,
    _parse_questions,
    _parse_score,
    _questions_from_json,
    _unknown_answers_grade,
)
from anki_builder_app.practice.domain.models import (
    PassageDraft,
    PracticeCard,
    ReadingDrill,
    ReadingQuestion,
)
from anki_builder_app.practice.infrastructure.corpus.reading_context import NullReadingContextProvider
from anki_builder_app.practice.infrastructure.persistence.passage_cache import PracticePassageCache


class PracticeReadingPreparedPassageTests(unittest.TestCase):
    def test_cached_passage_is_consumed_by_default(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache, card = _cache_with_ready_passage(Path(temp_dir))
            provider = LLMReadingDrillProvider(
                FakeLLM('{"questions":[{"question":"unused","answer":"unused"}]}'),
                context_provider=NullReadingContextProvider(),
                passage_cache=cache,
            )

            drill = provider.generate((card,), user_id=123)
            remaining = cache.next_ready_for_cards(123, (card,))

        self.assertEqual(drill.questions[0].question, "\u4e3a\u4ec0\u4e48\uff1f")
        self.assertIsNone(remaining)

    def test_cached_passage_can_be_reused_without_consuming_for_tests(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache, card = _cache_with_ready_passage(Path(temp_dir))
            provider = LLMReadingDrillProvider(
                FakeLLM('{"questions":[{"question":"unused","answer":"unused"}]}'),
                context_provider=NullReadingContextProvider(),
                passage_cache=cache,
                consume_prepared_passages=False,
            )

            drill = provider.generate((card,), user_id=123)
            remaining = cache.next_ready_for_cards(123, (card,))

        self.assertEqual(drill.passage, "\u524d\u6587\u3002\n\u52a1\u5b9e\u7684\u65b9\u6cd5\u53ef\u9760\u3002\n\u540e\u6587\u3002")
        self.assertEqual(drill.questions[0].question, "\u4e3a\u4ec0\u4e48\uff1f")
        self.assertIsNotNone(remaining)

    def test_generation_and_grading_prompts_require_chinese_json_values(self) -> None:
        card = _card()
        generation_prompt = _build_generation_prompt((card,), card.example_text)
        self.assertIn("\u7b80\u4f53\u4e2d\u6587", generation_prompt)
        self.assertIn("\u4e0d\u8981\u4f7f\u7528\u82f1\u6587", generation_prompt)

        drill = ReadingDrill(
            cards=(card,),
            passage=card.example_text,
            questions=(ReadingQuestion("\u4ec0\u4e48\u65b9\u6cd5\u53ef\u9760\uff1f", "\u52a1\u5b9e\u7684\u65b9\u6cd5\u3002"),),
        )
        grading_prompt = _build_grading_prompt(drill, ("\u52a1\u5b9e\u7684\u65b9\u6cd5\u3002",))
        self.assertIn("\u7b80\u4f53\u4e2d\u6587", grading_prompt)
        self.assertIn("\u4e0d\u8981\u4f7f\u7528\u82f1\u6587\u53cd\u9988", grading_prompt)

    def test_question_json_parser_handles_blank_invalid_and_partial_items(self) -> None:
        self.assertEqual(_questions_from_json(""), ())
        self.assertEqual(_questions_from_json("not json"), ())
        questions = _questions_from_json(
            '[{"question":"\u554f\u984c\uff1f","answer":"\u7b54\u6848"},'
            '{"question":"","answer":"missing"},"bad"]'
        )

        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0].question, "\u95ee\u9898\uff1f")

    def test_answer_normalization_and_unknown_grade_cover_missing_answers(self) -> None:
        drill = _drill(question_count=2)

        self.assertEqual(_normalize_answer_count(drill, (" one ",)), ("one", ""))
        self.assertTrue(_all_answers_are_unknown(("IDK", "\u4e0d\u77e5\u9053\u3002")))
        self.assertFalse(_all_answers_are_unknown(("answer", "")))
        grade = _unknown_answers_grade(drill)
        self.assertEqual(grade.score, 0.0)
        self.assertEqual(len(grade.results), 2)

    def test_json_loader_extracts_repairs_and_rejects_malformed_payloads(self) -> None:
        repaired = _loads_json_object('{"score": 1\n"overall_feedback": "ok",}')
        self.assertEqual(repaired, {"score": 1, "overall_feedback": "ok"})
        self.assertEqual(_loads_json_object('prefix {"correct": True} suffix'), {"correct": True})
        with self.assertRaisesRegex(ValueError, "JSON object"):
            _loads_json_object("no object")
        with self.assertRaisesRegex(ValueError, "malformed JSON"):
            _loads_json_object('{"score": [}')

    def test_question_parser_rejects_missing_or_unusable_questions(self) -> None:
        with self.assertRaisesRegex(ValueError, "include questions"):
            _parse_questions({})
        with self.assertRaisesRegex(ValueError, "usable questions"):
            _parse_questions([{"question": "", "answer": ""}, "bad"])

    def test_grade_item_and_score_parsers_apply_defaults_and_bounds(self) -> None:
        with self.assertRaisesRegex(ValueError, "include results"):
            _parse_grade_items({})
        items = _parse_grade_items(
            [
                {"question_num": 0, "correct": True, "feedback": " good "},
                "bad",
                {"correct": False},
            ]
        )
        self.assertEqual([(item.question_num, item.correct) for item in items], [(1, True), (3, False)])
        self.assertEqual(items[0].feedback, "good")
        self.assertEqual(_parse_score("bad"), 0.0)
        self.assertEqual(_parse_score(-1), 0.0)
        self.assertEqual(_parse_score(2), 1.0)


class FakeLLM:
    def __init__(self, response: str) -> None:
        self.response = response

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        del system_prompt, user_prompt
        return self.response


def _cache_with_ready_passage(temp_dir: Path) -> tuple[PracticePassageCache, PracticeCard]:
    cache = PracticePassageCache(temp_dir / "practice.sqlite3")
    card = _card()
    cache.insert_ready(
        PassageDraft(
            user_id=123,
            card=card,
            source="general",
            ref="globalvoices:10",
            passage="\u524d\u6587\u3002\n\u52a1\u5b9e\u7684\u65b9\u6cd5\u53ef\u9760\u3002\n\u540e\u6587\u3002",
            anchor_sentence="\u52a1\u5b9e\u7684\u65b9\u6cd5\u53ef\u9760\u3002",
            questions_json='[{"question":"\u4e3a\u4ec0\u4e48\uff1f","answer":"\u56e0\u4e3a\u53ef\u9760\u3002"}]',
        )
    )
    return cache, card


def _card() -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="1",
        traditional="\u52d9\u5be6",
        simplified="\u52a1\u5b9e",
        pos="adj",
        pinyin="wu4 shi2",
        definition_html="practical",
        definition_text="practical",
        example_html="\u52a1\u5b9e\u7684\u65b9\u6cd5\u53ef\u9760\u3002",
        example_text="\u52a1\u5b9e\u7684\u65b9\u6cd5\u53ef\u9760\u3002",
        alt_forms=(),
        fields={},
    )


def _drill(*, question_count: int) -> ReadingDrill:
    return ReadingDrill(
        cards=(_card(),),
        passage="passage",
        questions=tuple(
            ReadingQuestion(f"question {index}", f"answer {index}")
            for index in range(1, question_count + 1)
        ),
    )


if __name__ == "__main__":
    unittest.main()

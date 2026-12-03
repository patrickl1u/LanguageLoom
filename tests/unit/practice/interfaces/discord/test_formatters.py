"""Tests for practice Discord presentation payloads."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.domain.activity import DrillTypeStats, PracticeStats
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    PracticePlan,
    QuizPrompt,
    QuizResult,
    ReadingDrill,
    ReadingGrade,
    ReadingGradeItem,
    ReadingQuestion,
    WritingDrill,
    WritingGrade,
    WritingGradeItem,
    WeakPracticeCard,
)
from anki_builder_app.practice.interfaces.discord.activity_formatters import practice_stats_payload
from anki_builder_app.practice.interfaces.discord.formatters import (
    PRACTICE_GREEN,
    PRACTICE_RED,
    PRACTICE_YELLOW,
    audio_passage_grade_payload,
    audio_passage_questions_payload,
    card_list_payload,
    daily_plan_payload,
    dictation_prompt_payload,
    dictation_result_payload,
    drill_summary_payload,
    empty_state_payload,
    error_payload,
    format_quiz_word_bank,
    practice_help_text,
    practice_menu_payload,
    quiz_prompt_payload,
    quiz_result_payload,
    reading_drill_payload,
    reading_grade_payload,
    split_numbered_answers,
    status_payload,
    weak_cards_payload,
    writing_drill_payload,
    writing_grade_payload,
)
from anki_builder_app.practice.interfaces.discord.text import CHINESE_PRACTICE_TEXT, ENGLISH_PRACTICE_TEXT


class PracticeFormatterTests(unittest.TestCase):
    def test_menu_and_plan_payloads_are_chinese_embeds(self) -> None:
        menu = practice_menu_payload().embeds[0]
        self.assertEqual(menu.title, "练习中心")
        self.assertIn("下拉菜单", menu.description)
        self.assertTrue(any(field.name == "理解" for field in menu.fields))

        plan = PracticePlan(
            due_count=0,
            missed_count=1,
            weak_count=2,
            recommendations=("做近期错题填空。", "做造句练习。"),
            reason="近期错题最值得优先修复。",
        )
        embed = daily_plan_payload(plan).embeds[0]
        self.assertEqual(embed.title, "今日学习计划")
        self.assertIn("近期错题", embed.description)

        due_plan = PracticePlan(
            due_count=3,
            missed_count=0,
            weak_count=0,
            recommendations=(),
            reason="",
        )
        due_embed = daily_plan_payload(due_plan).embeds[0]
        self.assertIn("纳入今天的练习", due_embed.description)
        self.assertNotIn("先处理 Anki", due_embed.description)

    def test_quiz_and_drill_payloads_use_chinese_copy(self) -> None:
        card = _card()
        prompt = QuizPrompt(
            card=card,
            prompt_text="____的方法可靠。",
            answer_forms=("务实",),
            choices=("务实", "争夺"),
        )
        quiz = quiz_prompt_payload(prompt).embeds[0]
        self.assertEqual(quiz.title, "填空题")
        self.assertIn("词库", [field.name for field in quiz.fields])
        self.assertNotIn("Word bank", "\n".join(field.value for field in quiz.fields))

        reading = ReadingDrill(
            cards=(card,),
            passage="务实的方法可靠。",
            questions=(ReadingQuestion("什么方法可靠？", "务实的方法。"),),
        )
        self.assertEqual(reading_drill_payload(reading).embeds[0].title, "阅读练习")
        self.assertEqual(dictation_prompt_payload(card).embeds[0].title, "听写练习")

        writing = WritingDrill(cards=(card,), prompt_text="请造句。")
        self.assertEqual(writing_drill_payload(writing).embeds[0].title, "造句练习")

    def test_grade_and_stats_payloads_are_chinese_embeds(self) -> None:
        reading_grade = ReadingGrade((ReadingGradeItem(1, False, "请回到原文。"),), 0.4, "继续练习。")
        self.assertEqual(reading_grade_payload(reading_grade).embeds[0].title, "阅读结果")

        writing_grade = WritingGrade(
            (WritingGradeItem("务实", False, False, "缺少目标词。"),),
            0.2,
            "请补一句。",
        )
        self.assertEqual(writing_grade_payload(writing_grade).embeds[0].title, "造句结果")

        stats = PracticeStats(
            timezone_name="UTC",
            today_correct=1,
            today_total=2,
            week_correct=3,
            week_total=4,
            most_missed=(("务实", 2),),
            drill_types=(DrillTypeStats("audio_passage", 1, 2, 0.5),),
            drill_streak_days=1,
            drill_items_correct=2,
            drill_items_total=3,
        )
        stats_embed = practice_stats_payload(stats).embeds[0]
        self.assertEqual(stats_embed.title, "练习统计")
        self.assertIn("听力理解", "\n".join(field.value for field in stats_embed.fields))

    def test_empty_state_payload_has_next_step_field(self) -> None:
        embed = empty_state_payload("没有可用材料", "没有找到带例句的卡片。", "先补充例句。").embeds[0]

        self.assertEqual(embed.title, "没有可用材料")
        self.assertEqual(embed.fields[0].name, "可以试试")

    def test_payloads_can_render_english_ui(self) -> None:
        card = _card()
        menu = practice_menu_payload(text=ENGLISH_PRACTICE_TEXT).embeds[0]
        self.assertEqual(menu.title, "Practice Center")
        self.assertTrue(any(field.name == "Comprehension" for field in menu.fields))
        self.assertEqual(ENGLISH_PRACTICE_TEXT.exercise_options[0].label, "Study")

        prompt = QuizPrompt(
            card=card,
            prompt_text="____的方法可靠。",
            answer_forms=("务实",),
            choices=("务实", "争夺"),
        )
        quiz = quiz_prompt_payload(prompt, text=ENGLISH_PRACTICE_TEXT).embeds[0]
        self.assertEqual(quiz.title, "Cloze")
        self.assertIn("Word Bank", [field.name for field in quiz.fields])

        writing = WritingDrill(cards=(card,), prompt_text="请造句。")
        writing_embed = writing_drill_payload(writing, text=ENGLISH_PRACTICE_TEXT).embeds[0]
        self.assertEqual(writing_embed.title, "Sentence Writing")
        self.assertIn("Write one natural Mandarin sentence", writing_embed.description)

        stats = PracticeStats(
            timezone_name="UTC",
            today_correct=1,
            today_total=2,
            week_correct=3,
            week_total=4,
            most_missed=(("务实", 2),),
            drill_types=(DrillTypeStats("audio_passage", 1, 2, 0.5),),
            drill_streak_days=1,
            drill_items_correct=2,
            drill_items_total=3,
        )
        stats_embed = practice_stats_payload(stats, text=ENGLISH_PRACTICE_TEXT).embeds[0]
        self.assertEqual(stats_embed.title, "Practice Stats")
        self.assertIn("Listening", "\n".join(field.value for field in stats_embed.fields))

    def test_language_packs_have_matching_string_keys(self) -> None:
        self.assertEqual(set(CHINESE_PRACTICE_TEXT.strings), set(ENGLISH_PRACTICE_TEXT.strings))

    def test_status_help_and_drill_summary_helpers_cover_optional_fields(self) -> None:
        self.assertIn("/practice", practice_help_text())
        self.assertEqual(status_payload("status", "message").embeds[0].title, "status")
        self.assertEqual(error_payload("error", "message").embeds[0].color, PRACTICE_RED)
        self.assertEqual(len(drill_summary_payload(2, 2, []).embeds[0].fields), 1)
        self.assertEqual(len(drill_summary_payload(1, 2, ["务实"]).embeds[0].fields), 2)

    def test_card_lists_cover_empty_truncation_and_definition_cleanup(self) -> None:
        cards = [PracticeCard(**{**_card().__dict__, "note_id": index}) for index in range(12)]
        cards[0] = PracticeCard(
            **{**cards[0].__dict__, "definition_text": "1. first2. second " + ("x" * 120)}
        )
        payload = card_list_payload("cards", cards).embeds[0]

        self.assertIn("first 2. second", payload.fields[0].value)
        self.assertEqual(len(payload.fields), 10)
        self.assertTrue(payload.footer)
        self.assertEqual(card_list_payload("cards", []).embeds[0].color, 0x586069)

    def test_weak_card_formatters_cover_empty_reasons_and_rankings(self) -> None:
        weak = WeakPracticeCard(_card(), (), 25, ("leech 标记",))
        no_evidence = WeakPracticeCard(_card(), (), 0, ())

        self.assertIn("leech", weak_cards_payload([weak]).embeds[0].fields[0].value)
        embed = weak_cards_payload([no_evidence]).embeds[0]
        self.assertIn("不足", embed.fields[0].value)
        self.assertEqual(weak_cards_payload([]).embeds[0].color, 0x586069)

    def test_quiz_formatters_cover_text_answers_and_both_results(self) -> None:
        card = _card()
        prompt = QuizPrompt(card, "____", card.answer_forms, ())
        self.assertIn("没有选项", format_quiz_word_bank(prompt))
        self.assertIn("频道输入", quiz_prompt_payload(prompt).embeds[0].fields[1].value)
        correct = QuizResult(True, card.simplified, card.answer_forms, card.example_text)
        incorrect = QuizResult(False, "wrong", card.answer_forms, card.example_text)

        self.assertEqual(quiz_result_payload(correct).embeds[0].color, PRACTICE_GREEN)
        wrong_embed = quiz_result_payload(incorrect).embeds[0]
        self.assertEqual(wrong_embed.color, PRACTICE_YELLOW)
        self.assertEqual(len(wrong_embed.fields), 2)

    def test_dictation_result_reveals_definition_only_after_miss(self) -> None:
        correct = dictation_result_payload(_card(), correct=True).embeds[0]
        missed = dictation_result_payload(_card(), correct=False).embeds[0]

        self.assertEqual(correct.color, PRACTICE_GREEN)
        self.assertEqual(len(correct.fields), 1)
        self.assertEqual(missed.color, PRACTICE_YELLOW)
        self.assertEqual(len(missed.fields), 2)

    def test_numbered_answer_parser_maps_gaps_and_line_fallbacks(self) -> None:
        self.assertEqual(split_numbered_answers("anything", 0), [])
        self.assertEqual(split_numbered_answers("1. first\n3) third", 3), ["first", "", "third"])
        self.assertEqual(split_numbered_answers("first\nsecond", 3), ["first", "second", ""])
        self.assertEqual(split_numbered_answers("single", 2), ["single", ""])

    def test_reading_audio_and_writing_payloads_cover_grade_branches(self) -> None:
        card = _card()
        drill = ReadingDrill(
            cards=(card,),
            passage="passage",
            questions=(ReadingQuestion("question", "answer"),),
        )
        grade = ReadingGrade(
            (ReadingGradeItem(1, True, ""), ReadingGradeItem(2, False, "retry")),
            0.7,
            "overall",
        )
        self.assertIn("passage", reading_drill_payload(drill).embeds[0].description)
        self.assertIn("retry", reading_grade_payload(grade).embeds[0].fields[1].value)
        self.assertIn("question", audio_passage_questions_payload(drill).embeds[0].fields[1].value)
        self.assertEqual(audio_passage_questions_payload(drill).embeds[0].title, "听力理解练习")
        audio_grade = audio_passage_grade_payload(drill, grade).embeds[0]
        self.assertIn("passage", audio_grade.fields[-1].value)

        writing = WritingDrill((card,), "请造句。")
        writing_grade = WritingGrade(
            (
                WritingGradeItem("务实", True, True, "good"),
                WritingGradeItem("遗漏", False, False, "missing"),
            ),
            0.8,
            "overall",
        )
        self.assertIn("请造句", writing_drill_payload(writing).embeds[0].description)
        self.assertIn("missing", writing_grade_payload(writing_grade).embeds[0].fields[1].value)
        self.assertIn(
            "practical",
            writing_drill_payload(writing, text=ENGLISH_PRACTICE_TEXT).embeds[0].description,
        )


def _card() -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="1",
        traditional="務實",
        simplified="务实",
        pos="adj",
        pinyin="wu4 shi2",
        definition_html="practical",
        definition_text="practical",
        example_html="务实的方法可靠。",
        example_text="务实的方法可靠。",
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()

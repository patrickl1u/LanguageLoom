"""Tests for practice writing drill generation and grading prompts."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.application.writing import (
    LLMSentenceWritingProvider,
    build_sentence_prompt,
    writing_register_grading_instruction,
    writing_register_instruction,
)
from anki_builder_app.practice.domain.models import PracticeCard, WritingDrill


class PracticeWritingTests(unittest.TestCase):
    def test_build_sentence_prompt_is_user_facing_chinese(self) -> None:
        prompt = build_sentence_prompt((_card(),))

        self.assertIn("请为每个词", prompt)
        self.assertIn("正式", prompt)
        self.assertIn("务实", prompt)
        self.assertNotIn("Write one natural Mandarin sentence", prompt)

    def test_register_instructions_are_chinese(self) -> None:
        self.assertIn("正式", writing_register_instruction())
        self.assertIn("书面", writing_register_grading_instruction())
        self.assertIn("中性", writing_register_instruction(target_register="neutral"))

    def test_grading_prompt_requires_chinese_feedback(self) -> None:
        fake_llm = FakeLLM(
            '{"results":[{"word":"务实","sentence_found":true,"correct":true,'
            '"feedback":"自然。"}],"score":0.9,"overall_feedback":"继续。"}'
        )
        provider = LLMSentenceWritingProvider(
            fake_llm,
            target_register="formal",
            register_grading_enabled=True,
        )
        drill = WritingDrill(cards=(_card(),), prompt_text="请造句。")

        grade = provider.grade(drill, "他的做法很务实。")

        self.assertEqual(grade.score, 0.9)
        self.assertIn("简体中文", fake_llm.calls[0][1])
        self.assertIn("不要使用英文反馈", fake_llm.calls[0][1])


class FakeLLM:
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[tuple[str, str]] = []

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.response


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
        example_html="",
        example_text="",
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()

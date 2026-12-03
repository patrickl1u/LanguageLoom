"""Tests for practice quiz construction and grading policy."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.domain.models import PracticeCard, QuizAttempt
from anki_builder_app.practice.domain.quiz_policy import (
    build_quiz_choices,
    build_quiz_prompt,
    grade_quiz_attempt,
    normalize_answer,
)


class QuizPolicyTests(unittest.TestCase):
    def test_prompt_requires_card_example_and_visible_answer_form(self) -> None:
        self.assertIsNone(build_quiz_prompt(None, []))
        self.assertIsNone(build_quiz_prompt(_card(1, example=""), []))
        self.assertIsNone(build_quiz_prompt(_card(1, word="target", example="no match"), []))

    def test_prompt_blanks_longest_answer_form_once(self) -> None:
        card = _card(
            1,
            word="short",
            example="long form then long form",
            traditional="long form",
            alt_forms=("long",),
        )

        prompt = build_quiz_prompt(card, [_card(2, word="other")])

        self.assertIsNotNone(prompt)
        assert prompt is not None
        self.assertEqual(prompt.prompt_text, "____ then long form")
        self.assertEqual(prompt.answer_forms, ("long form", "short", "long"))

    def test_choices_are_stable_deduplicated_and_limited(self) -> None:
        target = _card(10, word="target")
        candidates = [
            target,
            _card(11, word="one"),
            _card(12, word="two"),
            _card(13, word="three"),
            _card(14, word="four"),
            _card(15, word="one"),
        ]

        first = build_quiz_choices(target, candidates)
        second = build_quiz_choices(target, reversed(candidates))

        self.assertEqual(first, second)
        self.assertEqual(len(first), 4)
        self.assertEqual(len(set(first)), 4)
        self.assertIn("target", first)

    def test_grade_accepts_normalized_direct_answer(self) -> None:
        prompt = build_quiz_prompt(_card(1, word="answer"), [])
        assert prompt is not None

        result = grade_quiz_attempt(QuizAttempt(prompt=prompt, answer=" answer! "))

        self.assertTrue(result.correct)
        self.assertEqual(result.normalized_answer, "answer")
        self.assertEqual(result.selected_choice, "")

    def test_grade_resolves_numbered_choice_and_rejects_out_of_range_choice(self) -> None:
        target = _card(1, word="answer")
        prompt = build_quiz_prompt(target, [_card(2, word="wrong")])
        assert prompt is not None
        answer_index = prompt.choices.index("answer") + 1

        selected = grade_quiz_attempt(QuizAttempt(prompt=prompt, answer=f"option {answer_index}"))
        invalid = grade_quiz_attempt(QuizAttempt(prompt=prompt, answer="4"))

        self.assertTrue(selected.correct)
        self.assertEqual(selected.selected_choice, "answer")
        if len(prompt.choices) < 4:
            self.assertFalse(invalid.correct)
            self.assertEqual(invalid.selected_choice, "")

    def test_normalize_answer_removes_ascii_spacing_and_punctuation(self) -> None:
        self.assertEqual(normalize_answer(" a, b! "), "ab")


def _card(
    note_id: int,
    *,
    word: str = "target",
    example: str | None = None,
    traditional: str = "",
    alt_forms: tuple[str, ...] = (),
) -> PracticeCard:
    return PracticeCard(
        note_id=note_id,
        note_key=str(note_id),
        traditional=traditional or word,
        simplified=word,
        pos="n",
        pinyin="",
        definition_html="definition",
        definition_text="definition",
        example_html=example if example is not None else f"Use {word} here.",
        example_text=example if example is not None else f"Use {word} here.",
        alt_forms=alt_forms,
        fields={},
    )


if __name__ == "__main__":
    unittest.main()

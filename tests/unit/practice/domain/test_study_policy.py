"""Tests for practice study planning and weak-card policy."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.domain.models import CardProgress, PracticeCard
from anki_builder_app.practice.domain.study_policy import (
    build_daily_plan,
    cards_with_examples,
    score_weak_card,
    unique_cards,
)


class StudyPolicyTests(unittest.TestCase):
    def test_daily_plan_prioritizes_due_then_missed_then_weak(self) -> None:
        plan = build_daily_plan(due_count=2, missed_count=1, weak_count=3)

        self.assertEqual((plan.due_count, plan.missed_count, plan.weak_count), (2, 1, 3))
        self.assertIn("2", plan.recommendations[0])
        self.assertIn("到期", plan.reason)
        self.assertTrue(any("听力" in recommendation for recommendation in plan.recommendations))

    def test_daily_plan_reports_rest_state_when_no_cards_need_attention(self) -> None:
        plan = build_daily_plan(0, 0, 0)

        self.assertEqual(len(plan.recommendations), 1)
        self.assertIn("没有", plan.reason)

    def test_daily_plan_reason_falls_back_from_missed_to_weak(self) -> None:
        self.assertIn("错题", build_daily_plan(0, 1, 1).reason)
        self.assertIn("薄弱", build_daily_plan(0, 0, 1).reason)

    def test_weak_score_accumulates_progress_signals_and_caps_lapses(self) -> None:
        card = _card(1, tags="marked leech")
        progress = (
            CardProgress(
                card_id=11,
                note_id=1,
                queue=2,
                card_type=2,
                due=0,
                interval=2,
                factor=2500,
                reps=4,
                lapses=9,
                failed_recently=True,
                failed_today=True,
            ),
        )

        weak = score_weak_card(card, progress)

        self.assertEqual(weak.score, 190)
        self.assertEqual(
            weak.reasons,
            ("今天答错", "近期答错", "遗忘 9 次", "已经到期", "多次复习后间隔仍短", "leech 标记"),
        )

    def test_weak_score_is_zero_without_scheduler_signals(self) -> None:
        weak = score_weak_card(_card(1), ())

        self.assertEqual(weak.score, 0)
        self.assertEqual(weak.reasons, ())

    def test_card_filters_preserve_order_and_do_not_mutate_inputs(self) -> None:
        first = _card(1, example="example")
        duplicate = _card(1, example="different")
        blank = _card(2, example="  ")

        self.assertEqual(cards_with_examples([first, blank]), [first])
        self.assertEqual(unique_cards([first, duplicate, blank]), [first, blank])


def _card(note_id: int, *, example: str = "example", tags: str = "") -> PracticeCard:
    return PracticeCard(
        note_id=note_id,
        note_key=str(note_id),
        traditional=f"word-{note_id}",
        simplified=f"word-{note_id}",
        pos="n",
        pinyin="",
        definition_html="definition",
        definition_text="definition",
        example_html=example,
        example_text=example,
        alt_forms=(),
        fields={"Tags": tags},
    )


if __name__ == "__main__":
    unittest.main()

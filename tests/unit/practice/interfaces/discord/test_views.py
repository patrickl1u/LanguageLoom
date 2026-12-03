"""Tests for interactive practice Discord views."""

from __future__ import annotations

from types import SimpleNamespace
import asyncio
import unittest
from unittest.mock import AsyncMock

from anki_builder_app.practice.interfaces.discord.views import (
    ChatAnswerView,
    PracticeExerciseSelect,
    PracticeNextStepsView,
    PracticeRunRequest,
    QuizChoiceView,
)
from anki_builder_app.practice.interfaces.discord.text import ENGLISH_PRACTICE_TEXT


class PracticeViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_lock_rejects_other_users(self) -> None:
        view = ChatAnswerView(123, guild_id=456)
        interaction = FakeInteraction(user_id=999, guild_id=456)

        self.assertFalse(await view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once_with("这不是你的练习。", ephemeral=True)

    async def test_owner_lock_rejects_same_user_from_another_guild(self) -> None:
        view = ChatAnswerView(123, guild_id=456)
        interaction = FakeInteraction(user_id=123, guild_id=789)

        self.assertFalse(await view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once_with(
            "这不是你的练习。",
            ephemeral=True,
        )

    async def test_quiz_choice_button_records_answer_and_disables_view(self) -> None:
        view = QuizChoiceView(123, ("务实", "争夺"), guild_id=456)
        button = _item_with_label(view, "1. 务实")
        interaction = FakeInteraction()

        await button.callback(interaction)

        self.assertEqual(view.submission.answer, "务实")
        self.assertTrue(all(getattr(child, "disabled", False) for child in view.children))
        interaction.response.edit_message.assert_awaited_once_with(view=view)

    async def test_single_script_choice_label_submits_original_answer(self) -> None:
        from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
        for mode, label in (("both", "學習"), ("simplified", "学习"), ("traditional", "學習")):
            view = QuizChoiceView(123, ("學習",), guild_id=456,
                                  display=ChineseDisplayFormatter(mode, "zh"))
            self.addCleanup(view.stop)
            await _item_with_label(view, f"1. {label}").callback(FakeInteraction())
            self.assertEqual(view.submission.answer, "學習")

    async def test_practice_select_dispatches_full_request(self) -> None:
        calls = []

        async def runner(interaction, request):
            calls.append((interaction, request))

        select = PracticeExerciseSelect(
            base_request=PracticeRunRequest("recommended", count=3, days=7),
            runner=runner,
        )
        select._values = ["reading"]
        interaction = FakeInteraction()

        await select.callback(interaction)

        self.assertEqual(calls[0][1], PracticeRunRequest("reading", count=3, days=7))

    async def test_repeat_acknowledges_once_and_rejects_already_delivered_click(self):
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def runner(interaction, request):
            calls.append(request)
            started.set()
            await release.wait()
        view = PracticeNextStepsView(123, guild_id=456, repeat_request=PracticeRunRequest("quiz"), runner=runner, text=ENGLISH_PRACTICE_TEXT)
        first = FakeInteraction()
        task = asyncio.create_task(view.repeat.callback(first))
        try:
            await started.wait()
            self.assertIn("Preparing", first.response.edit_message.await_args.kwargs["content"])
            duplicate = FakeInteraction()
            await view.repeat.callback(duplicate)
            self.assertTrue(duplicate.response.send_message.await_args.kwargs["ephemeral"])
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
            await task
        self.assertTrue(view.is_finished())
        self.assertIsNone(first.message.edit.await_args.kwargs["view"])

    async def test_next_steps_disable_before_dispatch(self) -> None:
        calls = []

        async def runner(interaction, request):
            calls.append((interaction, request))

        view = PracticeNextStepsView(
            123,
            guild_id=456,
            repeat_request=PracticeRunRequest("reading", count=3, days=7),
            runner=runner,
        )
        interaction = FakeInteraction()
        button = _item_with_label(view, "再来一次")

        await button.callback(interaction)

        self.assertEqual(calls[0][1], PracticeRunRequest("reading", count=3, days=7))
        self.assertTrue(all(getattr(child, "disabled", False) for child in view.children))
        interaction.response.edit_message.assert_awaited_once_with(content=view.text.s("next_preparing"), view=view)

    async def test_views_can_render_english_labels(self) -> None:
        view = QuizChoiceView(
            123,
            ("务实", "争夺"),
            guild_id=456,
            text=ENGLISH_PRACTICE_TEXT,
        )
        labels = {getattr(child, "label", "") for child in view.children}
        self.assertIn("Manual Input", labels)
        self.assertIn("Skip", labels)

        select = PracticeExerciseSelect(
            base_request=PracticeRunRequest("recommended"),
            runner=AsyncMock(),
            text=ENGLISH_PRACTICE_TEXT,
        )
        self.assertEqual(select.placeholder, "Choose an exercise...")
        self.assertIn("Study", {option.label for option in select.options})

        locked = ChatAnswerView(123, guild_id=456, text=ENGLISH_PRACTICE_TEXT)
        interaction = FakeInteraction(user_id=999, guild_id=456)
        self.assertFalse(await locked.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once_with(
            "This is not your practice session.",
            ephemeral=True,
        )

    async def test_chat_answer_view_cancel_records_cancelled_submission(self) -> None:
        view = ChatAnswerView(123, guild_id=456)
        interaction = FakeInteraction()
        button = _item_with_label(view, "取消")

        await button.callback(interaction)

        self.assertTrue(view.submission.cancelled)
        self.assertTrue(all(getattr(child, "disabled", False) for child in view.children))
        interaction.response.edit_message.assert_awaited_once_with(view=view)

    async def test_manual_quiz_button_requests_chat_answer(self) -> None:
        view = QuizChoiceView(123, ("务实", "争夺"), guild_id=456)
        interaction = FakeInteraction()
        button = _item_with_label(view, "手动输入")

        await button.callback(interaction)

        self.assertTrue(view.submission.manual_requested)
        self.assertTrue(all(getattr(child, "disabled", False) for child in view.children))
        interaction.response.edit_message.assert_awaited_once_with(view=view)


class FakeInteraction:
    def __init__(self, *, user_id: int = 123, guild_id: int | None = 456) -> None:
        self.message = SimpleNamespace(edit=AsyncMock())
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.response = SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
        )


def _item_with_label(view, label: str):
    for child in view.children:
        if getattr(child, "label", None) == label:
            return child
    raise AssertionError(f"missing button {label!r}")


if __name__ == "__main__":
    unittest.main()

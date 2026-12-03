"""Tests for the /practice command helpers."""

from __future__ import annotations

from tests.helpers.discord_display import ChineseDisplayFormatter

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from anki_builder_app.interfaces.discord.commands import practice
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    PracticePlan,
    QuizPrompt,
    ReadingDrill,
    WritingDrill,
)
from anki_builder_app.practice.infrastructure.anki.sync_policy import PracticeSyncRequiredError
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.interfaces.discord.text import (
    CHINESE_PRACTICE_TEXT,
    ENGLISH_PRACTICE_TEXT,
)
from anki_builder_app.practice.interfaces.discord.views import PracticeRunRequest


class PracticeCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_allowed_reports_channel_or_user_denials(self) -> None:
        interaction = FakeInteraction()
        access = SimpleNamespace(
            allowed_user_ids=frozenset(),
            allowed_channel_ids=frozenset(),
        )
        config = SimpleNamespace(access=access)

        with (
            patch.object(practice, "practice_config_from_bot", return_value=config),
            patch.object(
                practice,
                "practice_text_from_interaction",
                return_value=CHINESE_PRACTICE_TEXT,
            ),
        ):
            self.assertTrue(await practice._ensure_allowed(interaction))

        access.allowed_channel_ids = frozenset({999})
        with (
            patch.object(practice, "practice_config_from_bot", return_value=config),
            patch.object(
                practice,
                "practice_text_from_interaction",
                return_value=CHINESE_PRACTICE_TEXT,
            ),
        ):
            self.assertFalse(await practice._ensure_allowed(interaction))
        self.assertIn("频道不匹配", interaction.followup.last_embed_title())

        access.allowed_channel_ids = frozenset()
        access.allowed_user_ids = frozenset({999})
        with (
            patch.object(practice, "practice_config_from_bot", return_value=config),
            patch.object(
                practice,
                "practice_text_from_interaction",
                return_value=CHINESE_PRACTICE_TEXT,
            ),
        ):
            self.assertFalse(await practice._ensure_allowed(interaction))
        self.assertIn("没有练习权限", interaction.followup.last_embed_title())

    async def test_run_exercise_dispatches_supported_exercises(self) -> None:
        interaction = FakeInteraction()
        runtime = SimpleNamespace(
            service=object(),
            activity_log=object(),
            config=SimpleNamespace(access=SimpleNamespace(default_drill_count=5, default_timezone="UTC")),
        )
        cases = {
            "recommended": "_start_recommended_practice",
            "plan": "_send_daily_plan",
            "stats": "_send_stats",
            "quiz_due": "_send_quiz_due",
            "quiz_missed": "_send_quiz_missed",
            "quiz_weak": "_send_quiz_weak",
            "reading": "_send_reading_drill",
            "writing": "_send_writing_drill",
            "audio_dictation": "_send_audio_dictation",
            "audio_passage": "_send_audio_passage",
        }

        with patch.object(practice, "practice_runtime_from_interaction", return_value=runtime):
            for exercise, helper_name in cases.items():
                with patch.object(practice, helper_name, new=AsyncMock()) as helper:
                    await practice._run_exercise(interaction, PracticeRunRequest(exercise, count=1, days=2))
                    helper.assert_awaited_once()

            with patch.object(practice, "_send_weak_drill", new=AsyncMock()) as weak_drill:
                await practice._run_exercise(interaction, PracticeRunRequest("quiz_weak", count=3, days=2))
            weak_drill.assert_awaited_once()

    def test_menu_payload_select_view_and_safe_count_are_user_facing(self) -> None:
        payload = practice.practice_menu_payload()
        embed = payload.embeds[0]
        self.assertEqual(embed.title, "练习中心")
        self.assertTrue(any("理解" in field.name for field in embed.fields))

        select = practice.PracticeHomeView(123, guild_id=456).children[0]
        labels = {option.label for option in select.options}
        values = {option.value for option in select.options}
        self.assertIn("学习", labels)
        self.assertIn("听写一句话", labels)
        self.assertIn("audio_dictation", values)

        config = SimpleNamespace(access=SimpleNamespace(default_drill_count=4))
        self.assertEqual(practice._safe_count(0, config), 4)
        self.assertEqual(practice._safe_count(99, config), 10)

    def test_static_slash_choices_are_english(self) -> None:
        labels = {choice.name for choice in practice.EXERCISE_CHOICES}

        self.assertIn("Study", labels)
        self.assertIn("Sentence Dictation", labels)
        self.assertNotIn("Recommended", labels)
        self.assertNotIn("今日推荐", labels)

    def test_home_view_can_use_english_text_pack(self) -> None:
        select = practice.PracticeHomeView(
            123,
            guild_id=456,
            text=ENGLISH_PRACTICE_TEXT,
        ).children[0]

        self.assertEqual(select.placeholder, "Choose an exercise...")
        self.assertIn("Listening Comprehension", {option.label for option in select.options})
        self.assertIn("Study", {option.label for option in select.options})

    async def test_recommended_study_does_not_block_on_due_cards(self) -> None:
        interaction = FakeInteraction()
        service = SimpleNamespace(
            daily_plan=lambda: PracticePlan(
                due_count=3,
                missed_count=0,
                weak_count=0,
                recommendations=(),
                reason="",
            )
        )
        activity_log = FakeActivityLog()
        config = SimpleNamespace(access=SimpleNamespace(default_drill_count=5, default_timezone="UTC"))

        with (
            patch.object(practice.asyncio, "to_thread", new=_run_inline),
            patch.object(practice, "_send_reading_drill", new=AsyncMock()) as send_reading,
        ):
            await practice._start_recommended_practice(
                interaction,
                service,
                activity_log,
                config,
                PracticeRunRequest("recommended", count=2, days=1),
            )

        send_reading.assert_awaited_once()
        self.assertIn("有到期卡片可练", [message["embeds"][0].title for message in interaction.followup.messages if message.get("embeds")])

    async def test_menu_view_rejects_other_users(self) -> None:
        view = practice.PracticeHomeView(123, guild_id=456)
        interaction = FakeInteraction(user_id=999)

        self.assertFalse(await view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once()

    async def test_registered_slash_command_opens_menu_or_dispatches_choice(self) -> None:
        bot = SimpleNamespace(tree=FakeTree())
        practice.register_practice_command(bot)
        callback = bot.tree.callback
        assert callback is not None
        interaction = FakeInteraction()

        with (
            patch.object(practice, "_ensure_allowed", new=AsyncMock(return_value=True)),
            patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
        ):
            await callback(interaction)

        interaction.response.defer.assert_awaited_once_with(thinking=False, ephemeral=False)
        self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, "Practice Center")
        choice = SimpleNamespace(value="plan")
        with (
            patch.object(practice, "_ensure_allowed", new=AsyncMock(return_value=True)),
            patch.object(practice, "_run_exercise", new=AsyncMock()) as run,
        ):
            await callback(interaction, choice, 3, 2)
        run.assert_awaited_once_with(interaction, PracticeRunRequest("plan", count=3, days=2))

    async def test_button_runner_defers_only_unacknowledged_interactions(self) -> None:
        interaction = FakeInteraction()
        interaction.response.is_done = Mock(return_value=False)
        with (
            patch.object(practice, "_ensure_allowed", new=AsyncMock(return_value=True)),
            patch.object(practice, "_run_exercise", new=AsyncMock()) as run,
        ):
            await practice._run_button_exercise(interaction, "plan")
        interaction.response.defer.assert_awaited_once()
        run.assert_awaited_once_with(interaction, PracticeRunRequest("plan"))

        interaction.response.defer.reset_mock()
        interaction.response.is_done = Mock(return_value=True)
        with patch.object(practice, "_ensure_allowed", new=AsyncMock(return_value=False)):
            await practice._run_button_exercise(interaction, "plan")
        interaction.response.defer.assert_not_awaited()

    async def test_plan_and_stats_handlers_cover_success_and_errors(self) -> None:
        interaction = FakeInteraction()
        config = SimpleNamespace(access=SimpleNamespace(default_timezone="UTC"))
        activity_log = SimpleNamespace(stats_for_user=Mock(return_value=_stats()))
        service = SimpleNamespace(
            daily_plan=Mock(return_value=PracticePlan(1, 0, 0, (), "")),
        )
        with (
            patch.object(practice.asyncio, "to_thread", new=_run_inline),
            patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
        ):
            await practice._send_daily_plan(interaction, service)
            await practice._send_stats(interaction, activity_log, config)
        titles = [message["embeds"][0].title for message in interaction.followup.messages]
        self.assertIn("Today's Practice Plan", titles)
        self.assertIn("Practice Stats", titles)

        for error, expected in [
            (PracticeSyncRequiredError("sync"), "Sync Required"),
            (RuntimeError("boom"), "Could Not Create Plan"),
        ]:
            service.daily_plan = Mock(side_effect=error)
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            ):
                await practice._send_daily_plan(interaction, service)
            self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, expected)

    async def test_single_quiz_handlers_cover_empty_success_and_sync_failure(self) -> None:
        interaction = FakeInteraction()
        request = PracticeRunRequest("quiz", count=1, days=99)
        prompt = _prompt()
        cases = [
            (practice._send_quiz_due, "create_due_quiz", "No Practice Cards"),
            (practice._send_quiz_missed, "create_missed_quiz", "No Recent Misses"),
            (practice._send_quiz_weak, "create_weak_quiz", "No Weak Cards"),
        ]
        for handler, method_name, empty_title in cases:
            service = SimpleNamespace(**{method_name: Mock(return_value=None)})
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            ):
                await handler(interaction, service, request)
            self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, empty_title)

            setattr(service, method_name, Mock(return_value=prompt))
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
                patch.object(practice, "run_quiz", new=AsyncMock()) as run,
            ):
                await handler(interaction, service, request)
            run.assert_awaited_once()

            setattr(service, method_name, Mock(side_effect=PracticeSyncRequiredError("sync")))
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            ):
                await handler(interaction, service, request)
            self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, "Sync Required")

    async def test_multi_quiz_and_dictation_handlers_cover_empty_and_success(self) -> None:
        interaction = FakeInteraction()
        request = PracticeRunRequest("quiz_weak", count=99, days=1)
        service = SimpleNamespace(create_weak_quizzes=Mock(return_value=[]), create_weak_quiz=Mock(return_value=None))
        with (
            patch.object(practice.asyncio, "to_thread", new=_run_inline),
            patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
        ):
            await practice._send_weak_drill(interaction, service, request)
            await practice._send_audio_dictation(interaction, service, request)
        self.assertEqual(interaction.followup.messages[-2]["embeds"][0].title, "No Weak Cards")
        self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, "No Dictation Material")

        service.create_weak_quizzes = Mock(return_value=[_prompt()])
        service.create_weak_quiz = Mock(return_value=_prompt())
        with (
            patch.object(practice.asyncio, "to_thread", new=_run_inline),
            patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            patch.object(practice, "run_quiz_sequence", new=AsyncMock()) as sequence,
            patch.object(practice, "run_audio_dictation", new=AsyncMock()) as dictation,
        ):
            await practice._send_weak_drill(interaction, service, request)
            await practice._send_audio_dictation(interaction, service, request)
        sequence.assert_awaited_once()
        dictation.assert_awaited_once()

    async def test_reading_audio_and_writing_handlers_cover_empty_runtime_and_success(self) -> None:
        interaction = FakeInteraction()
        request = PracticeRunRequest("drill", count=99, days=5)
        cases = [
            (practice._send_reading_drill, "create_reading_drill", "run_reading_drill", _reading(), "No Reading Material"),
            (
                practice._send_audio_passage,
                "create_audio_passage_drill",
                "run_audio_passage_drill",
                _reading(),
                "No Listening Material",
            ),
            (practice._send_writing_drill, "create_writing_drill", "run_writing_drill", _writing(), "No Writing Material"),
        ]
        for handler, method_name, runner_name, drill, empty_title in cases:
            service = SimpleNamespace(**{method_name: Mock(return_value=None)})
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            ):
                await handler(interaction, service, request)
            self.assertEqual(interaction.followup.messages[-1]["embeds"][0].title, empty_title)

            setattr(service, method_name, Mock(return_value=drill))
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
                patch.object(practice, runner_name, new=AsyncMock()) as run,
            ):
                await handler(interaction, service, request)
            run.assert_awaited_once()

            setattr(service, method_name, Mock(side_effect=RuntimeError("missing")))
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_text", return_value=ENGLISH_PRACTICE_TEXT),
            ):
                await handler(interaction, service, request)
            self.assertTrue(interaction.followup.messages[-1]["embeds"][0].title)

    async def test_recommended_ladder_reaches_each_remaining_stage_and_done(self) -> None:
        interaction = FakeInteraction()
        plan = PracticePlan(0, 0, 1, (), "")
        service = SimpleNamespace(daily_plan=Mock(return_value=plan))
        config = SimpleNamespace(access=SimpleNamespace(default_drill_count=2, default_timezone="UTC"))
        request = PracticeRunRequest("recommended", count=2, days=3)
        cases = [
            ((), (), "_send_reading_drill"),
            (("reading",), (), "_send_writing_drill"),
            (("reading", "writing"), (), "_send_audio_passage"),
            (("reading", "writing", "audio_passage"), (), "_send_weak_drill"),
        ]
        for drill_types, quiz_types, expected in cases:
            completed = practice._CompletedToday(drill_types, quiz_types)
            with (
                patch.object(practice.asyncio, "to_thread", new=_run_inline),
                patch.object(practice, "_completed_today", return_value=completed),
                patch.object(practice, expected, new=AsyncMock()) as handler,
            ):
                await practice._start_recommended_practice(
                    interaction, service, FakeActivityLog(), config, request
                )
            handler.assert_awaited_once()

        completed = practice._CompletedToday(
            ("reading", "writing", "audio_passage", "weak_drill"),
            ("weak",),
        )
        with (
            patch.object(practice.asyncio, "to_thread", new=_run_inline),
            patch.object(practice, "_completed_today", return_value=completed),
            patch.object(practice, "_send_stats", new=AsyncMock()) as stats,
        ):
            await practice._start_recommended_practice(interaction, service, FakeActivityLog(), config, request)
        stats.assert_awaited_once()

    def test_completed_today_timezone_and_request_helpers_cover_fallbacks(self) -> None:
        activity = FakeActivityLog()
        completed = practice._completed_today(123, "Invalid/Timezone", activity)

        self.assertEqual(completed.drill_types, set())
        self.assertEqual(completed.quiz_types, set())
        self.assertEqual(len(activity.local_dates), 2)
        self.assertEqual(practice._run_request("plan"), PracticeRunRequest("plan"))
        request = PracticeRunRequest("stats", count=2, days=3)
        self.assertIs(practice._run_request(request), request)


class FakeInteraction:
    def __init__(self, *, user_id: int = 123) -> None:
        self.response = SimpleNamespace(
            defer=AsyncMock(),
            send_message=AsyncMock(),
            is_done=Mock(return_value=False),
        )
        self.followup = FakeFollowup()
        self.user = SimpleNamespace(id=user_id)
        self.channel_id = 456
        self.guild_id = 789
        self.client = SimpleNamespace(service_container=FakePracticeContainer())


class FakeFollowup:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send(self, content: str = "", **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    def last_embed_title(self) -> str:
        embeds = self.messages[-1].get("embeds") or []
        return embeds[0].title if embeds else ""


class FakePracticeContainer:
    def __init__(self) -> None:
        self.dependencies = {
            PracticeConfig: load_app_config(values={}).practice,
            PracticeService: SimpleNamespace(),
            PracticeActivityLog: SimpleNamespace(),
            PracticeAudioService: SimpleNamespace(),
            PracticeTTSService: SimpleNamespace(),
        }

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        return self.dependencies[dependency]

    def __call__(self, context):
        del context
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None


class FakeActivityLog:
    def __init__(self) -> None:
        self.local_dates: list[str] = []

    def completed_drill_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        del user_id
        self.local_dates.append(local_date)
        return ()

    def completed_quiz_types_for_date(self, user_id: int, local_date: str) -> tuple[str, ...]:
        del user_id
        self.local_dates.append(local_date)
        return ()


class FakeTree:
    def __init__(self) -> None:
        self.callback = None

    def command(self, **_kwargs):
        def decorator(callback):
            self.callback = callback
            return callback

        return decorator


def _card() -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="1",
        traditional="target",
        simplified="target",
        pos="n",
        pinyin="",
        definition_html="definition",
        definition_text="definition",
        example_html="Use target here.",
        example_text="Use target here.",
        alt_forms=(),
        fields={},
    )


def _prompt() -> QuizPrompt:
    card = _card()
    return QuizPrompt(card, "Use ____ here.", card.answer_forms, ("target", "other"))


def _reading() -> ReadingDrill:
    return ReadingDrill((_card(),), "passage", ())


def _writing() -> WritingDrill:
    return WritingDrill((_card(),), "prompt")


def _stats():
    from anki_builder_app.practice.domain.activity import PracticeStats

    return PracticeStats(0, 0, 0, 0, ())


async def _run_inline(func, /, *args, **kwargs):
    return func(*args, **kwargs)


if __name__ == "__main__":
    unittest.main()

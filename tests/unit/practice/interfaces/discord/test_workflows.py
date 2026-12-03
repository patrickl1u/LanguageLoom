"""Tests for practice Discord workflows."""

from __future__ import annotations

from tests.helpers.discord_display import ChineseDisplayFormatter

import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.domain.models import (
    PracticeCard,
    QuizPrompt,
    QuizResult,
    ReadingDrill,
    ReadingGrade,
    ReadingGradeItem,
    ReadingQuestion,
    WritingDrill,
    WritingGrade,
    WritingGradeItem,
)
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.interfaces.discord import workflows
from anki_builder_app.practice.interfaces.discord.text import ENGLISH_PRACTICE_TEXT
from anki_builder_app.practice.interfaces.discord.views import PracticeAnswerSubmission, PracticeRunRequest


class PracticeWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiz_uses_collected_answer_and_sends_embed_result(self) -> None:
        service = FakePracticeService()
        interaction = FakeInteraction()

        with (
            patch.object(
                workflows,
                "_collect_quiz_answer",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answer="务实")),
            ),
            patch.object(workflows, "log_quiz_attempt", new=AsyncMock()) as log_attempt,
        ):
            result = await workflows.ask_one_quiz_question(interaction, service, _quiz_prompt(), "weak")

        self.assertTrue(result.correct)
        self.assertEqual(service.quiz_answer, "务实")
        log_attempt.assert_awaited_once()
        self.assertEqual(interaction.followup.last_embed_title(), "答对了")

    async def test_cancelled_quiz_does_not_log_attempt(self) -> None:
        interaction = FakeInteraction()

        with (
            patch.object(
                workflows,
                "_collect_quiz_answer",
                new=AsyncMock(return_value=PracticeAnswerSubmission(cancelled=True)),
            ),
            patch.object(workflows, "log_quiz_attempt", new=AsyncMock()) as log_attempt,
        ):
            result = await workflows.ask_one_quiz_question(
                interaction,
                FakePracticeService(),
                _quiz_prompt(),
                "weak",
            )

        self.assertIsNone(result)
        log_attempt.assert_not_awaited()
        self.assertEqual(interaction.followup.last_embed_title(), "已取消")

    async def test_new_drill_results_use_settings_saved_while_awaiting_answer(self):
        for kind in ("reading", "writing", "dictation", "audio_passage"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                interaction = FakeInteraction()
                container = interaction.client.service_container
                container.display = ChineseDisplayFormatter("simplified", "zh")
                service = FakePracticeService()
                path = Path(directory) / "audio.mp3"
                path.write_bytes(b"prepared")
                audio = SimpleNamespace(
                    synthesize_text_audio=Mock(return_value=path),
                    synthesize_example_audio=Mock(return_value=path),
                )

                async def answer(*args, container=container, **kwargs):
                    self.assertEqual(kwargs["display"].mode, "simplified")
                    container.display = ChineseDisplayFormatter("traditional", "zh")
                    for file in kwargs.get("files", []):
                        file.close()
                    return PracticeAnswerSubmission(
                        answer="务实的方法可靠。", answers=("务实的方法。",)
                    )

                with (
                    patch.object(
                        workflows, "_collect_question_answers", side_effect=answer
                    ),
                    patch.object(workflows, "_collect_free_answer", side_effect=answer),
                    patch.object(
                        workflows,
                        "practice_runtime_from_interaction",
                        return_value=SimpleNamespace(audio=audio),
                    ),
                    patch.object(workflows, "log_reading_style_grade", new=AsyncMock()),
                    patch.object(workflows, "log_writing_grade", new=AsyncMock()),
                    patch.object(workflows, "log_quiz_attempt", new=AsyncMock()),
                    patch.object(workflows, "log_drill_session", new=AsyncMock()),
                ):
                    if kind == "reading":
                        await workflows.run_reading_drill(
                            interaction, service, _reading_drill()
                        )
                    elif kind == "writing":
                        await workflows.run_writing_drill(
                            interaction, service, _writing_drill()
                        )
                    elif kind == "dictation":
                        await workflows.run_audio_dictation(
                            interaction, _quiz_prompt(), "dictation"
                        )
                        audio.synthesize_example_audio.assert_called_once_with(
                            _quiz_prompt().card
                        )
                    else:
                        await workflows.run_audio_passage_drill(
                            interaction, service, _reading_drill()
                        )
                        audio.synthesize_text_audio.assert_called_once_with(
                            _reading_drill().passage, "audio-passage"
                        )
                result = str(
                    [
                        embed.to_dict()
                        for embed in interaction.followup.messages[-1]["embeds"]
                    ]
                )
                self.assertEqual(
                    result, ChineseDisplayFormatter("traditional", "zh").text(result)
                )
                self.assertIn(
                    "繼續保持" if kind in ("reading", "audio_passage") else "務實",
                    result,
                )
                if kind in ("reading", "audio_passage"):
                    self.assertEqual(service.reading_answers, ("务实的方法。",))

    async def test_quiz_summary_refreshes_display_after_the_last_answer(self):
        interaction = FakeInteraction()
        container = interaction.client.service_container
        container.display = ChineseDisplayFormatter("simplified", "zh")

        async def answer(*args, **kwargs):
            container.display = ChineseDisplayFormatter("traditional", "zh")
            return QuizResult(False, "answer", ("务实",), "务实的方法可靠。")

        with (
            patch.object(workflows, "ask_one_quiz_question", side_effect=answer),
            patch.object(workflows, "log_drill_session", new=AsyncMock()),
        ):
            await workflows.run_quiz_sequence(
                interaction, FakePracticeService(), [_quiz_prompt()], "missed"
            )
        result = str(
            [embed.to_dict() for embed in interaction.followup.messages[-1]["embeds"]]
        )
        self.assertIn("務實", result)
        self.assertNotIn("务实", result)

    async def test_reading_drill_grades_modal_answer(self) -> None:
        service = FakePracticeService()
        interaction = FakeInteraction()

        with (
            patch.object(
                workflows,
                "_collect_question_answers",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answers=("务实的方法。",))),
            ),
            patch.object(workflows, "log_reading_style_grade", new=AsyncMock()) as log_grade,
            patch.object(workflows, "log_drill_session", new=AsyncMock()) as log_session,
            patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
        ):
            await workflows.run_reading_drill(interaction, service, _reading_drill())

        self.assertEqual(service.reading_answers, ("务实的方法。",))
        log_grade.assert_awaited_once()
        log_session.assert_awaited_once()
        self.assertEqual(interaction.followup.last_embed_title(), "阅读结果")

    async def test_quiz_result_repeat_preserves_request_options(self) -> None:
        service = FakePracticeService()
        interaction = FakeInteraction()

        with (
            patch.object(
                workflows,
                "_collect_quiz_answer",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answer="务实")),
            ),
            patch.object(workflows, "log_quiz_attempt", new=AsyncMock()),
        ):
            await workflows.ask_one_quiz_question(
                interaction,
                service,
                _quiz_prompt(),
                "weak",
                repeat_request=PracticeRunRequest("quiz_weak", count=3, days=7),
                next_step_runner=AsyncMock(),
            )

        view = interaction.followup.messages[-1]["view"]
        self.assertEqual(view.repeat_request, PracticeRunRequest("quiz_weak", count=3, days=7))

    async def test_writing_drill_reports_missing_llm_in_chinese(self) -> None:
        service = FakePracticeService()
        service.writing_error = RuntimeError("missing llm")
        interaction = FakeInteraction()

        with patch.object(
            workflows,
            "_collect_free_answer",
            new=AsyncMock(return_value=PracticeAnswerSubmission(answer="我很务实。")),
        ), patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread):
            await workflows.run_writing_drill(interaction, service, _writing_drill())

        self.assertEqual(interaction.followup.last_embed_title(), "练习 LLM 尚未配置")

    async def test_workflow_uses_english_text_pack_when_resolved(self) -> None:
        service = FakePracticeService()
        interaction = FakeInteraction()

        with (
            patch.object(workflows, "practice_text_from_interaction", return_value=ENGLISH_PRACTICE_TEXT),
            patch.object(
                workflows,
                "_collect_quiz_answer",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answer="wrong")),
            ),
            patch.object(workflows, "log_quiz_attempt", new=AsyncMock()),
        ):
            await workflows.ask_one_quiz_question(interaction, service, _quiz_prompt(), "weak")

        self.assertEqual(interaction.followup.last_embed_title(), "Not Quite")

    async def test_free_answer_collector_keeps_prompt_visible_and_reads_channel_message(self) -> None:
        interaction = FakeInteraction(next_message="1. 务实的方法。")

        submission = await workflows._collect_free_answer(
            interaction,
            workflows.status_payload("阅读练习", "务实的方法可靠。"),
            timeout=30,
            text=workflows._text(interaction),
            display=ChineseDisplayFormatter("both", "zh"),
        )

        self.assertEqual(submission.answer, "1. 务实的方法。")
        view = interaction.followup.messages[-1]["view"]
        self.assertEqual([getattr(child, "label", "") for child in view.children], ["取消"])

    async def test_quiz_sequence_summarizes_interruption_without_completed_log(self) -> None:
        interaction = FakeInteraction()
        service = FakePracticeService()
        prompts = [_quiz_prompt(), _quiz_prompt()]
        results = [
            QuizResult(True, "务实", ("务实",), "sentence"),
            None,
        ]
        with (
            patch.object(workflows, "ask_one_quiz_question", new=AsyncMock(side_effect=results)),
            patch.object(workflows, "log_drill_session", new=AsyncMock()) as log_session,
        ):
            await workflows.run_quiz_sequence(interaction, service, prompts, "weak")

        log_session.assert_not_awaited()
        self.assertIn("1/1", interaction.followup.messages[-1]["embeds"][0].fields[0].value)

    async def test_quiz_sequence_logs_completed_score_and_missed_words(self) -> None:
        interaction = FakeInteraction()
        service = FakePracticeService()
        wrong = QuizResult(False, "wrong", ("务实",), "sentence")
        correct = QuizResult(True, "务实", ("务实",), "sentence")
        runner = AsyncMock()
        with (
            patch.object(
                workflows,
                "ask_one_quiz_question",
                new=AsyncMock(side_effect=[wrong, correct]),
            ),
            patch.object(workflows, "log_drill_session", new=AsyncMock()) as log_session,
        ):
            await workflows.run_quiz_sequence(
                interaction,
                service,
                [_quiz_prompt(), _quiz_prompt()],
                "weak_drill",
                repeat_request=PracticeRunRequest("quiz_weak", count=2),
                next_step_runner=runner,
            )

        self.assertEqual(log_session.await_args.kwargs["score"], 0.5)
        self.assertIn("務實", interaction.followup.messages[-1]["embeds"][0].fields[1].value)
        self.assertIsNotNone(interaction.followup.messages[-1]["view"])

    async def test_audio_dictation_handles_generation_error_missing_file_and_success(self) -> None:
        interaction = FakeInteraction()
        runtime = SimpleNamespace(audio=SimpleNamespace(synthesize_example_audio=Mock()))
        with (
            patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
            patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
        ):
            runtime.audio.synthesize_example_audio.side_effect = RuntimeError("tts")
            await workflows.run_audio_dictation(interaction, _quiz_prompt(), "dictation")
            self.assertEqual(interaction.followup.last_embed_title(), "音频生成失败")
            runtime.audio.synthesize_example_audio.side_effect = None
            runtime.audio.synthesize_example_audio.return_value = Path("missing.mp3")
            await workflows.run_audio_dictation(interaction, _quiz_prompt(), "dictation")
            self.assertEqual(interaction.followup.last_embed_title(), "音频生成失败")

        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "audio.mp3"
            audio_path.write_bytes(b"audio")
            runtime.audio.synthesize_example_audio.return_value = audio_path
            with (
                patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
                patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
                patch.object(
                    workflows,
                    "_collect_free_answer",
                    new=AsyncMock(return_value=PracticeAnswerSubmission(answer="务实的方法可靠。")),
                ) as collect,
                patch.object(workflows, "log_quiz_attempt", new=AsyncMock()) as quiz_log,
                patch.object(workflows, "log_drill_session", new=AsyncMock()) as drill_log,
            ):
                await workflows.run_audio_dictation(interaction, _quiz_prompt(), "dictation")
            collect.await_args.kwargs["files"][0].close()
            quiz_log.assert_awaited_once()
            drill_log.assert_awaited_once()
            self.assertEqual(interaction.followup.last_embed_title(), "听写正确")

    async def test_audio_passage_covers_cancel_grade_error_and_success(self) -> None:
        interaction = FakeInteraction()
        service = FakePracticeService()
        drill = _reading_drill()
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / "passage.mp3"
            audio_path.write_bytes(b"audio")
            runtime = SimpleNamespace(
                audio=SimpleNamespace(synthesize_text_audio=Mock(return_value=audio_path))
            )
            with (
                patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
                patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
                patch.object(
                    workflows,
                    "_collect_question_answers",
                    new=AsyncMock(return_value=PracticeAnswerSubmission(cancelled=True)),
                ) as collect,
            ):
                await workflows.run_audio_passage_drill(interaction, service, drill)
            collect.await_args.kwargs["files"][0].close()
            self.assertEqual(interaction.followup.last_embed_title(), "已取消")

            service.reading_error = RuntimeError("grade")
            with (
                patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
                patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
                patch.object(
                    workflows,
                    "_collect_question_answers",
                    new=AsyncMock(return_value=PracticeAnswerSubmission(answer="answer")),
                ) as collect,
            ):
                await workflows.run_audio_passage_drill(interaction, service, drill)
            collect.await_args.kwargs["files"][0].close()
            self.assertEqual(interaction.followup.last_embed_title(), "暂时无法批改听力理解")

            service.reading_error = None
            with (
                patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
                patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
                patch.object(
                    workflows,
                    "_collect_question_answers",
                    new=AsyncMock(return_value=PracticeAnswerSubmission(answers=("answer",))),
                ) as collect,
                patch.object(workflows, "log_reading_style_grade", new=AsyncMock()),
                patch.object(workflows, "log_drill_session", new=AsyncMock()),
            ):
                await workflows.run_audio_passage_drill(interaction, service, drill)
            collect.await_args.kwargs["files"][0].close()
            self.assertEqual(interaction.followup.last_embed_title(), "听力理解结果")

    async def test_reading_and_writing_grade_errors_and_cancellation_are_reported(self) -> None:
        interaction = FakeInteraction()
        service = FakePracticeService()
        service.reading_error = RuntimeError("reading")
        with (
            patch.object(
                workflows,
                "_collect_question_answers",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answer="answer")),
            ),
            patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
        ):
            await workflows.run_reading_drill(interaction, service, _reading_drill())
        self.assertEqual(interaction.followup.last_embed_title(), "暂时无法批改阅读练习")

        with patch.object(
            workflows,
            "_collect_free_answer",
            new=AsyncMock(return_value=PracticeAnswerSubmission(cancelled=True)),
        ):
            await workflows.run_writing_drill(interaction, service, _writing_drill())
        self.assertEqual(interaction.followup.last_embed_title(), "已取消")

        service.writing_error = ValueError("bad grade")
        with (
            patch.object(
                workflows,
                "_collect_free_answer",
                new=AsyncMock(return_value=PracticeAnswerSubmission(answer="answer")),
            ),
            patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
        ):
            await workflows.run_writing_drill(interaction, service, _writing_drill())
        self.assertEqual(interaction.followup.last_embed_title(), "暂时无法批改造句练习")

    async def test_next_user_message_reports_timeout(self) -> None:
        interaction = FakeInteraction(next_message="")

        self.assertIsNone(await workflows._next_user_message(interaction, timeout=1))

    async def test_logging_helpers_project_and_clamp_persistence_records(self) -> None:
        interaction = FakeInteraction()
        activity_log = SimpleNamespace(
            record_quiz_attempt=Mock(),
            record_writing_attempt=Mock(),
            record_drill_session=Mock(),
        )
        runtime = SimpleNamespace(activity_log=activity_log)
        grade = WritingGrade(
            (
                WritingGradeItem("务实", True, True, "自然。"),
                WritingGradeItem("遗漏", False, False, "需要补写。"),
            ),
            0.8,
            "整体很好。",
        )
        with (
            patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime),
            patch.object(workflows.asyncio, "to_thread", new=_immediate_to_thread),
        ):
            await workflows.log_quiz_attempt(interaction, _quiz_prompt(), "answer", True, "weak")
            await workflows.log_reading_style_grade(
                interaction,
                _reading_drill(),
                "1. answer",
                FakePracticeService().grade_reading_answers(_reading_drill(), ("answer",)),
                "reading",
            )
            await workflows.log_writing_grade(interaction, _writing_drill(), "answer", grade)
            await workflows.log_drill_session(interaction, "writing", 2.0, True, ["one", "two"])

        self.assertEqual(activity_log.record_quiz_attempt.call_count, 3)
        writing_entry = activity_log.record_writing_attempt.call_args.args[0]
        self.assertEqual(writing_entry.missing_words, ("遗漏",))
        self.assertIn("自然。", writing_entry.observations)
        session = activity_log.record_drill_session.call_args.args[0]
        self.assertEqual(session.score, 1.0)
        self.assertEqual(session.cards_used, "one, two")

    async def test_logging_helpers_skip_empty_drills_and_submission_helpers_pad(self) -> None:
        interaction = FakeInteraction()
        runtime = SimpleNamespace(
            activity_log=SimpleNamespace(
                record_quiz_attempt=Mock(),
                record_writing_attempt=Mock(),
            )
        )
        empty_reading = ReadingDrill((), "passage", ())
        empty_writing = WritingDrill((), "prompt")
        with patch.object(workflows, "practice_runtime_from_interaction", return_value=runtime):
            await workflows.log_reading_style_grade(
                interaction,
                empty_reading,
                "answer",
                ReadingGrade((), 0.0, ""),
                "reading",
            )
            await workflows.log_writing_grade(
                interaction,
                empty_writing,
                "answer",
                WritingGrade((), 0.0, ""),
            )
        runtime.activity_log.record_quiz_attempt.assert_not_called()
        submission = PracticeAnswerSubmission(answer="1. one\n2. two")
        self.assertEqual(workflows._submission_answers(submission, 3), ("one", "two", ""))
        explicit = PracticeAnswerSubmission(answers=("one",))
        self.assertEqual(workflows._submission_answers(explicit, 2), ("one", ""))
        self.assertEqual(workflows._numbered_answers_for_log(("one", "two")), "1. one\n2. two")


class FakePracticeService:
    def __init__(self) -> None:
        self.quiz_answer = ""
        self.reading_answers: tuple[str, ...] = ()
        self.reading_error: Exception | None = None
        self.writing_error: Exception | None = None

    def grade_quiz_answer(self, attempt) -> QuizResult:
        self.quiz_answer = attempt.answer
        return QuizResult(
            correct=attempt.answer == "务实",
            normalized_answer=attempt.answer,
            expected_answers=("务实",),
            original_sentence="务实的方法可靠。",
        )

    def grade_reading_answers(self, drill: ReadingDrill, answers: tuple[str, ...]) -> ReadingGrade:
        del drill
        if self.reading_error is not None:
            raise self.reading_error
        self.reading_answers = answers
        return ReadingGrade(
            results=(ReadingGradeItem(1, True, "回答正确。"),),
            score=1.0,
            overall_feedback="继续保持。",
        )

    def grade_writing_answer(self, drill: WritingDrill, answer: str) -> WritingGrade:
        del drill, answer
        if self.writing_error is not None:
            raise self.writing_error
        return WritingGrade(
            results=(WritingGradeItem("务实", True, True, "句子自然。"),),
            score=1.0,
            overall_feedback="很好。",
        )


class FakeInteraction:
    def __init__(self, *, next_message: str = "") -> None:
        self.followup = FakeFollowup()
        self.user = SimpleNamespace(id=123)
        self.channel_id = 456
        self.guild_id = 789
        self.client = FakeClient(self, next_message)


class FakeFollowup:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send(self, content: str = "", **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    def last_embed_title(self) -> str:
        embeds = self.messages[-1].get("embeds") or []
        return embeds[0].title if embeds else ""


class FakeClient:
    def __init__(self, interaction: FakeInteraction, next_message: str) -> None:
        self.interaction = interaction
        self.next_message = next_message
        self.service_container = FakePracticeContainer()

    async def wait_for(self, event: str, *, check, timeout: int):
        del timeout
        if event != "message" or not self.next_message:
            raise TimeoutError
        message = SimpleNamespace(
            content=self.next_message,
            author=SimpleNamespace(id=self.interaction.user.id),
            channel=SimpleNamespace(id=self.interaction.channel_id),
        )
        if not check(message):
            raise TimeoutError
        return message


class FakePracticeContainer:
    def __init__(self) -> None:
        config = SimpleNamespace(
            access=SimpleNamespace(
                allowed_user_ids=(),
                allowed_channel_ids=(),
            ),
            ui=SimpleNamespace(
                default_locale="zh",
                locale_overrides={},
            ),
        )
        self.display = ChineseDisplayFormatter("both", "zh")
        self.dependencies = {
            PracticeConfig: config,
            PracticeService: SimpleNamespace(),
            PracticeActivityLog: SimpleNamespace(),
            PracticeAudioService: SimpleNamespace(),
            PracticeTTSService: SimpleNamespace(),
        }

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return self.display
        return self.dependencies[dependency]

    def __call__(self, context):
        del context
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None


def _quiz_prompt() -> QuizPrompt:
    card = _card()
    return QuizPrompt(
        card=card,
        prompt_text="____的方法可靠。",
        answer_forms=("务实",),
        choices=("务实", "争夺"),
    )


def _reading_drill() -> ReadingDrill:
    return ReadingDrill(
        cards=(_card(),),
        passage="务实的方法可靠。",
        questions=(ReadingQuestion("什么方法可靠？", "务实的方法。"),),
    )


def _writing_drill() -> WritingDrill:
    return WritingDrill(cards=(_card(),), prompt_text="请造句。")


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


async def _immediate_to_thread(func, /, *args, **kwargs):
    return func(*args, **kwargs)


if __name__ == "__main__":
    unittest.main()

"""Reusable Discord interaction workflows for practice drills."""

from __future__ import annotations

from anki_builder_app.practice.interfaces.discord.runtime import practice_display_from_interaction

import asyncio
from contextlib import suppress

import discord

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
from anki_builder_app.interfaces.discord.presentation import send_discord_payload
from anki_builder_app.interfaces.discord.presentation.models import DiscordMessagePayload
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.application.writing import writing_register_observation_tags
from anki_builder_app.practice.domain.activity import (
    DrillSessionLogEntry,
    QuizLogEntry,
    WritingAttemptLogEntry,
)
from anki_builder_app.practice.domain.dictation_policy import grade_dictation_answer
from anki_builder_app.practice.domain.models import (
    QuizAttempt,
    QuizPrompt,
    QuizResult,
    ReadingDrill,
    ReadingGrade,
    WritingDrill,
    WritingGrade,
)
from anki_builder_app.practice.interfaces.discord.formatters import (
    PRACTICE_GRAY,
    audio_passage_grade_payload,
    audio_passage_questions_payload,
    dictation_prompt_payload,
    dictation_result_payload,
    drill_summary_payload,
    error_payload,
    quiz_prompt_payload,
    quiz_result_payload,
    reading_drill_payload,
    reading_grade_payload,
    status_payload,
    split_numbered_answers,
    writing_drill_payload,
    writing_grade_payload,
)
from anki_builder_app.practice.interfaces.discord.runtime import practice_runtime_from_interaction
from anki_builder_app.practice.interfaces.discord.runtime import practice_text_from_interaction
from anki_builder_app.practice.interfaces.discord.text import PracticeTextPack
from anki_builder_app.practice.interfaces.discord.views import (
    ChatAnswerView,
    PracticeAnswerSubmission,
    PracticeNextStepRunner,
    PracticeNextStepsView,
    PracticeRunRequest,
    QuizChoiceView,
)


async def run_quiz(
    interaction: discord.Interaction,
    service: PracticeService,
    prompt: QuizPrompt,
    quiz_type: str,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run one fill-in-the-blank quiz prompt in Discord."""
    await ask_one_quiz_question(
        interaction,
        service,
        prompt,
        quiz_type,
        repeat_request=repeat_request,
        next_step_runner=next_step_runner,
    )


async def run_quiz_sequence(
    interaction: discord.Interaction,
    service: PracticeService,
    prompts: list[QuizPrompt],
    quiz_type: str,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run several fill-in-the-blank quiz prompts in sequence."""
    text = _text(interaction)
    correct_count = 0
    missed_words: list[str] = []
    for index, prompt in enumerate(prompts, start=1):
        result = await ask_one_quiz_question(
            interaction,
            service,
            prompt,
            quiz_type,
            prefix=text.s("quiz_sequence_prefix", index=index, total=len(prompts)),
            show_next_steps=False,
        )
        if result is None:
            display = practice_display_from_interaction(interaction)
            await send_discord_payload(
                interaction.followup.send,
                drill_summary_payload(
                    correct_count, index - 1, missed_words, text=text, display=display
                ),
                display=display,
            )
            return
        if result.correct:
            correct_count += 1
        else:
            missed_words.append(prompt.card.traditional or prompt.card.simplified)
    await log_drill_session(
        interaction,
        drill_type=quiz_type,
        score=correct_count / max(len(prompts), 1),
        completed=True,
        cards_used=[prompt.card.traditional or prompt.card.simplified for prompt in prompts],
    )
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        drill_summary_payload(
            correct_count, len(prompts), missed_words, text=text, display=display
        ),
        view=_next_steps_view(interaction, repeat_request, next_step_runner),
        display=display,
    )


async def ask_one_quiz_question(
    interaction: discord.Interaction,
    service: PracticeService,
    prompt: QuizPrompt,
    quiz_type: str,
    prefix: str | None = None,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
    show_next_steps: bool = True,
) -> QuizResult | None:
    """Ask one quiz question and return its grade result."""
    text = _text(interaction)
    submission = await _collect_quiz_answer(interaction, prompt, prefix=prefix)
    if submission is None or submission.cancelled or submission.skipped:
        await _send_cancel_status(interaction, submission)
        return None

    result = service.grade_quiz_answer(QuizAttempt(prompt=prompt, answer=submission.answer))
    await log_quiz_attempt(interaction, prompt, submission.answer, result.correct, quiz_type)
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        quiz_result_payload(result, text=text, display=display),
        view=(
            _next_steps_view(interaction, repeat_request, next_step_runner)
            if show_next_steps
            else None
        ),
        display=display,
    )
    return result


async def run_audio_dictation(
    interaction: discord.Interaction,
    prompt: QuizPrompt,
    quiz_type: str,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run an audio dictation quiz in Discord."""
    text = _text(interaction)
    try:
        audio_path = await asyncio.to_thread(
            practice_runtime_from_interaction(interaction).audio.synthesize_example_audio,
            prompt.card,
        )
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("audio_generation_failed_title"), f"`{exc}`", display=display), display=display)
        return
    if audio_path is None or not audio_path.exists():
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("audio_generation_failed_title"),
                text.s("audio_generation_failed_message"),
                display=display,
            ),
            display=display,
        )
        return

    display = practice_display_from_interaction(interaction)
    submission = await _collect_free_answer(
        interaction,
        dictation_prompt_payload(prompt.card, text=text, display=display),
        timeout=180,
        text=text,
        files=[discord.File(audio_path, filename=audio_path.name)],
        display=display,
    )
    if submission is None or submission.cancelled:
        await _send_cancel_status(interaction, submission)
        return

    correct = grade_dictation_answer(prompt.card.example_text, submission.answer)
    await log_quiz_attempt(interaction, prompt, submission.answer, correct, quiz_type)
    await log_drill_session(
        interaction,
        drill_type=quiz_type,
        score=1.0 if correct else 0.0,
        completed=True,
        cards_used=[prompt.card.traditional or prompt.card.simplified],
    )
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        dictation_result_payload(
            prompt.card, correct=correct, text=text, display=display
        ),
        view=_next_steps_view(interaction, repeat_request, next_step_runner),
        display=display,
    )


async def run_audio_passage_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    drill: ReadingDrill,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run an audio passage comprehension drill in Discord."""
    text = _text(interaction)
    try:
        audio_path = await asyncio.to_thread(
            practice_runtime_from_interaction(interaction).audio.synthesize_text_audio,
            drill.passage,
            "audio-passage",
        )
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("audio_generation_failed_title"), f"`{exc}`", display=display), display=display)
        return
    if audio_path is None or not audio_path.exists():
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("audio_generation_failed_title"),
                text.s("audio_generation_failed_message"),
                display=display,
            ),
            display=display,
        )
        return

    display = practice_display_from_interaction(interaction)
    submission = await _collect_question_answers(
        interaction,
        audio_passage_questions_payload(drill, text=text, display=display),
        timeout=600,
        text=text,
        files=[discord.File(audio_path, filename=audio_path.name)],
        display=display,
    )
    if submission is None or submission.cancelled:
        await _send_cancel_status(interaction, submission)
        return

    answers = _submission_answers(submission, len(drill.questions))
    try:
        grade = await asyncio.to_thread(service.grade_reading_answers, drill, tuple(answers))
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("audio_passage_grade_error_title"), f"`{exc}`", display=display
            ),
            display=display,
        )
        return
    await log_reading_style_grade(interaction, drill, _numbered_answers_for_log(answers), grade, "audio_passage")
    await log_drill_session(
        interaction,
        drill_type="audio_passage",
        score=grade.score,
        completed=True,
        cards_used=_reading_card_labels(drill),
    )
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        audio_passage_grade_payload(drill, grade, text=text, display=display),
        view=_next_steps_view(interaction, repeat_request, next_step_runner),
        display=display,
    )


async def run_reading_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    drill: ReadingDrill,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run a reading comprehension drill in Discord."""
    text = _text(interaction)
    display = practice_display_from_interaction(interaction)
    submission = await _collect_question_answers(
        interaction,
        reading_drill_payload(drill, text=text, display=display),
        timeout=600,
        text=text,
        display=display,
    )
    if submission is None or submission.cancelled:
        await _send_cancel_status(interaction, submission)
        return

    answers = _submission_answers(submission, len(drill.questions))
    try:
        grade = await asyncio.to_thread(service.grade_reading_answers, drill, tuple(answers))
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("reading_grade_error_title"), f"`{exc}`", display=display
            ),
            display=display,
        )
        return
    await log_reading_style_grade(interaction, drill, _numbered_answers_for_log(answers), grade, "reading")
    await log_drill_session(
        interaction,
        drill_type="reading",
        score=grade.score,
        completed=True,
        cards_used=_reading_card_labels(drill),
    )
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        reading_grade_payload(grade, text=text, display=display),
        view=_next_steps_view(interaction, repeat_request, next_step_runner),
        display=display,
    )


async def run_writing_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    drill: WritingDrill,
    *,
    repeat_request: PracticeRunRequest | None = None,
    next_step_runner: PracticeNextStepRunner | None = None,
) -> None:
    """Run a sentence-writing drill in Discord."""
    text = _text(interaction)
    display = practice_display_from_interaction(interaction)
    submission = await _collect_free_answer(
        interaction,
        writing_drill_payload(drill, text=text, display=display),
        timeout=600,
        text=text,
        display=display,
    )
    if submission is None or submission.cancelled:
        await _send_cancel_status(interaction, submission)
        return

    try:
        grade = await asyncio.to_thread(service.grade_writing_answer, drill, submission.answer)
    except RuntimeError:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("llm_missing_title"),
                text.s("llm_missing_message"),
                display=display,
            ),
            display=display,
        )
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("writing_grade_error_title"), f"`{exc}`", display=display
            ),
            display=display,
        )
        return
    await log_writing_grade(interaction, drill, submission.answer, grade)
    await log_drill_session(
        interaction,
        drill_type="writing",
        score=grade.score,
        completed=True,
        cards_used=[card.traditional or card.simplified for card in drill.cards],
    )
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        writing_grade_payload(grade, text=text, display=display),
        view=_next_steps_view(interaction, repeat_request, next_step_runner),
        display=display,
    )


async def _collect_quiz_answer(
    interaction: discord.Interaction,
    prompt: QuizPrompt,
    *,
    prefix: str | None,
) -> PracticeAnswerSubmission | None:
    text = _text(interaction)
    display = practice_display_from_interaction(interaction)
    if prompt.choices:
        view = QuizChoiceView(
            interaction.user.id,
            prompt.choices,
            guild_id=interaction.guild_id,
            text=text,
            timeout=120,
            display=display,
        )
        await send_discord_payload(
            interaction.followup.send,
            quiz_prompt_payload(prompt, prefix=prefix, text=text, display=display),
            view=view,
            display=display,
        )
        timed_out = await view.wait()
        if timed_out:
            return None
        if view.submission is not None and view.submission.manual_requested:
            return await _wait_for_chat_answer(interaction, timeout=120)
        return view.submission
    return await _collect_free_answer(
        interaction,
        quiz_prompt_payload(prompt, prefix=prefix, text=text, display=display),
        timeout=120,
        text=text,
        display=display,
    )


async def _collect_free_answer(
    interaction: discord.Interaction,
    payload: DiscordMessagePayload,
    *,
    timeout: int,
    text: PracticeTextPack,
    display: ChineseDisplayFormatter,
    files: list[discord.File] | None = None,
) -> PracticeAnswerSubmission | None:
    view = ChatAnswerView(
        interaction.user.id,
        guild_id=interaction.guild_id,
        text=text,
        timeout=timeout,
    )
    prompt_message = await send_discord_payload(
        interaction.followup.send,
        payload,
        view=view,
        files=files,
        display=display,
    )
    return await _wait_for_chat_answer(
        interaction,
        timeout=timeout,
        view=view,
        prompt_message=prompt_message,
    )


async def _collect_question_answers(
    interaction: discord.Interaction,
    payload: DiscordMessagePayload,
    *,
    timeout: int,
    text: PracticeTextPack,
    display: ChineseDisplayFormatter,
    files: list[discord.File] | None = None,
) -> PracticeAnswerSubmission | None:
    view = ChatAnswerView(
        interaction.user.id,
        guild_id=interaction.guild_id,
        text=text,
        timeout=timeout,
    )
    prompt_message = await send_discord_payload(
        interaction.followup.send,
        payload,
        view=view,
        files=files,
        display=display,
    )
    return await _wait_for_chat_answer(
        interaction,
        timeout=timeout,
        view=view,
        prompt_message=prompt_message,
    )


async def _wait_for_chat_answer(
    interaction: discord.Interaction,
    *,
    timeout: int,
    view: ChatAnswerView | None = None,
    prompt_message: discord.WebhookMessage | None = None,
) -> PracticeAnswerSubmission | None:
    message_task = asyncio.create_task(_next_user_message(interaction, timeout))
    view_task = asyncio.create_task(view.wait()) if view is not None else None
    wait_tasks = {message_task}
    if view_task is not None:
        wait_tasks.add(view_task)
    done, pending = await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    for task in pending:
        with suppress(asyncio.CancelledError):
            await task
    if view is not None and view_task is not None and view_task in done:
        return None if view_task.result() else view.submission
    message = message_task.result()
    if message is None:
        if view is not None:
            view.disable_all_items()
            await _edit_prompt_view(prompt_message, view)
        return None
    answer = str(getattr(message, "content", "") or "").strip()
    if view is not None:
        view.submission = PracticeAnswerSubmission(answer=answer, answers=(answer,))
        view.disable_all_items()
        await _edit_prompt_view(prompt_message, view)
    return PracticeAnswerSubmission(answer=answer, answers=(answer,))


async def _next_user_message(
    interaction: discord.Interaction,
    timeout: int,
) -> discord.Message | None:
    def check(message: discord.Message) -> bool:
        return (
            message.author.id == interaction.user.id
            and message.channel.id == interaction.channel_id
        )

    try:
        return await interaction.client.wait_for("message", check=check, timeout=timeout)
    except asyncio.TimeoutError:
        return None


async def _edit_prompt_view(
    message: discord.WebhookMessage | None,
    view: ChatAnswerView,
) -> None:
    if message is not None:
        await message.edit(view=view)


async def _send_cancel_status(
    interaction: discord.Interaction,
    submission: PracticeAnswerSubmission | None,
) -> None:
    text = _text(interaction)
    display = practice_display_from_interaction(interaction)
    if submission is not None and submission.skipped:
        await send_discord_payload(
            interaction.followup.send,
            status_payload(
                text.s("skipped_title"),
                text.s("skipped_message"),
                color=PRACTICE_GRAY,
                display=display,
            ),
            display=display,
        )
        return
    if submission is not None and submission.cancelled:
        await send_discord_payload(
            interaction.followup.send,
            status_payload(
                text.s("cancelled_title"),
                text.s("cancelled_message"),
                color=PRACTICE_GRAY,
                display=display,
            ),
            display=display,
        )
        return
    await send_discord_payload(
        interaction.followup.send,
        status_payload(
            text.s("timeout_title"),
            text.s("timeout_message"),
            color=PRACTICE_GRAY,
            display=display,
        ),
        display=display,
    )


def _next_steps_view(
    interaction: discord.Interaction,
    repeat_request: PracticeRunRequest | None,
    next_step_runner: PracticeNextStepRunner | None,
) -> PracticeNextStepsView | None:
    if next_step_runner is None:
        return None
    return PracticeNextStepsView(
        interaction.user.id,
        guild_id=interaction.guild_id,
        repeat_request=repeat_request,
        runner=next_step_runner,
        text=_text(interaction),
    )


def _submission_answers(submission: PracticeAnswerSubmission, expected_count: int) -> tuple[str, ...]:
    if submission.answers:
        answers = list(submission.answers[:expected_count])
        answers.extend("" for _ in range(expected_count - len(answers)))
        return tuple(answers)
    return tuple(split_numbered_answers(submission.answer, expected_count))


def _numbered_answers_for_log(answers: tuple[str, ...]) -> str:
    return "\n".join(f"{index}. {answer}" for index, answer in enumerate(answers, start=1))


async def log_quiz_attempt(
    interaction: discord.Interaction,
    prompt: QuizPrompt,
    answer: str,
    correct: bool,
    quiz_type: str,
) -> None:
    """Persist one quiz-style practice attempt."""
    await asyncio.to_thread(
        practice_runtime_from_interaction(interaction).activity_log.record_quiz_attempt,
        QuizLogEntry(
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            note_id=prompt.card.note_id,
            word=prompt.card.traditional or prompt.card.simplified,
            quiz_type=quiz_type,
            prompt=prompt.prompt_text,
            answer=answer,
            correct=correct,
        ),
    )


async def log_reading_style_grade(
    interaction: discord.Interaction,
    drill: ReadingDrill,
    answer: str,
    grade: ReadingGrade,
    quiz_type: str,
) -> None:
    """Persist one reading-style practice attempt."""
    if not drill.cards:
        return
    word = ", ".join(card.traditional or card.simplified for card in drill.cards)
    await asyncio.to_thread(
        practice_runtime_from_interaction(interaction).activity_log.record_quiz_attempt,
        QuizLogEntry(
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            note_id=drill.cards[0].note_id,
            word=word,
            quiz_type=quiz_type,
            prompt=drill.passage,
            answer=answer,
            correct=grade.score >= 0.7,
        ),
    )


async def log_writing_grade(
    interaction: discord.Interaction,
    drill: WritingDrill,
    answer: str,
    grade: WritingGrade,
) -> None:
    """Persist one writing practice attempt."""
    if not drill.cards:
        return
    word = ", ".join(card.traditional or card.simplified for card in drill.cards)
    activity_log = practice_runtime_from_interaction(interaction).activity_log
    await asyncio.to_thread(
        activity_log.record_quiz_attempt,
        QuizLogEntry(
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            note_id=drill.cards[0].note_id,
            word=word,
            quiz_type="writing",
            prompt=drill.prompt_text,
            answer=answer,
            correct=grade.score >= 0.7,
        ),
    )
    await asyncio.to_thread(
        activity_log.record_writing_attempt,
        WritingAttemptLogEntry(
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            prompt=drill.prompt_text,
            answer=answer,
            score=grade.score,
            target_words=word,
            observations=_writing_observations(grade),
            missing_words=tuple(item.word for item in grade.results if not item.sentence_found),
            corrected_sentences=(),
        ),
    )


def _writing_observations(grade: WritingGrade) -> tuple[str, ...]:
    observations: list[str] = []
    for item in grade.results:
        if item.feedback.strip():
            observations.append(item.feedback.strip())
            observations.extend(writing_register_observation_tags(item.feedback))
    if grade.overall_feedback.strip():
        observations.extend(writing_register_observation_tags(grade.overall_feedback))
    return tuple(observations)


def _text(interaction: discord.Interaction) -> PracticeTextPack:
    return practice_text_from_interaction(interaction)


async def log_drill_session(
    interaction: discord.Interaction,
    drill_type: str,
    score: float,
    completed: bool,
    cards_used: list[str],
) -> None:
    """Persist one practice drill session."""
    await asyncio.to_thread(
        practice_runtime_from_interaction(interaction).activity_log.record_drill_session,
        DrillSessionLogEntry(
            user_id=interaction.user.id,
            guild_id=interaction.guild_id,
            drill_type=drill_type,
            score=max(0.0, min(score, 1.0)),
            completed=completed,
            cards_used=", ".join(cards_used),
        ),
    )


def _reading_card_labels(drill: ReadingDrill) -> list[str]:
    return [card.traditional or card.simplified for card in drill.cards]

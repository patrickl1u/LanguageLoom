"""Discord slash command for practice exercises."""

from __future__ import annotations

from anki_builder_app.practice.interfaces.discord.runtime import practice_display_from_interaction

import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.interfaces.discord.presentation import send_discord_payload
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.anki.sync_policy import PracticeSyncRequiredError
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.interfaces.discord.activity_formatters import practice_stats_payload
from anki_builder_app.practice.interfaces.discord.formatters import (
    daily_plan_payload,
    empty_state_payload,
    error_payload,
    practice_menu_payload,
    status_payload,
)
from anki_builder_app.practice.interfaces.discord.runtime import (
    practice_config_from_bot,
    practice_runtime_from_interaction,
    practice_text_from_interaction,
)
from anki_builder_app.practice.interfaces.discord.text import PracticeTextPack
from anki_builder_app.practice.interfaces.discord.workflows import (
    run_audio_dictation,
    run_audio_passage_drill,
    run_quiz,
    run_quiz_sequence,
    run_reading_drill,
    run_writing_drill,
)
from anki_builder_app.practice.interfaces.discord.views import (
    OwnerLockedPracticeView,
    PracticeExerciseSelect,
    PracticeRunRequest,
)

EXERCISE_CHOICES = [
    app_commands.Choice(name="Study", value="recommended"),
    app_commands.Choice(name="Today's Plan", value="plan"),
    app_commands.Choice(name="Practice Stats", value="stats"),
    app_commands.Choice(name="Due-Card Cloze", value="quiz_due"),
    app_commands.Choice(name="Recent-Miss Cloze", value="quiz_missed"),
    app_commands.Choice(name="Weak-Card Cloze", value="quiz_weak"),
    app_commands.Choice(name="Reading Comprehension", value="reading"),
    app_commands.Choice(name="Sentence Writing", value="writing"),
    app_commands.Choice(name="Sentence Dictation", value="audio_dictation"),
    app_commands.Choice(name="Listening Comprehension", value="audio_passage"),
]


def register_practice_command(bot: commands.Bot) -> None:
    """Register the /practice command when exercises are enabled."""

    @bot.tree.command(name="practice", description="Run Anki card practice.")
    @app_commands.describe(
        exercise="Exercise to start; leave empty to open the menu.",
        count="Card or question count for multi-card exercises.",
        days="Recent-miss lookback in days.",
    )
    @app_commands.choices(exercise=EXERCISE_CHOICES)
    async def practice(
        interaction: discord.Interaction,
        exercise: app_commands.Choice[str] | None = None,
        count: int = 0,
        days: int = 1,
    ) -> None:
        await interaction.response.defer(thinking=exercise is not None, ephemeral=False)
        if not await _ensure_allowed(interaction):
            return
        request = PracticeRunRequest(exercise.value if exercise is not None else "recommended", count=count, days=days)
        if exercise is None:
            text = _text(interaction)
            display = practice_display_from_interaction(interaction)
            await send_discord_payload(
                interaction.followup.send,
                practice_menu_payload(text=text, display=display),
                view=PracticeHomeView(
                    interaction.user.id,
                    guild_id=interaction.guild_id,
                    base_request=request,
                    text=text,
                ),
                display=display,
            )
            return
        await _run_exercise(interaction, request)


class PracticeHomeView(OwnerLockedPracticeView):
    """Public practice menu with every exercise option."""

    def __init__(
        self,
        user_id: int,
        *,
        guild_id: int | None,
        base_request: PracticeRunRequest | None = None,
        text: PracticeTextPack | None = None,
    ) -> None:
        super().__init__(user_id, guild_id=guild_id, text=text, timeout=300)
        self.add_item(
            PracticeExerciseSelect(
                base_request=base_request or PracticeRunRequest("recommended"),
                runner=_run_button_exercise,
                text=self.text,
            )
        )


async def _run_button_exercise(
    interaction: discord.Interaction,
    request: PracticeRunRequest | str,
) -> None:
    request = _run_request(request)
    if not _response_done(interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
    if not await _ensure_allowed(interaction):
        return
    await _run_exercise(interaction, request)


async def _ensure_allowed(interaction: discord.Interaction) -> bool:
    config = practice_config_from_bot(interaction.client)
    text = practice_text_from_interaction(interaction)
    allowed_users = config.access.allowed_user_ids
    allowed_channels = config.access.allowed_channel_ids
    if (
        (not allowed_users or interaction.user.id in allowed_users)
        and (
            not allowed_channels
            or interaction.channel_id in allowed_channels
        )
    ):
        return True
    if (
        allowed_channels
        and interaction.channel_id not in allowed_channels
    ):
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            status_payload(
                text.s("access_channel_title"),
                text.s("access_channel_message"),
                display=display,
            ),
            display=display,
        )
        return False
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(
        interaction.followup.send,
        status_payload(
            text.s("access_user_title"), text.s("access_user_message"), display=display
        ),
        display=display,
    )
    return False


async def _run_exercise(
    interaction: discord.Interaction,
    request: PracticeRunRequest | str,
) -> None:
    request = _run_request(request)
    runtime = practice_runtime_from_interaction(interaction)
    service = runtime.service
    safe_count = _safe_count(request.count, runtime.config)
    safe_days = max(1, min(request.days, 30))
    safe_request = PracticeRunRequest(request.exercise, count=safe_count, days=safe_days)
    if request.exercise == "recommended":
        await _start_recommended_practice(interaction, service, runtime.activity_log, runtime.config, safe_request)
    elif request.exercise == "plan":
        await _send_daily_plan(interaction, service)
    elif request.exercise == "stats":
        await _send_stats(interaction, runtime.activity_log, runtime.config)
    elif request.exercise == "quiz_due":
        await _send_quiz_due(interaction, service, safe_request)
    elif request.exercise == "quiz_missed":
        await _send_quiz_missed(interaction, service, safe_request)
    elif request.exercise == "quiz_weak":
        await _send_weak_drill(interaction, service, safe_request) if safe_count > 1 else await _send_quiz_weak(
            interaction, service, safe_request
        )
    elif request.exercise == "reading":
        await _send_reading_drill(interaction, service, safe_request)
    elif request.exercise == "writing":
        await _send_writing_drill(interaction, service, safe_request)
    elif request.exercise == "audio_dictation":
        await _send_audio_dictation(interaction, service, safe_request)
    elif request.exercise == "audio_passage":
        await _send_audio_passage(interaction, service, safe_request)
    else:
        text = _text(interaction)
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            practice_menu_payload(text=text, display=display),
            view=PracticeHomeView(
                interaction.user.id,
                guild_id=interaction.guild_id,
                base_request=request,
                text=text,
            ),
            display=display,
        )


async def _send_daily_plan(interaction: discord.Interaction, service: PracticeService) -> None:
    text = _text(interaction)
    try:
        plan = await asyncio.to_thread(service.daily_plan)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("practice_plan_error_title"), f"`{exc}`", display=display), display=display)
        return
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(interaction.followup.send, daily_plan_payload(plan, text=text, display=display), display=display)


async def _start_recommended_practice(
    interaction: discord.Interaction,
    service: PracticeService,
    activity_log: PracticeActivityLog,
    config: PracticeConfig,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    safe_count = max(1, min(request.count or config.access.default_drill_count, 10))
    try:
        plan = await asyncio.to_thread(service.daily_plan)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("practice_start_error_title"), f"`{exc}`", display=display), display=display)
        return
    if plan.due_count:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, daily_plan_payload(plan, text=text, display=display), display=display)
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            status_payload(
                text.s("next_review_anki_title"),
                text.s("next_review_anki_message"),
                display=display,
            ),
            display=display,
        )

    completed = await asyncio.to_thread(
        _completed_today,
        interaction.user.id,
        config.access.default_timezone,
        activity_log,
    )
    if plan.missed_count and "missed" not in completed.quiz_types:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, status_payload(text.s("next_missed_title"), text.s("next_missed_message"), display=display), display=display)
        await _send_quiz_missed(interaction, service, PracticeRunRequest("quiz_missed", count=request.count, days=1))
        return

    has_study_cards = bool(plan.due_count or plan.missed_count or plan.weak_count)
    if has_study_cards and "reading" not in completed.drill_types:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, status_payload(text.s("next_reading_title"), text.s("next_reading_message"), display=display), display=display)
        await _send_reading_drill(interaction, service, PracticeRunRequest("reading", count=safe_count, days=request.days))
        return

    if has_study_cards and "writing" not in completed.drill_types:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, status_payload(text.s("next_writing_title"), text.s("next_writing_message"), display=display), display=display)
        await _send_writing_drill(interaction, service, PracticeRunRequest("writing", count=safe_count, days=request.days))
        return

    if has_study_cards and "audio_passage" not in completed.drill_types:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, status_payload(text.s("next_audio_title"), text.s("next_audio_message"), display=display), display=display)
        await _send_audio_passage(interaction, service, PracticeRunRequest("audio_passage", count=safe_count, days=request.days))
        return

    if plan.weak_count and "weak_drill" not in completed.drill_types and "weak" not in completed.quiz_types:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, status_payload(text.s("next_weak_title"), text.s("next_weak_message"), display=display), display=display)
        await _send_weak_drill(interaction, service, PracticeRunRequest("quiz_weak", count=safe_count, days=request.days))
        return

    display = practice_display_from_interaction(interaction)
    await send_discord_payload(interaction.followup.send, status_payload(text.s("next_done_title"), text.s("next_done_message"), display=display), display=display)
    await _send_stats(interaction, activity_log, config)


class _CompletedToday:
    def __init__(self, drill_types: tuple[str, ...], quiz_types: tuple[str, ...]) -> None:
        self.drill_types = set(drill_types)
        self.quiz_types = set(quiz_types)


def _completed_today(
    user_id: int,
    timezone_name: str,
    activity_log: PracticeActivityLog,
) -> _CompletedToday:
    local_date = _today_for_timezone(timezone_name)
    return _CompletedToday(
        drill_types=activity_log.completed_drill_types_for_date(user_id, local_date),
        quiz_types=activity_log.completed_quiz_types_for_date(user_id, local_date),
    )


def _today_for_timezone(timezone_name: str) -> str:
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    return datetime.now(timezone.utc).astimezone(zone).date().isoformat()


async def _send_stats(
    interaction: discord.Interaction,
    activity_log: PracticeActivityLog,
    config: PracticeConfig,
) -> None:
    text = _text(interaction)
    try:
        stats = await asyncio.to_thread(
            activity_log.stats_for_user,
            interaction.user.id,
            None,
            config.access.default_timezone,
        )
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("stats_error_title"), f"`{exc}`", display=display), display=display)
        return
    display = practice_display_from_interaction(interaction)
    await send_discord_payload(interaction.followup.send, practice_stats_payload(stats, text=text), display=display)


async def _send_quiz_due(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    try:
        prompt = await asyncio.to_thread(service.create_due_quiz)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("anki_connect_error_title"),
                text.s("anki_connect_error_message", error=exc),
                display=display,
            ),
            display=display,
        )
        return
    if prompt is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("empty_due_title"),
                text.s("empty_due_reason"),
                text.s("empty_due_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_quiz(
        interaction,
        service,
        prompt,
        "due",
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_quiz_missed(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    days = max(1, min(request.days, 30))
    try:
        prompt = await asyncio.to_thread(service.create_missed_quiz, days)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("anki_connect_error_title"),
                text.s("anki_connect_error_message", error=exc),
                display=display,
            ),
            display=display,
        )
        return
    if prompt is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("empty_missed_title"),
                text.s("empty_missed_reason", days=days),
                text.s("empty_missed_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_quiz(
        interaction,
        service,
        prompt,
        "missed",
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_quiz_weak(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    try:
        prompt = await asyncio.to_thread(service.create_weak_quiz)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("anki_connect_error_title"),
                text.s("anki_connect_error_message", error=exc),
                display=display,
            ),
            display=display,
        )
        return
    if prompt is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("empty_weak_title"),
                text.s("empty_weak_reason"),
                text.s("empty_weak_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_quiz(
        interaction,
        service,
        prompt,
        "weak",
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_weak_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    count = request.count
    safe_count = max(1, min(count, 10))
    try:
        prompts = await asyncio.to_thread(service.create_weak_quizzes, safe_count)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("anki_connect_error_title"),
                text.s("anki_connect_error_message", error=exc),
                display=display,
            ),
            display=display,
        )
        return
    if not prompts:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("empty_weak_title"),
                text.s("empty_weak_drill_reason"),
                text.s("empty_weak_drill_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_quiz_sequence(
        interaction,
        service,
        prompts,
        "weak_drill",
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_audio_dictation(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    try:
        prompt = await asyncio.to_thread(service.create_weak_quiz)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            error_payload(
                text.s("anki_connect_error_title"),
                text.s("anki_connect_error_message", error=exc),
                display=display,
            ),
            display=display,
        )
        return
    if prompt is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("dictation_empty_title"),
                text.s("dictation_empty_reason"),
                text.s("dictation_empty_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_audio_dictation(
        interaction,
        prompt,
        "audio_weak",
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_audio_passage(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    count = request.count
    safe_count = max(1, min(count, 10))
    try:
        drill = await asyncio.to_thread(
            service.create_audio_passage_drill,
            1,
            safe_count,
            interaction.user.id,
        )
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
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
        await send_discord_payload(interaction.followup.send, error_payload(text.s("audio_passage_error_title"), f"`{exc}`", display=display), display=display)
        return
    if drill is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("audio_passage_empty_title"),
                text.s("audio_passage_empty_reason"),
                text.s("audio_passage_empty_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_audio_passage_drill(
        interaction,
        service,
        drill,
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_reading_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    count = request.count
    safe_count = max(1, min(count, 10))
    try:
        drill = await asyncio.to_thread(
            service.create_reading_drill,
            1,
            safe_count,
            interaction.user.id,
        )
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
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
        await send_discord_payload(interaction.followup.send, error_payload(text.s("reading_error_title"), f"`{exc}`", display=display), display=display)
        return
    if drill is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("reading_empty_title"),
                text.s("reading_empty_reason"),
                text.s("reading_empty_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_reading_drill(
        interaction,
        service,
        drill,
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


async def _send_writing_drill(
    interaction: discord.Interaction,
    service: PracticeService,
    request: PracticeRunRequest,
) -> None:
    text = _text(interaction)
    count = request.count
    safe_count = max(1, min(count, 10))
    try:
        drill = await asyncio.to_thread(service.create_writing_drill, 1, safe_count)
    except PracticeSyncRequiredError as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("sync_required_title"), str(exc), display=display), display=display)
        return
    except Exception as exc:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(interaction.followup.send, error_payload(text.s("writing_error_title"), f"`{exc}`", display=display), display=display)
        return
    if drill is None:
        display = practice_display_from_interaction(interaction)
        await send_discord_payload(
            interaction.followup.send,
            empty_state_payload(
                text.s("writing_empty_title"),
                text.s("writing_empty_reason"),
                text.s("writing_empty_suggestion"),
                text=text,
                display=display,
            ),
            display=display,
        )
        return
    await run_writing_drill(
        interaction,
        service,
        drill,
        repeat_request=request,
        next_step_runner=_run_button_exercise,
    )


def _safe_count(count: int, config: PracticeConfig) -> int:
    if count > 0:
        return max(1, min(count, 10))
    return max(1, min(config.access.default_drill_count, 10))


def _run_request(value: PracticeRunRequest | str) -> PracticeRunRequest:
    if isinstance(value, PracticeRunRequest):
        return value
    return PracticeRunRequest(value)


def _response_done(interaction: discord.Interaction) -> bool:
    return interaction.response.is_done()


def _text(interaction: discord.Interaction) -> PracticeTextPack:
    return practice_text_from_interaction(interaction)

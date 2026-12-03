"""Discord-friendly formatting for practice activity reports."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.practice.domain.activity import (
    DrillTypeStats,
    PracticeStats,
)
from anki_builder_app.practice.interfaces.discord.formatters import PRACTICE_BLUE, PRACTICE_GRAY
from anki_builder_app.practice.interfaces.discord.text import (
    CHINESE_PRACTICE_TEXT,
    PracticeTextPack,
)


def practice_stats_payload(
    stats: PracticeStats,
    *,
    text: PracticeTextPack | None = None,
) -> DiscordMessagePayload:
    """Return practice stats as an embed payload."""
    text = _text(text)
    fields = [
        DiscordEmbedFieldSpec(
            text.s("stats_today"),
            f"{stats.today_correct}/{stats.today_total} {text.s('stats_correct')}",
            inline=True,
        ),
        DiscordEmbedFieldSpec(
            text.s("stats_week"),
            f"{stats.week_correct}/{stats.week_total} {text.s('stats_correct')}",
            inline=True,
        ),
        DiscordEmbedFieldSpec(text.s("stats_timezone"), f"`{stats.timezone_name}`", inline=True),
    ]
    if stats.most_missed:
        missed = ", ".join(f"{word} ({count})" for word, count in stats.most_missed)
        fields.append(DiscordEmbedFieldSpec(text.s("stats_most_missed"), missed, inline=False))
    if stats.drill_types:
        fields.append(
            DiscordEmbedFieldSpec(
                text.s("stats_drill_types"),
                _format_drill_types(stats.drill_types, text=text),
                inline=False,
            )
        )
    if stats.drill_streak_days:
        fields.append(DiscordEmbedFieldSpec(text.s("stats_drill_streak"), str(stats.drill_streak_days), inline=True))
    if stats.drill_items_total:
        fields.append(
            DiscordEmbedFieldSpec(
                text.s("stats_drill_items"),
                f"{stats.drill_items_correct}/{stats.drill_items_total} {text.s('stats_correct')}",
                inline=True,
            )
        )
    color = PRACTICE_BLUE if stats.today_total or stats.week_total else PRACTICE_GRAY
    return DiscordMessagePayload(
        embeds=(DiscordEmbedSpec(title=text.s("stats_title"), color=color, fields=tuple(fields)),)
    )


def _format_drill_types(
    stats: tuple[DrillTypeStats, ...],
    *,
    text: PracticeTextPack,
) -> str:
    return ", ".join(
        f"{text.drill_type_label(item.drill_type)} {item.completed}/{item.total} "
        f"{text.s('stats_average')} {item.average_score:.0%}"
        for item in stats
    )


def _text(text: PracticeTextPack | None) -> PracticeTextPack:
    return text or CHINESE_PRACTICE_TEXT

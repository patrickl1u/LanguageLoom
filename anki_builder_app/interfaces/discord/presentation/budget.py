"""Embed budget enforcement for Discord payload specs."""

from __future__ import annotations

from .models import DiscordEmbedFieldSpec, DiscordEmbedSpec, DiscordMessagePayload

MAX_CONTENT_LENGTH = 1900
MAX_EMBEDS = 10
MAX_EMBED_TITLE = 256
MAX_EMBED_DESCRIPTION = 4096
MAX_EMBED_FIELDS = 25
MAX_FIELD_NAME = 256
MAX_FIELD_VALUE = 1024
MAX_FOOTER = 2048
TARGET_TOTAL_EMBED_CHARS = 5000
MIN_TRIMMED_FIELD_VALUE = 160
OMISSION_NOTICE = "Some details were shortened or omitted to fit Discord."


def fit_discord_payload(payload: DiscordMessagePayload) -> DiscordMessagePayload:
    """Return a payload that fits Discord embed and message limits."""

    content = _truncate(payload.content, MAX_CONTENT_LENGTH)
    embeds = tuple(_fit_embed(embed) for embed in payload.embeds[:MAX_EMBEDS])
    embeds = _fit_total_embed_budget(embeds)
    return DiscordMessagePayload(content=content, embeds=embeds)


def embed_char_count(embed: DiscordEmbedSpec) -> int:
    """Return Discord's counted characters for one embed spec."""

    return (
        len(embed.title)
        + len(embed.description)
        + len(embed.footer)
        + sum(len(field.name) + len(field.value) for field in embed.fields)
    )


def payload_embed_char_count(payload: DiscordMessagePayload) -> int:
    """Return counted characters across all embeds in a payload."""

    return sum(embed_char_count(embed) for embed in payload.embeds)


def _fit_embed(embed: DiscordEmbedSpec) -> DiscordEmbedSpec:
    fields = tuple(
        DiscordEmbedFieldSpec(
            name=_truncate(field.name, MAX_FIELD_NAME),
            value=_truncate(field.value, MAX_FIELD_VALUE),
            inline=field.inline,
        )
        for field in embed.fields[:MAX_EMBED_FIELDS]
    )
    omitted = max(0, len(embed.fields) - MAX_EMBED_FIELDS)
    if omitted:
        overflow = DiscordEmbedFieldSpec(
            name="More",
            value=f"{omitted} additional field(s) omitted.",
        )
        if len(fields) >= MAX_EMBED_FIELDS:
            fields = (*fields[:MAX_EMBED_FIELDS - 1], overflow)
        else:
            fields = (*fields, overflow)
    return DiscordEmbedSpec(
        title=_truncate(embed.title, MAX_EMBED_TITLE),
        description=_truncate(embed.description, MAX_EMBED_DESCRIPTION),
        color=embed.color,
        fields=fields,
        footer=_truncate(embed.footer, MAX_FOOTER),
    )


def _fit_total_embed_budget(embeds: tuple[DiscordEmbedSpec, ...]) -> tuple[DiscordEmbedSpec, ...]:
    total = sum(embed_char_count(embed) for embed in embeds)
    if total <= TARGET_TOTAL_EMBED_CHARS:
        return embeds

    fitted = list(embeds)
    last = fitted[-1]
    footer = (
        f"{last.footer}\n{OMISSION_NOTICE}"
        if last.footer
        else OMISSION_NOTICE
    )
    fitted[-1] = DiscordEmbedSpec(
        title=last.title,
        description=last.description,
        color=last.color,
        fields=last.fields,
        footer=_truncate(footer, MAX_FOOTER),
    )
    total = sum(embed_char_count(embed) for embed in fitted)
    for embed_index in range(len(fitted) - 1, -1, -1):
        embed = fitted[embed_index]
        fields = list(embed.fields)
        for field_index in range(len(fields) - 1, -1, -1):
            if total <= TARGET_TOTAL_EMBED_CHARS:
                break
            field = fields[field_index]
            overage = total - TARGET_TOTAL_EMBED_CHARS
            target = max(MIN_TRIMMED_FIELD_VALUE, len(field.value) - overage)
            if len(field.value) <= target:
                continue
            new_value = _truncate(field.value, target)
            total -= len(field.value) - len(new_value)
            fields[field_index] = DiscordEmbedFieldSpec(
                name=field.name,
                value=new_value,
                inline=field.inline,
            )
        if total > TARGET_TOTAL_EMBED_CHARS and embed.description:
            overage = total - TARGET_TOTAL_EMBED_CHARS
            target = max(0, len(embed.description) - overage)
            description = _truncate(embed.description, target)
            total -= len(embed.description) - len(description)
        else:
            description = embed.description
        fitted[embed_index] = DiscordEmbedSpec(
            title=embed.title,
            description=description,
            color=embed.color,
            fields=tuple(fields),
            footer=embed.footer,
        )
        if total <= TARGET_TOTAL_EMBED_CHARS:
            break
    return _drop_details_to_total_budget(tuple(fitted))


def _drop_details_to_total_budget(embeds: tuple[DiscordEmbedSpec, ...]) -> tuple[DiscordEmbedSpec, ...]:
    total = sum(embed_char_count(embed) for embed in embeds)
    if total <= TARGET_TOTAL_EMBED_CHARS:
        return embeds

    fitted = list(embeds)
    for embed_index in range(len(fitted) - 1, -1, -1):
        embed = fitted[embed_index]
        fields = list(embed.fields)
        while total > TARGET_TOTAL_EMBED_CHARS and fields:
            removed = fields.pop()
            total -= len(removed.name) + len(removed.value)
        fitted[embed_index] = DiscordEmbedSpec(
            title=embed.title,
            description=embed.description,
            color=embed.color,
            fields=tuple(fields),
            footer=embed.footer,
        )
        if total <= TARGET_TOTAL_EMBED_CHARS:
            return tuple(fitted)

    for embed_index in range(len(fitted) - 1, -1, -1):
        embed = fitted[embed_index]
        footer = _shrink_for_overage(embed.footer, total - TARGET_TOTAL_EMBED_CHARS)
        total -= len(embed.footer) - len(footer)
        title = _shrink_for_overage(embed.title, total - TARGET_TOTAL_EMBED_CHARS)
        total -= len(embed.title) - len(title)
        description = _shrink_for_overage(embed.description, total - TARGET_TOTAL_EMBED_CHARS)
        total -= len(embed.description) - len(description)
        fitted[embed_index] = DiscordEmbedSpec(
            title=title,
            description=description,
            color=embed.color,
            fields=embed.fields,
            footer=footer,
        )
        if total <= TARGET_TOTAL_EMBED_CHARS:
            break
    return tuple(fitted)


def _shrink_for_overage(value: str, overage: int) -> str:
    if overage <= 0 or not value:
        return value
    return _truncate(value, max(0, len(value) - overage))


def _truncate(value: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= 3:
        return "." * limit
    return value[: limit - 3].rstrip() + "..."

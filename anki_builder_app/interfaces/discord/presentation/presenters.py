"""Discord message presenters for bot command responses."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from anki_builder_app.deck_content.models import (
    AddUndoResult,
    CardPositioningResult,
    UpsertSummary,
)
from anki_builder_app.interfaces.sync_status import render_mutation_sync
from anki_builder_app.deck_content.mutation_results import EditMutationResult
from anki_builder_app.deck_content.workflows.note_state import NoteEditState

from .models import DiscordEmbedFieldSpec, DiscordEmbedSpec, DiscordMessagePayload

COLOR_SUCCESS = 0x2F855A
COLOR_WARNING = 0xD69E2E
COLOR_FAILURE = 0xC53030
COLOR_NEUTRAL = 0x4A5568
COLOR_PREVIEW = 0x2B6CB0

MAX_PREVIEW_LINES = 8
MAX_SELECTION_FIELDS = 12
POSITIONING_FAILURE_DISPLAY_REASON = (
    "automatic queue positioning could not be verified; check its position in Anki"
)

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


@dataclass(frozen=True, slots=True)
class DiscordMessagePresenter:
    """Build compact Discord payloads for command and workflow replies."""

    def add_cards_summary(self, summary: UpsertSummary) -> DiscordMessagePayload:
        counts = (
            f"added={summary.added} updated={summary.updated} "
            f"suspended={summary.suspended} rejected={summary.rejected} "
            f"total={summary.total_candidates}"
        )
        fields: list[DiscordEmbedFieldSpec] = []
        created = _messages_with_prefix(summary.messages, ("added ",))
        updated = _messages_with_prefix(summary.messages, ("updated/", "patched ", "migrated "))
        rejected = _messages_with_prefix(summary.messages, ("rejected ", "failed "))
        if summary.suspended:
            fields.append(
                DiscordEmbedFieldSpec(
                    "Suspended",
                    str(summary.suspended),
                    inline=True,
                )
            )
        if created:
            fields.append(_list_field("Created", created))
        if updated:
            fields.append(_list_field("Updated", updated))
        if rejected:
            fields.append(_list_field("Rejected", rejected))
        if summary.positioning_results:
            fields.append(_positioning_field(summary.positioning_results))
        if summary.parsed_terms:
            fields.append(_list_field("Parsed Terms", summary.parsed_terms, inline=False, limit=10))
        sync_status = render_mutation_sync(summary.mutation)
        fields.append(
            DiscordEmbedFieldSpec(
                "Sync Status",
                sync_status,
                inline=False,
            )
        )
        if not fields:
            fields.append(DiscordEmbedFieldSpec("Result", "No card changes were reported."))
        embed = DiscordEmbedSpec(
            title="Add Cards",
            description=counts,
            color=(
                COLOR_WARNING
                if summary.rejected or summary.mutation.sync.requires_attention
                else COLOR_SUCCESS
            ),
            fields=tuple(fields),
        )
        content = f"Add Cards: {counts}"
        content = f"{content}\n{sync_status}"
        return DiscordMessagePayload(content=content, embeds=(embed,))

    def edit_mutation_result(
        self,
        result: EditMutationResult,
        success_message: str,
    ) -> DiscordMessagePayload:
        """Present a committed edit without conflating it with sync health."""

        return DiscordMessagePayload(
            content=f"{success_message}\n{render_mutation_sync(result.mutation)}"
        )

    def add_cards_undo_summary(self, result: AddUndoResult) -> DiscordMessagePayload:
        """Return the final result after a new-card rollback."""

        description = (
            f"Deleted {result.deleted_note_count} newly added note(s) and restored "
            f"{result.restored_due_count} previous queue position(s)."
        )
        sync_status = render_mutation_sync(result.mutation)
        fields = [
            DiscordEmbedFieldSpec(
                "Deleted Cards",
                str(result.deleted_card_count),
                inline=True,
            ),
            DiscordEmbedFieldSpec(
                "Restored Positions",
                str(result.restored_due_count),
                inline=True,
            ),
        ]
        fields.append(
            DiscordEmbedFieldSpec(
                "Sync Status",
                sync_status,
                inline=False,
            )
        )
        embed = DiscordEmbedSpec(
            title="Add Cards Undone",
            description=description,
            color=(
                COLOR_WARNING
                if result.mutation.sync.requires_attention
                else COLOR_NEUTRAL
            ),
            fields=tuple(fields),
        )
        content = "Add-card undo complete."
        content = f"{content}\n{sync_status}"
        return DiscordMessagePayload(
            content=content,
            embeds=(embed,),
        )

    def edit_card_preview(
        self,
        *,
        term: str,
        state: NoteEditState,
        rendered_card: str,
    ) -> DiscordMessagePayload:
        label = state.display_label or term or state.note_key or f"note {state.note_id}"
        embed = DiscordEmbedSpec(
            title=f"Edit Card: {label}",
            description=_clean_preview(rendered_card),
            color=COLOR_PREVIEW,
            footer=_identity_footer(state),
        )
        return DiscordMessagePayload(
            content=f"Edit card: {label}",
            embeds=(embed,),
        )

    def note_selection(
        self,
        *,
        term: str,
        notes: list[NoteEditState],
        action: str,
    ) -> DiscordMessagePayload:
        fields = [
            DiscordEmbedFieldSpec(
                name=_selection_title(note, index),
                value=_selection_value(note),
                inline=False,
            )
            for index, note in enumerate(notes[:MAX_SELECTION_FIELDS], start=1)
        ]
        if len(notes) > MAX_SELECTION_FIELDS:
            fields.append(
                DiscordEmbedFieldSpec(
                    name="More Cards",
                    value=f"{len(notes) - MAX_SELECTION_FIELDS} additional card(s) available in the selector.",
                )
            )
        embed = DiscordEmbedSpec(
            title=f"Select Card to {action.title()}",
            description=f"Found {len(notes)} card(s) for {term}. Use the selector below.",
            color=COLOR_NEUTRAL,
            fields=tuple(fields),
        )
        return DiscordMessagePayload(
            content=f"Found {len(notes)} cards for {term}. Choose one from the selector.",
            embeds=(embed,),
        )

    def rebuild_started(self, *, term: str, part_of_speech: str) -> DiscordMessagePayload:
        detail = part_of_speech or "no POS"
        embed = DiscordEmbedSpec(
            title="Rebuild Card",
            description=f"Building new fields for {term} ({detail}).",
            color=COLOR_NEUTRAL,
        )
        return DiscordMessagePayload(
            content=f"Rebuilding {term} ({detail}).",
            embeds=(embed,),
        )

    def rebuild_preview(self, *, term: str, preview_lines: list[str]) -> DiscordMessagePayload:
        description = _clean_preview(preview_lines[0]) if preview_lines else f"Preview for {term}"
        fields = tuple(_preview_line_field(line) for line in preview_lines[1:] if line.strip())
        embed = DiscordEmbedSpec(
            title=f"Rebuild Preview: {term}",
            description=description,
            color=COLOR_PREVIEW,
            fields=fields,
        )
        return DiscordMessagePayload(
            content=f"Rebuild preview: {term}",
            embeds=(embed,),
        )

    def status(self, *, title: str, message: str, failed: bool = False) -> DiscordMessagePayload:
        fields = tuple(_line_field(line) for line in message.splitlines()[1:] if ":" in line)
        description = message.splitlines()[0] if message.splitlines() else message
        embed = DiscordEmbedSpec(
            title=title,
            description=description,
            color=COLOR_FAILURE if failed else COLOR_SUCCESS,
            fields=fields,
        )
        return DiscordMessagePayload(content=description, embeds=(embed,))


def _messages_with_prefix(messages: list[str], prefixes: tuple[str, ...]) -> list[str]:
    return [message for message in messages if message.startswith(prefixes)]


def _list_field(
    name: str,
    values: list[str],
    *,
    inline: bool = False,
    limit: int = 8,
) -> DiscordEmbedFieldSpec:
    preview = values[:limit]
    lines = [f"- {value}" for value in preview]
    if len(values) > len(preview):
        lines.append(f"- ... and {len(values) - len(preview)} more")
    return DiscordEmbedFieldSpec(name=name, value="\n".join(lines), inline=inline)


def _positioning_field(results: list[CardPositioningResult]) -> DiscordEmbedFieldSpec:
    lines = [_positioning_line(result) for result in results[:8]]
    if len(results) > len(lines):
        lines.append(f"- ... and {len(results) - len(lines)} more")
    return DiscordEmbedFieldSpec(name="Queue Position", value="\n".join(lines), inline=False)


def _positioning_line(result: CardPositioningResult) -> str:
    label = result.label or "card"
    position = _position_change(result)
    frequency = _frequency_detail(result)
    if result.status == "failed":
        reason = POSITIONING_FAILURE_DISPLAY_REASON
    elif position and result.reason == "frequency rank":
        reason = ""
    else:
        reason = result.reason
    detail_parts = [part for part in (position, frequency, reason) if part]
    detail = "; ".join(detail_parts)
    if detail:
        return f"- {label}: {result.status} ({detail})"
    return f"- {label}: {result.status}"


def _position_change(result: CardPositioningResult) -> str:
    if not result.current_ranks and not result.new_ranks:
        return ""
    before = _number_span(result.current_ranks, empty="new")
    after = _number_span(result.new_ranks, empty="unchanged")
    if result.action == "added":
        rank_detail = f"profile frequency rank {before} -> {after}"
    elif result.action == "re-added":
        rank_detail = f"profile priority rank {before} -> {after}"
    else:
        rank_detail = f"profile rank {before} -> {after}"
    due_detail = _anki_due_change(result)
    return "; ".join(part for part in (rank_detail, due_detail) if part)


def _anki_due_change(result: CardPositioningResult) -> str:
    if not result.current_due_values and not result.new_due_values:
        return ""
    before = _number_span(result.current_due_values, empty="new", prefix="#")
    after = _number_span(result.new_due_values, empty="unchanged", prefix="#")
    return f"Anki due value {before} -> {after}"


def _number_span(
    values: tuple[int, ...],
    *,
    empty: str,
    prefix: str = "",
) -> str:
    if not values:
        return empty
    formatted = [f"{prefix}{value}" for value in values]
    if len(values) == 1:
        return formatted[0]
    if all(
        right == left + 1
        for left, right in zip(values, values[1:], strict=False)
    ):
        return f"{formatted[0]}-{formatted[-1]}"
    return ", ".join(formatted)


def _frequency_detail(result: CardPositioningResult) -> str:
    if result.frequency is None:
        return ""
    if result.matched_term:
        return f"frequency {result.frequency} for {result.matched_term}"
    return f"frequency {result.frequency}"


def _identity_footer(state: NoteEditState) -> str:
    parts = []
    if state.profile_id:
        parts.append(f"profile={state.profile_id}")
    if state.template_id:
        parts.append(f"template={state.template_id}")
    if state.note_id:
        parts.append(f"note={state.note_id}")
    return " | ".join(parts)


def _selection_title(note: NoteEditState, index: int) -> str:
    label = note.display_label or note.note_key or f"note {note.note_id}"
    return f"{index}. {label}"


def _selection_value(note: NoteEditState) -> str:
    details = []
    if note.note_key:
        details.append(f"key={note.note_key}")
    if note.profile_id:
        details.append(f"profile={note.profile_id}")
    if note.template_id:
        details.append(f"template={note.template_id}")
    details.append(f"note={note.note_id}")
    return " | ".join(details)


def _preview_line_field(line: str) -> DiscordEmbedFieldSpec:
    if ":" in line:
        name, value = line.split(":", 1)
        return DiscordEmbedFieldSpec(_clean_preview(name), _clean_preview(value.strip()))
    return DiscordEmbedFieldSpec("Detail", _clean_preview(line))


def _line_field(line: str) -> DiscordEmbedFieldSpec:
    name, value = line.split(":", 1)
    return DiscordEmbedFieldSpec(_clean_preview(name), _clean_preview(value.strip()))


def _clean_preview(value: str) -> str:
    value = _MARKDOWN_LINK_RE.sub(r"\1", value)
    value = _BOLD_RE.sub(r"\1", value)
    value = html.unescape(value)
    return value.strip()

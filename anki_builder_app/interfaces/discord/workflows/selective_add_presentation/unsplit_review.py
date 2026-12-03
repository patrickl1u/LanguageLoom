"""Whole-card review text, derived from captured identities and display-only English."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from anki_builder_app.deck_content.sense_split import canonical_note_key_identity
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStatus,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import (
    UnsplitExampleSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from .options import selective_card_state_status
from .pronunciation import (
    pronunciation_line,
    unsplit_preview_pronunciations,
    unsplit_pronunciation_warning,
)

REVIEW_PAGE_SIZE = 5


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def target_state(preview: SelectiveAddPreview, note_key: str) -> SelectiveCardState:
    snapshot = preview.card_state_snapshot
    if snapshot.status is not SelectiveCardStatus.READY:
        return SelectiveCardState.UNKNOWN
    identity = canonical_note_key_identity(snapshot.persisted_note_key(note_key))
    return next(
        (
            entry.card_state
            for entry in snapshot.unsplit_cards
            if entry.is_target
            and canonical_note_key_identity(entry.note_key) == identity
        ),
        SelectiveCardState.UNKNOWN,
    )


def action_label(state: SelectiveCardState) -> str:
    if state is SelectiveCardState.UNKNOWN:
        return "Not checked"
    if state is SelectiveCardState.NEW:
        return "Add"
    if state is SelectiveCardState.EXISTING_NO_CARDS:
        return "Recreate missing cards"
    return "Update"


def english_for_review(
    text: str,
    fallback: str,
    cache: ExampleTranslationCache,
    *,
    automatic: bool,
    translations_settled: bool,
) -> str:
    english = cache.english.get(text) or fallback
    pending = automatic and text not in cache.english and not translations_settled
    if pending:
        return (english + "\n" if english else "") + "Translating English…"
    return english or "English translation unavailable."


def card_sections(
    preview: SelectiveAddPreview,
    draft: UnsplitExampleSelection,
    index: int,
    cache: ExampleTranslationCache,
    display: ChineseDisplayFormatter,
    *,
    translations_settled: bool = False,
) -> tuple[tuple[str, str], ...]:
    target = draft.targets[index]
    candidate = dict(draft.chosen).get(target.note_key)
    state = target_state(preview, target.note_key)
    sections = [
        ("On save", action_label(state)),
        ("Card state", selective_card_state_status(state)),
        ("Definitions", display.text("; ".join(target.definitions))),
        (
            "Sentence",
            display.text(candidate.text)
            if candidate
            else "Choose an example before saving.",
        ),
    ]
    if candidate is not None:
        automatic = preview.example_difficulty == "beginner"
        if preview.language_pack_id == "chinese" and (automatic or cache.show_english):
            sections.append(
                (
                    "English",
                    english_for_review(
                        candidate.text,
                        candidate.translation,
                        cache,
                        automatic=automatic,
                        translations_settled=translations_settled,
                    ),
                )
            )
        sections.append(
            ("Source", display.text(candidate.source_label or "Not provided"))
        )
    return tuple(sections)


def review_payload(
    preview: SelectiveAddPreview,
    draft: UnsplitExampleSelection,
    cache: ExampleTranslationCache,
    display: ChineseDisplayFormatter,
    pronunciations: Mapping[int, str],
    *,
    page: int,
    selected_index: int,
    translations_settled: bool = False,
) -> DiscordMessagePayload:
    start = page * REVIEW_PAGE_SIZE
    fields = []
    for index in range(start, min(start + REVIEW_PAGE_SIZE, len(draft.targets))):
        target = draft.targets[index]
        sections = dict(
            card_sections(
                preview,
                draft,
                index,
                cache,
                display,
                translations_settled=translations_settled,
            )
        )
        text = (
            clip(sections["Definitions"], 180) + "\n" + clip(sections["Sentence"], 260)
        )
        if "English" in sections:
            text += "\n**English:** " + clip(sections["English"], 260)
        if sections["On save"] == "Update":
            text += "\n" + sections["Card state"]
        fields.append(
            DiscordEmbedFieldSpec(
                clip(
                    f"Card {index + 1} · {clip(display.text(target.pos_label), 60)} · {sections['On save']}",
                    256,
                ),
                text,
            )
        )
    counts = Counter(
        action_label(target_state(preview, target.note_key)) for target in draft.targets
    )
    summary = "; ".join(
        f"{label}: {counts[label]}"
        for label in ("Add", "Update", "Recreate missing cards", "Not checked")
        if counts[label]
    )
    fields.append(
        DiscordEmbedFieldSpec(
            "Save plan · all cards",
            summary + ". Save checks Anki again before writing.",
        )
    )
    guidance = "Review the selected examples. Nothing is saved until you press Save."
    status = preview.card_state_snapshot.status
    if status is SelectiveCardStatus.PENDING:
        guidance += "\nChecking card status…"
    elif status is SelectiveCardStatus.UNAVAILABLE:
        guidance += (
            "\nCard status unavailable. Retry Card Status, or Save to check again."
        )
    warnings = []
    if preview.card_state_snapshot.family_conflicts:
        warnings.append(
            "Conflicting card families. Resolve them in /edit before saving."
        )
    if preview.disabled_reason:
        warnings.append(preview.disabled_reason)
    if preview.has_existing_split_cards:
        warnings.append(
            "Existing split cards may block this save. Use /edit to repair the card family."
        )
    warning = unsplit_pronunciation_warning(preview)
    if warning:
        warnings.append(warning)
    reading = pronunciation_line(
        preview.pronunciation_label,
        unsplit_preview_pronunciations(preview, pronunciations),
    )
    description = "\n".join(
        part
        for part in (
            clip(reading, 200),
            guidance,
            clip(display.text("\n".join(warnings)), 400),
        )
        if part
    )
    return DiscordMessagePayload(
        content=f"Review your cards, then save. Change example and Full text apply to Card {selected_index + 1}.",
        embeds=(
            DiscordEmbedSpec(
                title=clip(
                    f"Review cards · {display.word(preview.primary or preview.term, preview.secondary)}",
                    256,
                ),
                description=clip(description, 800),
                fields=tuple(fields),
                footer=f"{preview.language_pack_id.title()} · {preview.example_difficulty.title()} · Cards {start + 1}–{min(start + REVIEW_PAGE_SIZE, len(draft.targets))} of {len(draft.targets)} · Selected: Card {selected_index + 1}",
            ),
        ),
    )


def full_text_payload(
    preview: SelectiveAddPreview,
    draft: UnsplitExampleSelection,
    index: int,
    cache: ExampleTranslationCache,
    display: ChineseDisplayFormatter,
    *,
    translations_settled: bool = False,
) -> tuple[DiscordMessagePayload, str | None]:
    title = f"Card {index + 1} · {display.text(preview.primary or preview.term)}"
    text = "\n\n".join(
        f"**{label}**\n{value}"
        for label, value in card_sections(
            preview,
            draft,
            index,
            cache,
            display,
            translations_settled=translations_settled,
        )
    )
    if len(title) <= 256 and len(text) <= 3800:
        return DiscordMessagePayload(
            embeds=(DiscordEmbedSpec(title=title, description=text),)
        ), None
    return DiscordMessagePayload(
        content="Full card text is attached."
    ), title + "\n\n" + text

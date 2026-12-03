"""Pronunciation selection and provenance rendering."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Mapping

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveSenseOption,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
)
from anki_builder_app.languages import (
    PronunciationOption,
    PronunciationProvenance,
    merge_pronunciation_options,
)

from .options import truncate


MAX_PRONUNCIATION_PROVENANCE_LINES = 10


def preview_pronunciations(
    preview: SelectiveAddPreview,
    *,
    options: tuple[SelectiveSenseOption, ...] | None = None,
) -> tuple[str, ...]:
    """Return distinct pronunciation values visible in a preview."""

    return tuple(
        option.value
        for option in preview_pronunciation_options(
            preview,
            options=options,
        )
    )


def preview_pronunciation_options(
    preview: SelectiveAddPreview,
    *,
    options: tuple[SelectiveSenseOption, ...] | None = None,
) -> tuple[PronunciationOption, ...]:
    """Return readings with provenance merged across visible senses."""

    collected: list[PronunciationOption] = []
    source_options = preview.options if options is None else options
    for option in source_options:
        collected.extend(
            option.pronunciation_options
            or (PronunciationOption(option.pronunciation),)
        )

    if (
        not any(option.value.strip() for option in collected)
        and options is None
    ):
        for bundle in preview.bundles:
            collected.extend(
                bundle.pronunciation_options
                or (PronunciationOption(bundle.pronunciation),)
            )

    seed = preview.seed_pronunciation.strip()
    if not any(option.value.strip() for option in collected) and seed:
        collected.append(PronunciationOption(seed))
    return merge_pronunciation_options(collected)


def unsplit_preview_pronunciations(
    preview: SelectiveAddPreview,
    bundle_pronunciations: Mapping[int, str],
) -> tuple[str, ...]:
    """Return current per-bundle pronunciation choices for unsplit add."""

    values: list[str] = []
    for bundle_index, bundle in enumerate(preview.bundles):
        value = (
            bundle_pronunciations.get(bundle_index)
            or bundle.pronunciation
        ).strip()
        if value and value not in values:
            values.append(value)
    seed = preview.seed_pronunciation.strip()
    if not values and seed:
        values.append(seed)
    return tuple(values)


def preview_has_pronunciation_disambiguation(
    preview: SelectiveAddPreview,
) -> bool:
    """Return whether visible senses have multiple distinct readings."""

    return (
        len(
            {
                value.casefold()
                for value in preview_pronunciations(preview)
            }
        )
        > 1
    )


def ambiguous_bundle_indices(
    preview: SelectiveAddPreview,
) -> tuple[int, ...]:
    """Return bundles that require an explicit pronunciation choice."""

    return tuple(
        bundle_index
        for bundle_index, bundle in enumerate(preview.bundles)
        if len(
            {
                option.value.casefold()
                for option in bundle.pronunciation_options
                if option.value.strip()
            }
        )
        > 1
    )


def pronunciation_provenance_label(
    option: PronunciationOption, *, display: ChineseDisplayFormatter | None = None
) -> str:
    """Return compact pronunciation metadata for a select menu."""

    return truncate(
        " / ".join(item.label for item in display_pronunciation_provenance(option)),
        100,
        display=display,
    )


def pronunciation_provenance_detail(
    option: PronunciationOption,
) -> str:
    """Return detailed source/register provenance for a reading."""

    return " / ".join(
        item.detail or item.label
        for item in display_pronunciation_provenance(option)
    )


def display_pronunciation_provenance(
    option: PronunciationOption,
) -> tuple[PronunciationProvenance, ...]:
    """Hide redundant standard-register provenance where appropriate."""

    specific = tuple(
        item
        for item in option.provenance
        if item.category != "register" or item.key != "standard"
    )
    if any(item.category == "register" for item in specific):
        return specific
    return option.provenance


def pronunciation_options_summary(
    options: tuple[PronunciationOption, ...],
) -> str:
    """Return slash-separated visible reading values."""

    return " / ".join(
        option.value for option in options if option.value.strip()
    )


def unsplit_pronunciation_warning(
    preview: SelectiveAddPreview,
) -> str:
    """Explain why an overly ambiguous unsplit write is disabled."""

    if len(ambiguous_bundle_indices(preview)) <= 4:
        return ""
    return (
        "Pronunciation warning: more than four bundles are ambiguous, "
        "so Keep as one card is disabled. Use Split by meaning to preserve each "
        "sense reading."
    )


def split_loading_pronunciations(
    preview: SelectiveAddPreview,
    option_ids: tuple[str, ...],
    sense_pronunciations: Mapping[str, str],
) -> tuple[str, ...]:
    """Return current readings for selected split cards."""

    values: list[str] = []
    for option_id in option_ids:
        option = preview.option_by_id(option_id)
        value = validated_option_pronunciation(
            option,
            sense_pronunciations.get(option_id),
        )
        if value not in values:
            values.append(value)
    return tuple(values)


def pronunciation_line(
    label: str,
    pronunciations: tuple[str, ...],
) -> str:
    """Render a bounded inline-code pronunciation summary."""

    if not pronunciations:
        return ""
    rendered = ", ".join(
        f"`{inline_code_value(pronunciation)}`"
        for pronunciation in pronunciations
    )
    return f"{label or 'Pronunciation'}: {rendered}"


def inline_code_value(value: str) -> str:
    """Keep pronunciation values inside Discord inline code."""

    return value.replace("`", "'")


def pronunciation_provenance_field(
    preview: SelectiveAddPreview,
) -> DiscordEmbedFieldSpec | None:
    """Render reading provenance when it provides useful distinctions."""

    options = preview_pronunciation_options(preview)
    displayed = tuple(
        display_pronunciation_provenance(option)
        for option in options
    )
    explicit = tuple(
        item
        for option_provenance in displayed
        for item in option_provenance
    )
    if not explicit:
        return None
    register_only = all(
        item.category == "register" for item in explicit
    )
    if register_only and len(options) < 2:
        return None

    visible = options[:MAX_PRONUNCIATION_PROVENANCE_LINES]
    lines = [
        f"`{inline_code_value(option.value)}` \u2014 "
        f"{pronunciation_provenance_detail(option) or 'Unspecified dictionary reading'}"
        for option in visible
    ]
    if len(options) > len(visible):
        lines.append(
            f"\u2026 and {len(options) - len(visible)} more"
        )
    return DiscordEmbedFieldSpec(
        (
            "Pronunciation by register"
            if register_only
            else "Reading details"
        ),
        "\n".join(lines),
        inline=False,
    )

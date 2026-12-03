"""Definition, dictionary-source, and provenance evidence rendering."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Iterable
from urllib.parse import urlparse

from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionLookupResult,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.sense_split import (
    split_definition_senses,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveSenseOption,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    definition_lookup_example,
    definition_lookup_source_url,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
)

from .options import (
    selective_bundle_options,
    selective_card_state_status,
    selective_manual_split_block_reason,
    selective_manual_split_blocked_options,
    sense_option_status,
    truncate,
)
from .pronunciation import (
    preview_has_pronunciation_disambiguation,
    pronunciation_options_summary,
)


MAX_PREVIEW_SOURCE_LINKS = 5


def preview_source_field(
    preview: SelectiveAddPreview,
) -> DiscordEmbedFieldSpec | None:
    """Render dictionary or synthesized-definition source evidence."""

    if preview.definition_override is not None:
        return None
    if preview.definition_lookup is not None:
        return definition_evidence_source_field(
            preview.definition_lookup
        )

    source_urls = preview_dictionary_source_urls(preview)
    if not source_urls:
        return None
    visible_urls = source_urls[:MAX_PREVIEW_SOURCE_LINKS]
    lines = [
        source_markdown_link(
            source_url,
            provider=source_provider_label(source_url),
            term=preview.matched_term or preview.term,
        )
        for source_url in visible_urls
    ]
    if len(source_urls) > len(visible_urls):
        lines.append(
            f"\u2026 and {len(source_urls) - len(visible_urls)} "
            "more sources"
        )
    return DiscordEmbedFieldSpec(
        (
            "Dictionary Source"
            if len(source_urls) == 1
            else "Dictionary Sources"
        ),
        "\n".join(lines),
        inline=False,
    )


def definition_evidence_source_field(
    result: DefinitionLookupResult,
) -> DiscordEmbedFieldSpec | None:
    """Render the safe source link for a synthesized definition."""

    if not result.has_definition:
        return None
    source_url = safe_source_url(
        definition_lookup_source_url(result)
    )
    if not source_url:
        return None
    cue = next(
        (value for value in result.search_cues if value),
        "",
    )
    return DiscordEmbedFieldSpec(
        "Definition Evidence",
        source_markdown_link(
            source_url,
            provider=source_provider_label(source_url),
            term=cue,
        ),
        inline=False,
    )


def preview_dictionary_source_urls(
    preview: SelectiveAddPreview,
) -> tuple[str, ...]:
    """Return distinct safe dictionary source URLs in display order."""

    bundle_indexes = tuple(
        dict.fromkeys(
            option.bundle_index for option in preview.options
        )
    )
    bundles = (
        tuple(
            preview.bundles[index]
            for index in bundle_indexes
            if 0 <= index < len(preview.bundles)
        )
        if bundle_indexes
        else preview.bundles
    )
    source_urls: list[str] = []
    for bundle in bundles:
        source_url = safe_source_url(bundle.source_url)
        if source_url and source_url not in source_urls:
            source_urls.append(source_url)
    return tuple(source_urls)


def safe_source_url(value: str) -> str:
    """Accept only credential-free HTTP(S) source URLs."""

    source_url = str(value or "").strip()
    if (
        not source_url
        or any(character.isspace() for character in source_url)
    ):
        return ""
    try:
        parsed = urlparse(source_url)
        hostname = parsed.hostname
    except ValueError:
        return ""
    if (
        parsed.scheme.casefold() not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return ""
    return source_url


def source_provider_label(source_url: str) -> str:
    """Return a stable human label for known evidence providers."""

    hostname = (urlparse(source_url).hostname or "").casefold()
    if hostname == "kaikki.org" or hostname.endswith(".kaikki.org"):
        return "Kaikki"
    if hostname == "jisho.org" or hostname.endswith(".jisho.org"):
        return "Jisho (JMdict)"
    if (
        hostname == "zh.wikipedia.org"
        or hostname.endswith(".zh.wikipedia.org")
    ):
        return "Chinese Wikipedia"
    return "Source"


def source_markdown_link(
    source_url: str,
    *,
    provider: str,
    term: str,
) -> str:
    """Render one safe Markdown link for a Discord embed field."""

    label_parts = [provider]
    clean_term = " ".join(str(term or "").split())
    if clean_term:
        label_parts.append(clean_term)
    label = " \u2014 ".join(
        markdown_link_label(part) for part in label_parts
    )
    markdown_url = (
        source_url.replace("(", "%28").replace(")", "%29")
    )
    return f"[{label}]({markdown_url})"


def markdown_link_label(value: str) -> str:
    """Escape the Markdown label characters used by source links."""

    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def sense_preview_fields(
    preview: SelectiveAddPreview,
    *,
    include_direct_unsplit_targets: bool = True,
    display: ChineseDisplayFormatter | None = None,
) -> list[DiscordEmbedFieldSpec]:
    """Render definition evidence and visible split senses."""

    if preview.definition_override is not None:
        return definition_override_fields(
            preview.definition_override
        ) + selective_card_state_fields(
            preview,
            include_direct_unsplit_targets=include_direct_unsplit_targets,
            display=display,
        )
    if preview.definition_lookup is not None:
        return definition_lookup_fields(
            preview.definition_lookup
        ) + selective_card_state_fields(
            preview,
            include_direct_unsplit_targets=include_direct_unsplit_targets,
            display=display,
        )
    if preview.needs_definition_lookup:
        fields = [
            DiscordEmbedFieldSpec(
                "Definition",
                "No dictionary definition found.",
                inline=False,
            ),
        ]
        fields.extend(
            selective_card_state_fields(
                preview,
                include_direct_unsplit_targets=include_direct_unsplit_targets,
                display=display,
            )
        )
        return fields
    if not preview.options:
        fields = [
            DiscordEmbedFieldSpec(
                "Senses",
                "No selectable split senses for this term.",
                inline=False,
            )
        ]
        fields.extend(
            selective_card_state_fields(
                preview,
                include_direct_unsplit_targets=include_direct_unsplit_targets,
                display=display,
            )
        )
        return fields
    show_pronunciation = (
        preview_has_pronunciation_disambiguation(preview)
    )

    def sense_line(
        option: SelectiveSenseOption,
        *,
        include_pos: bool,
    ) -> str:
        status = sense_option_status(option)
        block_reason = selective_manual_split_block_reason(preview, option)
        pronunciation = (
            f" ({pronunciation_options_summary(option.pronunciation_options)})"
            if show_pronunciation
            else ""
        )
        prefix = (
            f"{option.pos_label or 'POS'} sense"
            if include_pos
            else "Sense"
        )
        return (
            f"{prefix} {option.sense_index}: "
            f"[{status}]"
            f"{pronunciation} {option.definition}"
            + (f" — Blocked: {block_reason}." if block_reason else "")
        )

    bundle_indices = tuple(
        dict.fromkeys(option.bundle_index for option in preview.options)
    )
    grouped = (
        len(bundle_indices) > 1
        or bool(preview.bundle_definition_overrides)
    )
    if grouped:
        fields = []
        custom_indices = set(preview.bundle_definition_override_map)
        show_bundle_ordinal = len(bundle_indices) > 1
        for bundle_index in bundle_indices:
            bundle_options = selective_bundle_options(
                preview,
                bundle_index,
            )
            source_label = (
                "Custom"
                if bundle_index in custom_indices
                else "Dictionary"
            )
            sense_label = (
                "sense" if len(bundle_options) == 1 else "senses"
            )
            family_label = (
                f"Card {bundle_index + 1} · "
                f"{preview.bundles[bundle_index].family_label}"
                if show_bundle_ordinal
                else f"{preview.bundles[bundle_index].family_label} card"
            )
            heading = truncate(
                f"{family_label} · "
                f"{len(bundle_options)} {sense_label} · {source_label}",
                256,
                display=display,
            )
            fields.extend(
                _state_fields(
                    heading,
                    [
                        sense_line(option, include_pos=False)
                        for option in bundle_options
                    ],
                    display=display,
                )
            )
    else:
        fields = [
            DiscordEmbedFieldSpec(
                name="Senses",
                value=_bounded_state_lines(
                    [
                        sense_line(option, include_pos=True)
                        for option in preview.options
                    ]
                , display=display),
                inline=False,
            )
        ]
    fields.extend(manual_split_block_fields(preview, display=display))
    fields.extend(
        selective_card_state_fields(
            preview,
            include_target_states=False,
            include_direct_unsplit_targets=include_direct_unsplit_targets,
            display=display,
        )
    )
    return fields


def manual_split_block_fields(
    preview: SelectiveAddPreview,
    *,
    options: tuple[SelectiveSenseOption, ...] | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> list[DiscordEmbedFieldSpec]:
    """Render every exact sense route that requires migration through Edit."""

    blocked_options = selective_manual_split_blocked_options(preview)
    if options is not None:
        requested_ids = {option.option_id for option in options}
        blocked_options = tuple(
            option
            for option in blocked_options
            if option.option_id in requested_ids
        )
    if not blocked_options:
        return []
    return _state_fields(
        "Blocked Split Routes",
        [
            f"{option.pos_label or 'POS'} sense {option.sense_index}: "
            f"{selective_manual_split_block_reason(preview, option)}."
            for option in blocked_options
        ],
        display=display,
    )


def selective_card_state_fields(
    preview: SelectiveAddPreview,
    *,
    include_target_states: bool = True,
    include_direct_unsplit_targets: bool = False,
    display: ChineseDisplayFormatter | None = None,
) -> list[DiscordEmbedFieldSpec]:
    """Render exact targets and existing split/unsplit cards independently."""

    fields: list[DiscordEmbedFieldSpec] = []
    snapshot = preview.card_state_snapshot
    targets = tuple(
        entry
        for entry in (*snapshot.split_cards, *snapshot.unsplit_cards)
        if entry.is_target
    )
    if include_target_states and targets:
        target_lines = [
            f"{entry.label}: {selective_card_state_status(entry.card_state)}"
            for entry in targets
        ]
        fields.extend(_state_fields("Target Card State", target_lines, display=display))
    elif include_direct_unsplit_targets:
        unsplit_targets = tuple(
            entry for entry in snapshot.unsplit_cards if entry.is_target
        )
        if unsplit_targets:
            target_lines = [
                f"{entry.label}: "
                f"{selective_card_state_status(entry.card_state)}"
                for entry in unsplit_targets
            ]
            fields.extend(
                _state_fields("Direct Unsplit Targets", target_lines, display=display)
            )

    existing_split_cards = snapshot.existing_split_cards
    existing_unsplit_cards = snapshot.existing_unsplit_cards
    if include_direct_unsplit_targets:
        # Sense lines already inventory split targets, and the direct-unsplit
        # field above inventories unsplit targets. Keep only additional family
        # evidence here so one target is not presented twice.
        existing_split_cards = tuple(
            entry for entry in existing_split_cards if not entry.is_target
        )
        existing_unsplit_cards = tuple(
            entry for entry in existing_unsplit_cards if not entry.is_target
        )

    if existing_split_cards:
        split_lines = [
            f"{entry.label}: {selective_card_state_status(entry.card_state)}"
            for entry in existing_split_cards
        ]
        fields.extend(
            _state_fields("Existing Split Cards", split_lines, display=display)
        )
    if existing_unsplit_cards:
        unsplit_lines = [
            f"{entry.label}: {selective_card_state_status(entry.card_state)}"
            for entry in existing_unsplit_cards
        ]
        fields.extend(
            _state_fields("Existing Unsplit Cards", unsplit_lines, display=display)
        )
    return fields


def _bounded_state_lines(lines: list[str], *, display: ChineseDisplayFormatter | None = None) -> str:
    visible = [truncate(line, 200, display=display) for line in lines[:8]]
    if len(lines) > len(visible):
        visible.append(f"… and {len(lines) - len(visible)} more")
    return truncate("\n".join(visible), 1024, display=display)


def _state_fields(
    name: str, lines: list[str], *, display: ChineseDisplayFormatter | None = None
) -> list[DiscordEmbedFieldSpec]:
    """Render every compact state line across bounded Discord fields."""

    chunks: list[list[str]] = []
    current: list[str] = []
    current_length = 0
    for raw_line in lines:
        line = truncate(raw_line, 200, display=display)
        added_length = len(line) + (1 if current else 0)
        if current and current_length + added_length > 1024:
            chunks.append(current)
            current = []
            current_length = 0
            added_length = len(line)
        current.append(line)
        current_length += added_length
    if current:
        chunks.append(current)
    total = len(chunks)
    return [
        DiscordEmbedFieldSpec(
            name if total == 1 else f"{name} ({index}/{total})",
            "\n".join(chunk),
            inline=False,
        )
        for index, chunk in enumerate(chunks, start=1)
    ]


def definition_lookup_preview_detail(
    result: DefinitionLookupResult,
) -> str:
    """Render the status detail for definition lookup."""

    if result.has_definition:
        return (
            "Review the synthesized definition, then save the card "
            "if it looks right."
        )
    if result.status == "error":
        return (
            "Definition lookup failed: "
            f"{result.error or result.error_type or result.reason}"
        )
    return (
        result.reason
        or "No safe definition was found from the available evidence."
    )


def definition_lookup_fields(
    result: DefinitionLookupResult,
) -> list[DiscordEmbedFieldSpec]:
    """Render synthesized definition result fields."""

    if not result.has_definition:
        return [
            DiscordEmbedFieldSpec(
                "Lookup Status",
                result.status,
                inline=True,
            ),
            DiscordEmbedFieldSpec(
                "Reason",
                result.reason or "No definition was returned.",
                inline=False,
            ),
        ]
    fields = [
        DiscordEmbedFieldSpec(
            "Definition",
            result.definition_en,
            inline=False,
        ),
        DiscordEmbedFieldSpec(
            "Source",
            result.definition_source,
            inline=True,
        ),
        DiscordEmbedFieldSpec(
            "Confidence",
            f"{result.confidence:.2f}",
            inline=True,
        ),
    ]
    details = []
    if result.part_of_speech:
        details.append(result.part_of_speech)
    if result.register and result.register != "unknown":
        details.append(result.register)
    if result.decision:
        details.append(f"decision={result.decision}")
    if details:
        fields.append(
            DiscordEmbedFieldSpec(
                "Details",
                ", ".join(details),
                inline=False,
            )
        )
    example = definition_lookup_example(result)
    if example is not None:
        fields.append(
            DiscordEmbedFieldSpec(
                "Best Example",
                example.zh,
                inline=False,
            )
        )
    fields.append(
        DiscordEmbedFieldSpec(
            "Evidence",
            f"zhwiki exact matches: {len(result.evidence)}; "
            f"useful examples: {len(result.useful_example_indices)}",
            inline=False,
        )
    )
    if result.reason:
        fields.append(
            DiscordEmbedFieldSpec(
                "Reason",
                result.reason,
                inline=False,
            )
        )
    return fields[:10]


def definition_override_fields(
    override: DefinitionOverride,
) -> list[DiscordEmbedFieldSpec]:
    """Render one normalized custom definition override."""

    override = normalize_definition_override(override)
    fields = [
        DiscordEmbedFieldSpec(
            "Definition",
            override.definition,
            inline=False,
        ),
        DiscordEmbedFieldSpec(
            "Source",
            override.source,
            inline=True,
        ),
    ]
    if override.part_of_speech:
        fields.append(
            DiscordEmbedFieldSpec(
                "POS",
                override.part_of_speech,
                inline=True,
            )
        )
    return fields


def definition_override_for_lookup(
    result: DefinitionLookupResult | None,
) -> DefinitionOverride | None:
    """Build the editable custom-definition draft for a lookup."""

    if result is None or not result.has_definition:
        return None
    return DefinitionOverride(
        definition=result.definition_en,
        source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
        part_of_speech=result.part_of_speech,
    )


def joined_definition_draft(
    definitions: Iterable[str],
) -> str:
    """Join dictionary definitions into an editable deterministic draft."""

    senses = split_definition_senses(definitions)
    if senses:
        if len(senses) == 1:
            return senses[0].definition
        return "\n".join(
            f"{index}. {sense.definition}"
            for index, sense in enumerate(senses, start=1)
        )
    clean: list[str] = []
    seen: set[str] = set()
    for definition in definitions:
        text = " ".join(str(definition or "").split())
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        clean.append(text)
    return "; ".join(clean)


def unambiguous_preview_part_of_speech(
    preview: SelectiveAddPreview,
) -> str:
    """Return the sole visible part-of-speech label, if one exists."""

    labels = {
        option.pos_label
        for option in preview.options
        if option.pos_label
    } or {
        bundle.part_of_speech_label
        for bundle in preview.bundles
        if bundle.part_of_speech_label
    }
    return next(iter(labels)) if len(labels) == 1 else ""


def definition_override_for_dictionary_preview(
    preview: SelectiveAddPreview,
) -> DefinitionOverride | None:
    """Build a deterministic custom-definition draft from dictionary data."""

    definitions = joined_definition_draft(
        option.definition
        for option in sorted(
            preview.options,
            key=lambda item: (
                item.bundle_index,
                item.sense_index,
            ),
        )
    )
    if not definitions:
        definitions = joined_definition_draft(
            preview.seed_definitions
        )
    if not definitions:
        definitions = joined_definition_draft(
            definition
            for bundle in preview.bundles
            for definition in bundle.definitions
        )
    if not definitions:
        return None
    return DefinitionOverride(
        definition=definitions,
        source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
        part_of_speech=unambiguous_preview_part_of_speech(
            preview
        ),
    )


def definition_override_for_bundle(
    preview: SelectiveAddPreview,
    bundle_index: int,
) -> DefinitionOverride:
    """Build the editable draft for one exact dictionary card family."""

    existing = preview.bundle_definition_override_map.get(bundle_index)
    if existing is not None:
        return existing
    options = sorted(
        selective_bundle_options(preview, bundle_index),
        key=lambda option: option.sense_index,
    )
    definitions = joined_definition_draft(
        option.definition for option in options
    )
    if not definitions:
        definitions = joined_definition_draft(
            preview.bundles[bundle_index].definitions
        )
    return DefinitionOverride(
        definition=definitions,
        source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
        part_of_speech=(
            preview.bundles[bundle_index].part_of_speech_label
        ),
    )


def preview_default_definition_override(
    preview: SelectiveAddPreview,
) -> DefinitionOverride | None:
    """Return the definition prefilled by the custom-definition modal."""

    if preview.definition_override is not None:
        return preview.definition_override
    return (
        definition_override_for_lookup(preview.definition_lookup)
        or definition_override_for_dictionary_preview(preview)
    )

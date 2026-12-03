"""Template-neutral note rebuild policy."""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from anki_builder_app.content.dictionaries.entries import extract_canonical_from_defs
from anki_builder_app.deck_content.candidate_helpers import (
    join_alt_forms,
    merge_unique_forms,
    split_alt_forms,
)
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.schema import (
    parse_note_key,
    replace_note_key_reading,
)
from anki_builder_app.deck_content.sense_split import is_strict_sense_key
from anki_builder_app.deck_content.templates import (
    EDIT_ACTION_REBUILD_CARD,
    CardTemplate,
    CardTemplateFieldData,
)
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    allow_seed_definitions,
    candidate_definition_data,
    split_dictionary_bundles_and_patches,
)
from anki_builder_app.deck_content.workflows.add_card_sources import SOURCE_LLM
from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    DictionaryFamilyConflictError,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState, strip_html
from anki_builder_app.languages import DictionaryLookupPolicy, LanguagePack


DEFINITION_FALLBACK_SOURCES = {"missing", "cedict"}
LLM_MARKER = "llm"
EXAMPLE_HIGHLIGHT_STYLE = "color: #e8a0a0;"

__all__ = [
    "RebuildRuntime",
    "RebuildTemplateResolver",
    "RebuildPreview",
    "ensure_rebuild_supported",
    "normalize_example_html",
    "preserve_definition_fields",
    "rebuild_note_fields",
    "rebuild_supported_notes",
    "render_rebuilt_fields",
    "should_preserve_existing_definition",
    "should_preserve_existing_llm_definition",
]


@dataclass(frozen=True, slots=True)
class RebuildPreview:
    """Immutable rebuilt fields and generated media awaiting confirmation."""

    field_updates: tuple[tuple[str, str], ...]
    word_audio_path: Path | None
    sentence_audio_path: Path | None
    original_word_audio_field: str
    original_sentence_audio_field: str
    alt_form_patches: tuple[AltFormPatch, ...]

    def __post_init__(self) -> None:
        field_names = [field_name for field_name, _value in self.field_updates]
        if any(not field_name for field_name in field_names):
            raise ValueError("rebuild preview field names cannot be empty")
        if len(field_names) != len(set(field_names)):
            raise ValueError("rebuild preview field names must be unique")
        if self.word_audio_path is not None:
            object.__setattr__(self, "word_audio_path", Path(self.word_audio_path))
        if self.sentence_audio_path is not None:
            object.__setattr__(
                self, "sentence_audio_path", Path(self.sentence_audio_path)
            )
        object.__setattr__(self, "field_updates", tuple(self.field_updates))
        object.__setattr__(self, "alt_form_patches", tuple(self.alt_form_patches))

    @property
    def fields(self) -> dict[str, str]:
        """Return a mutable copy of the fields selected for persistence."""

        return dict(self.field_updates)

    @property
    def media_paths(self) -> tuple[Path, ...]:
        """Return generated media paths in word, sentence order."""

        return tuple(
            path
            for path in (self.word_audio_path, self.sentence_audio_path)
            if path is not None
        )


class RebuildTemplateResolver(Protocol):
    """Resolve the active card template for one editable note."""

    def card_template_for_state(self, state: NoteEditState) -> CardTemplate:
        """Return the active template after validating the note state."""
        ...


class RebuildRuntime(RebuildTemplateResolver, Protocol):
    """Runtime operations required by neutral note rebuild policy."""

    @property
    def language_pack(self) -> LanguagePack:
        """Return the language behavior used to rebuild the note."""
        ...

    @property
    def media_dir(self) -> Path:
        """Return the directory for regenerated note media."""
        ...

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        """Return notes matching one canonical lookup term."""
        ...

    def synthesize_word_audio(
        self,
        term: str,
        pronunciation: str = "",
        output_dir: str | Path = "media",
        force_refresh: bool = False,
    ) -> tuple[str, Path | None]:
        """Return regenerated word audio field and media path."""
        ...

    def synthesize_sentence_audio(
        self,
        sentence: str,
        term: str,
        pronunciation: str,
        output_dir: str | Path,
        force_refresh: bool = False,
    ) -> tuple[str, Path | None]:
        """Return regenerated sentence audio field and media path."""
        ...


def ensure_rebuild_supported(template: CardTemplate) -> None:
    """Reject templates that do not explicitly support rebuild."""

    if not template.supports_edit_action(EDIT_ACTION_REBUILD_CARD):
        raise ValueError(
            f"card template {template.template_id!r} does not support rebuild"
        )


def rebuild_supported_notes(
    notes: list[NoteEditState],
    runtime: RebuildTemplateResolver,
) -> list[NoteEditState]:
    """Return only notes whose templates explicitly support rebuild."""

    return [
        note
        for note in notes
        if runtime.card_template_for_state(note).supports_edit_action(
            EDIT_ACTION_REBUILD_CARD
        )
    ]


def should_preserve_existing_llm_definition(
    fields: dict[str, str],
    new_definition_source: str,
    card_template: CardTemplate,
) -> bool:
    """Return whether rebuild should preserve an existing LLM definition."""

    if new_definition_source not in DEFINITION_FALLBACK_SOURCES:
        return False
    source = card_template.field_value(
        fields, card_template.definition_source_field
    ).casefold()
    flag = card_template.field_value(
        fields, card_template.definition_flag_field
    ).casefold()
    definition = card_template.field_value(
        fields, card_template.definition_field
    ).casefold()
    return (
        LLM_MARKER in source
        or LLM_MARKER in flag
        or "ai-generated" in flag
        or "generated by ai" in flag
        or "llm-generated" in definition
    )


def should_preserve_existing_definition(
    fields: dict[str, str],
    new_definition_source: str,
    card_template: CardTemplate,
) -> bool:
    """Return whether rebuild should keep the existing definition."""

    if new_definition_source not in DEFINITION_FALLBACK_SOURCES:
        return False
    existing_definition = strip_html(
        card_template.field_value(fields, card_template.definition_field)
    ).strip()
    if not existing_definition:
        return False
    existing_source = (
        card_template.field_value(
            fields,
            card_template.definition_source_field,
        )
        .casefold()
        .strip()
    )
    if existing_source in DEFINITION_FALLBACK_SOURCES:
        return should_preserve_existing_llm_definition(
            fields,
            new_definition_source,
            card_template,
        )
    return True


def normalize_example_html(example_html: str, terms: list[str]) -> str:
    """Return clean escaped example HTML with the first matching term highlighted."""

    plain_example = strip_html(example_html)
    if not plain_example:
        return ""
    clean_html = html.escape(plain_example)
    for term in _unique_example_terms(terms):
        escaped_term = html.escape(term)
        if escaped_term in clean_html:
            highlight = (
                f'<b><span style="{EXAMPLE_HIGHLIGHT_STYLE}">{escaped_term}</span></b>'
            )
            return clean_html.replace(escaped_term, highlight, 1)
    return clean_html


def preserve_definition_fields(
    new_fields: dict[str, str],
    existing_fields: dict[str, str],
    card_template: CardTemplate,
) -> dict[str, str]:
    """Return rebuilt fields while preserving current definition metadata."""

    fields = dict(new_fields)
    for field_name in (
        card_template.definition_field,
        card_template.definition_flag_field,
        card_template.definition_source_field,
    ):
        if field_name:
            fields[field_name] = existing_fields.get(field_name, "")
    return fields


def render_rebuilt_fields(
    *,
    primary: str,
    secondary: str,
    part_of_speech_label: str,
    part_of_speech_key: str,
    pronunciation: str,
    word_audio_field: str,
    sentence_audio_field: str,
    example_html: str,
    example_translation: str,
    example_source: str,
    example_flag: str,
    definitions: tuple[str, ...],
    definition_source: str,
    definition_flag: str,
    definition_html_override: str | None,
    image_field: str,
    image_front_field: str,
    usage_notes: str,
    alt_forms_field: str,
    source: str,
    language_pack: LanguagePack,
    template: CardTemplate,
) -> dict[str, str]:
    """Render rebuilt fields through the active card template."""

    fields = template.render_candidate_fields(
        CardTemplateFieldData(
            primary=primary,
            secondary=secondary,
            part_of_speech_label=part_of_speech_label,
            part_of_speech_key=part_of_speech_key,
            pronunciation=pronunciation,
            word_audio_field=word_audio_field,
            sentence_audio_field=sentence_audio_field,
            example_html=example_html,
            example_translation=example_translation,
            example_source=example_source,
            example_flag=example_flag,
            definitions=definitions,
            definition_source=definition_source,
            definition_flag=definition_flag,
            language_notes_html=language_pack.character_breakdown(primary, secondary),
            image_field=image_field,
            image_front_field=image_front_field,
            notes=usage_notes,
            alt_forms=alt_forms_field,
            source=source,
        )
    )
    if definition_html_override is not None:
        fields[
            template.require_field(
                template.definition_field,
                "overriding rebuilt definition",
            )
        ] = definition_html_override
    return fields


def rebuild_note_fields(
    state: NoteEditState,
    runtime: RebuildRuntime,
) -> tuple[dict[str, str], Path | None, Path | None, tuple[AltFormPatch, ...]]:
    """Rebuild dictionary-derived fields and generated audio for one note."""

    resolved_template = runtime.card_template_for_state(state)
    ensure_rebuild_supported(resolved_template)
    state_values = state.template_values(resolved_template)
    term = state_values.primary
    state_pos = state_values.part_of_speech
    resolved_language_pack = runtime.language_pack
    media_dir = runtime.media_dir
    dictionary_lookup = resolved_language_pack.dictionary_lookup(
        term,
        policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
    )
    match = dictionary_lookup.match
    entries = list(match.entries) if match else []
    matched_term = match.matched_term if match else term
    forms = resolved_language_pack.script_forms(
        term,
        entries,
        matched_term,
    )
    primary = forms.primary
    secondary = forms.secondary

    canonical_from_defs = extract_canonical_from_defs(entries)
    if canonical_from_defs and canonical_from_defs != primary:
        canonical_notes = runtime.find_notes_by_lookup_term(canonical_from_defs)
        if canonical_notes:
            raise ValueError(
                f"{term} is an alternative form of {canonical_from_defs} \u2014 "
                "use /addcards to merge it onto the canonical card instead"
            )

    seed = resolved_language_pack.dictionary_seed(
        primary,
        secondary,
        term,
        part_of_speech_label=state_pos,
    )
    bundles = resolved_language_pack.dictionary_bundles(
        entries,
        term,
        primary,
        secondary,
        matched_term,
        seed,
    )
    bundles, alt_patches = split_dictionary_bundles_and_patches(term, primary, bundles)
    if not bundles:
        raise ValueError(
            f"{term} has no real bundles after filtering \u2014 use /addcards instead"
        )

    key_parts = parse_note_key(state.note_key)
    family_number = key_parts.etymology if key_parts else 0
    matching_bundles = [
        bundle for bundle in bundles if bundle.part_of_speech_label == state_pos
    ]
    if family_number:
        matching_bundles = [
            bundle for bundle in matching_bundles
            if bundle.etymology_number == family_number
        ]
        if len(matching_bundles) != 1:
            raise DictionaryFamilyConflictError(
                "The saved dictionary group is no longer available; review the card."
            )
    elif len({bundle.etymology_number for bundle in matching_bundles}) > 1:
        raise DictionaryFamilyConflictError(
            "Choose Senses in Rebuild to select the dictionary group for this legacy card."
        )
    target_bundle = matching_bundles[0] if matching_bundles else bundles[0]
    definitions, definition_source = candidate_definition_data(
        target_bundle,
        seed.definitions,
        allow_seed_definitions(entries, bundles),
    )

    if should_preserve_existing_definition(
        state.fields,
        definition_source,
        resolved_template,
    ):
        definition_html_override = resolved_template.field_value(
            state.fields,
            resolved_template.definition_field,
        )
        rendered_definition_flag = resolved_template.field_value(
            state.fields,
            resolved_template.definition_flag_field,
        )
        rendered_definition_source = (
            resolved_template.field_value(
                state.fields,
                resolved_template.definition_source_field,
            )
            or SOURCE_LLM
        )
        rendered_definitions: tuple[str, ...] = ()
    else:
        definition_html_override = None
        rendered_definition_flag = ""
        rendered_definition_source = definition_source
        rendered_definitions = tuple(definitions)

    pronunciation = resolved_language_pack.normalize_pronunciation(
        target_bundle.pronunciation or seed.pronunciation or "",
        primary or term,
    )
    audio_pronunciation = target_bundle.pronunciation or ""
    if key_parts and key_parts.etymology and key_parts.sense:
        saved_reading = resolved_language_pack.normalize_pronunciation(
            key_parts.reading, primary or term,
        )
        supported_readings = {
            resolved_language_pack.normalize_pronunciation(
                option.value, primary or term,
            ).casefold()
            for option in target_bundle.pronunciation_options
        }
        supported_readings.add(pronunciation.casefold())
        if not saved_reading or saved_reading.casefold() not in supported_readings:
            raise DictionaryFamilyConflictError(
                "The saved reading is no longer supported by this dictionary group. "
                "Choose Senses in Rebuild to review its pronunciation."
            )
        pronunciation = audio_pronunciation = saved_reading
    source = target_bundle.source_url or resolved_language_pack.dictionary_source_url(
        matched_term,
        bool(entries),
    )

    existing_alt = resolved_template.field_value(
        state.fields,
        resolved_template.alt_forms_field,
    )
    existing_forms = split_alt_forms(existing_alt)
    alt_forms = merge_unique_forms(
        list(forms.alternates),
        resolved_language_pack.alternate_forms(
            primary or term, primary, secondary
        ),
    )
    if term != primary and term not in {secondary, ""}:
        escaped_term = html.escape(term)
        if escaped_term not in alt_forms:
            alt_forms = [escaped_term, *alt_forms]
    merged_forms = merge_unique_forms(
        existing_forms,
        [html.escape(alt_form) for alt_form in alt_forms],
    )
    alt_forms_field = join_alt_forms(merged_forms)
    usage_notes = resolved_language_pack.usage_notes(bundles, primary, term)

    image_fields = dict(resolved_template.image_fields)
    preserved_image = resolved_template.field_value(
        state.fields, image_fields.get("Back")
    )
    preserved_image_front = resolved_template.field_value(
        state.fields,
        image_fields.get("Front"),
    )
    example_terms = _unique_example_terms(
        primary,
        secondary,
        term,
        state_values.primary,
        state_values.secondary,
        split_alt_forms(existing_alt),
        merged_forms,
    )
    preserved_example = normalize_example_html(
        resolved_template.field_value(state.fields, resolved_template.example_field),
        example_terms,
    )
    preserved_example_flag = resolved_template.field_value(
        state.fields,
        resolved_template.example_flag_field,
    )
    preserved_example_source = resolved_template.field_value(
        state.fields,
        resolved_template.example_source_field,
    )
    preserved_example_translation = resolved_template.field_value(
        state.fields,
        resolved_template.example_translation_field,
    )

    word_audio_input = resolved_language_pack.generated_word_audio_input(
        primary=primary,
        term=term,
        pronunciation=audio_pronunciation,
    )
    word_audio_field, word_audio_path = runtime.synthesize_word_audio(
        term=word_audio_input.term_text,
        pronunciation=word_audio_input.pronunciation_hint,
        output_dir=str(media_dir),
        force_refresh=True,
    )
    sentence_audio_input = resolved_language_pack.generated_sentence_audio_input(
        example_html=preserved_example,
        primary=primary,
        term=term,
        pronunciation=audio_pronunciation,
    )
    sentence_audio_field, sentence_audio_path = runtime.synthesize_sentence_audio(
        sentence=sentence_audio_input.sentence_text,
        term=sentence_audio_input.term_text,
        pronunciation=sentence_audio_input.pronunciation_hint,
        output_dir=str(media_dir / "sentences"),
        force_refresh=True,
    )

    new_fields = render_rebuilt_fields(
        primary=primary,
        secondary=secondary,
        part_of_speech_label=target_bundle.part_of_speech_label,
        part_of_speech_key=target_bundle.part_of_speech_key,
        pronunciation=pronunciation,
        word_audio_field=word_audio_field,
        sentence_audio_field=sentence_audio_field,
        example_html=preserved_example,
        example_translation=preserved_example_translation,
        example_source=preserved_example_source,
        example_flag=preserved_example_flag,
        definitions=rendered_definitions,
        definition_source=rendered_definition_source,
        definition_flag=rendered_definition_flag,
        definition_html_override=definition_html_override,
        image_field=preserved_image,
        image_front_field=preserved_image_front,
        usage_notes=usage_notes,
        alt_forms_field=alt_forms_field,
        source=source,
        language_pack=resolved_language_pack,
        template=resolved_template,
    )
    if family_number and not is_strict_sense_key(state.note_key):
        new_fields[resolved_template.note_key_field] = replace_note_key_reading(
            state.note_key, pronunciation,
        )
    if is_strict_sense_key(state.note_key):
        if resolved_template.note_key_field:
            new_fields[resolved_template.note_key_field] = state.note_key
        new_fields = preserve_definition_fields(
            new_fields,
            state.fields,
            resolved_template,
        )
    return new_fields, word_audio_path, sentence_audio_path, tuple(alt_patches)


def _unique_example_terms(*groups: list[str] | tuple[str, ...] | str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for group in groups:
        values = [group] if isinstance(group, str) else list(group)
        for value in values:
            term = html.unescape(str(value)).strip()
            if not term or term in seen:
                continue
            seen.add(term)
            terms.append(term)
    return sorted(terms, key=len, reverse=True)

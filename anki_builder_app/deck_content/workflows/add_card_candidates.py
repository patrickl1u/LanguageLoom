"""Dictionary-to-note candidate construction for add-card workflows."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.definition_lookup import (
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.content.dictionaries.entries import (
    canonical_from_definitions,
    entry_is_redirectish,
    extract_canonical_from_defs,
)
from anki_builder_app.content.images import ImageMapRepository, build_image_field
from anki_builder_app.content.llm.sense_fallback.models import (
    LlmDefinitionTask,
    LlmExampleTask,
)
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.candidate_helpers import (
    TAG_HAS_ALT_FORMS,
    TAG_HAS_SENTENCE_AUDIO,
    build_tags,
    join_alt_forms,
    merge_unique_forms,
    parse_term_batch,
    prepare_media_assets,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    GeneratedNoteCandidate,
)
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    CardTemplateFieldData,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    LanguageExample,
    LanguagePack,
)

from .add_card_examples import AddCardExampleProvider
from .edit_definition import authoritative_custom_definition_senses
from .add_card_models import CandidateResult, DictionaryConfirmationRequired
from .add_card_sources import (
    LLM_GENERATED_FLAG,
    SOURCE_CEDICT,
    SOURCE_LLM,
    SOURCE_MISSING,
    SOURCE_WIKTIONARY,
)

EntryRow = dict[str, Any]


def alternate_forms_for_term(
    term: str,
    forms: DictionaryForms,
    language_pack: LanguagePack,
) -> list[str]:
    primary = forms.primary
    secondary = forms.secondary
    alt_forms = merge_unique_forms(
        list(forms.alternates),
        language_pack.alternate_forms(primary or term, primary, secondary),
    )
    if term != primary and term not in {secondary, ""}:
        if term not in alt_forms:
            alt_forms = [term] + alt_forms
    return alt_forms


def _redirect_state(entries: list[EntryRow]) -> tuple[bool, str | None]:
    all_redirects = bool(entries) and all(
        entry_is_redirectish(entry) for entry in entries
    )
    canonical_from_defs = None
    if entries and not all_redirects:
        canonical_from_defs = extract_canonical_from_defs(entries)
        if canonical_from_defs:
            all_redirects = True
    return all_redirects, canonical_from_defs


def redirect_patch(
    term: str,
    primary: str,
    entries: list[EntryRow],
    alt_forms: list[str],
    missing_entry_candidates: list[str],
) -> AltFormPatch | None:
    all_redirects, canonical_from_defs = _redirect_state(entries)
    if not entries:
        canonical_candidates = missing_entry_candidates
    elif not all_redirects:
        return None
    elif canonical_from_defs and canonical_from_defs != primary:
        canonical_candidates = [canonical_from_defs]
    elif primary and primary != term:
        canonical_candidates = [primary]
    else:
        canonical_candidates = alt_forms
    if not canonical_candidates:
        return None
    return AltFormPatch(
        term=term,
        canonical_candidates=tuple(canonical_candidates),
    )


def split_dictionary_bundles_and_patches(
    term: str,
    primary: str,
    bundles: list[DictionaryBundle],
) -> tuple[list[DictionaryBundle], list[AltFormPatch]]:
    real_bundles = []
    patches: list[AltFormPatch] = []
    for bundle in bundles:
        canonical = canonical_from_definitions(bundle.definitions)
        if canonical and canonical != primary:
            patches.append(
                AltFormPatch(
                    term=term,
                    canonical_candidates=(canonical,),
                )
            )
        else:
            real_bundles.append(bundle)
    return real_bundles, patches


def patches_when_no_real_bundles(
    term: str,
    primary: str,
    alt_forms: list[str],
    patches: list[AltFormPatch],
) -> list[AltFormPatch]:
    if patches:
        return patches
    canonical_candidates = [primary] if primary and primary != term else alt_forms
    return [
        AltFormPatch(
            term=term,
            canonical_candidates=tuple(canonical_candidates),
        )
    ]


def allow_seed_definitions(
    entries: list[EntryRow], bundles: list[DictionaryBundle]
) -> bool:
    return (
        not entries
        or (len(bundles) == 1 and not bundles[0].part_of_speech_key)
        or all(not bundle.definitions for bundle in bundles)
    )


def candidate_definition_data(
    bundle: DictionaryBundle,
    seed_definitions: tuple[str, ...],
    allow_seed: bool,
) -> tuple[list[str], str]:
    defs = list(bundle.definitions)
    if not defs and allow_seed and seed_definitions:
        return list(seed_definitions), SOURCE_CEDICT
    if defs:
        return defs, SOURCE_WIKTIONARY
    return [], SOURCE_MISSING


def _definition_plain(defs: list[str]) -> str:
    return " | ".join(
        f"{index}. {definition}" for index, definition in enumerate(defs, 1)
    )


def _example_data(
    primary: str,
    secondary: str,
    term: str,
    pos_label: str,
    definitions: tuple[str, ...],
    language_pack: LanguagePack,
    example_provider: AddCardExampleProvider,
) -> LanguageExample | None:
    return example_provider.find(
        term=term,
        primary=primary,
        secondary=secondary,
        pos_label=pos_label,
        definitions=definitions,
        language_pack=language_pack,
    )


def _apply_sense_fallback(
    term: str,
    primary: str,
    secondary: str,
    pos_label: str,
    pronunciation: str,
    defs: list[str],
    definition_source: str,
    example: LanguageExample | None,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
) -> tuple[list[str], str, LanguageExample | None]:
    if example is not None and example.text and defs:
        return defs, definition_source, example

    definition_plain = _definition_plain(defs)
    if not defs:
        definition_result = sense_fallback_provider.generate_definition(
            LlmDefinitionTask(
                term=term,
                primary=primary,
                secondary=secondary,
                part_of_speech=pos_label,
                pronunciation=pronunciation,
                current_definition=definition_plain,
                current_definition_source=definition_source,
                notes="Add-card fallback for missing dictionary definition.",
            )
        )
        if definition_result.status == "ok" and definition_result.definition:
            defs = [definition_result.definition]
            definition_plain = _definition_plain(defs)
            definition_source = SOURCE_LLM

    if (example is None or not example.text) and definition_plain:
        example_task = LlmExampleTask(
            term=term,
            primary=primary,
            secondary=secondary,
            part_of_speech=pos_label,
            sense_index=1,
            definition=definition_plain,
            pronunciation=pronunciation,
            current_example=example.text if example is not None else "",
            current_example_source=example.source if example is not None else "",
            notes="Add-card fallback for missing example.",
        )
        generation = sense_fallback_provider.generate_examples(example_task)
        if generation.status == "ok" and generation.candidates:
            judgement = sense_fallback_provider.judge_examples(example_task, generation)
            review_candidates = (
                judgement.review_candidates if judgement.status == "ok" else ()
            )
            if review_candidates:
                example = LanguageExample(
                    text=review_candidates[0].zh,
                    source=SOURCE_LLM,
                    flag=LLM_GENERATED_FLAG,
                )
    return defs, definition_source, example


def synthesize_candidate_word_audio(
    primary: str,
    term: str,
    pronunciation: str,
    *,
    language_pack: LanguagePack,
    audio_facade: AudioSynthesisFacade,
    media_dir: Path,
) -> tuple[str, Path | None]:
    audio_input = language_pack.generated_word_audio_input(
        primary=primary,
        term=term,
        pronunciation=pronunciation,
    )
    return audio_facade.synthesize_word(
        audio_input.term_text,
        audio_input.pronunciation_hint,
        output_dir=str(media_dir),
    )


def synthesize_candidate_sentence_audio(
    final_example: str,
    primary: str,
    term: str,
    pronunciation: str,
    *,
    language_pack: LanguagePack,
    audio_facade: AudioSynthesisFacade,
    media_dir: Path,
) -> tuple[str, Path | None]:
    audio_input = language_pack.generated_sentence_audio_input(
        example_html=final_example,
        primary=primary,
        term=term,
        pronunciation=pronunciation,
    )
    return audio_facade.synthesize_sentence(
        audio_input.sentence_text,
        audio_input.term_text,
        audio_input.pronunciation_hint,
        str(media_dir / "sentences"),
    )


def render_candidate_fields(
    primary: str,
    secondary: str,
    pos_label: str,
    pronunciation: str,
    audio_field: str,
    sentence_audio_field: str,
    final_example: str,
    example_translation: str,
    example_source: str,
    example_flag: str,
    defs: list[str],
    definition_source: str,
    definition_flag: str | None,
    image_field: str,
    usage_notes: str,
    alt_forms_field: str,
    source: str,
    *,
    image_front_field: str = "",
    pos_key: str = "",
    etymology_number: int = 0,
    language_pack: LanguagePack,
    card_template: CardTemplate,
) -> dict[str, str]:
    rendered_definition_flag = (
        (
            LLM_GENERATED_FLAG
            if definition_source.casefold().startswith(SOURCE_LLM)
            else ""
        )
        if definition_flag is None
        else definition_flag
    )
    fields = card_template.render_candidate_fields(
        CardTemplateFieldData(
            primary=primary,
            secondary=secondary,
            part_of_speech_label=pos_label,
            part_of_speech_key=pos_key,
            pronunciation=pronunciation,
            etymology_number=etymology_number,
            word_audio_field=audio_field,
            sentence_audio_field=sentence_audio_field,
            example_html=final_example,
            example_translation=example_translation,
            example_source=example_source,
            example_flag=example_flag,
            definitions=tuple(defs),
            definition_source=definition_source,
            definition_flag=rendered_definition_flag,
            language_notes_html=language_pack.character_breakdown(primary, secondary),
            image_field=image_field,
            image_front_field=image_front_field,
            notes=usage_notes,
            alt_forms=alt_forms_field,
            source=source,
        )
    )
    return fields


def build_candidate_tags(
    pos_label: str,
    user_id: int,
    guild_id: int | None,
    alt_forms: list[str],
    sentence_audio_field: str,
) -> list[str]:
    tags = build_tags(pos_label, user_id=user_id, guild_id=guild_id)
    if alt_forms:
        tags.append(TAG_HAS_ALT_FORMS)
    if sentence_audio_field:
        tags.append(TAG_HAS_SENTENCE_AUDIO)
    return tags


def _note_candidate_from_bundle(
    term: str,
    primary: str,
    secondary: str,
    matched_term: str,
    entries: list[EntryRow],
    bundle: DictionaryBundle,
    seed_definitions: tuple[str, ...],
    seed_pronunciation: str,
    allow_seed: bool,
    shared_fields: dict[str, Any],
    user_id: int,
    guild_id: int | None,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    audio_facade: AudioSynthesisFacade,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
    pronunciation_override: str = "",
    definition_override: DefinitionOverride | None = None,
) -> GeneratedNoteCandidate:
    pos_label = bundle.part_of_speech_label
    pos_key = bundle.part_of_speech_key
    pronunciation = language_pack.normalize_pronunciation(
        pronunciation_override or bundle.pronunciation or seed_pronunciation or "",
        primary or term,
    )
    defs, definition_source = candidate_definition_data(
        bundle, seed_definitions, allow_seed
    )
    normalized_override = (
        normalize_definition_override(definition_override)
        if definition_override is not None
        else None
    )
    if normalized_override is not None:
        defs = list(authoritative_custom_definition_senses(normalized_override))
        definition_source = normalized_override.source
    example_result = _example_data(
        primary,
        secondary,
        term,
        pos_label,
        tuple(defs),
        language_pack,
        example_provider=example_provider,
    )
    if (example_result is None or not example_result.text) and bundle.example_text:
        example_result = LanguageExample(
            text=bundle.example_text,
            source=SOURCE_WIKTIONARY,
            translation=bundle.example_translation,
        )
    defs, definition_source, example_result = _apply_sense_fallback(
        term,
        primary,
        secondary,
        pos_label,
        pronunciation,
        defs,
        definition_source,
        example_result,
        sense_fallback_provider=sense_fallback_provider,
    )
    example = example_result.text if example_result is not None else ""
    example_source = example_result.source if example_result is not None else ""
    example_flag = example_result.flag if example_result is not None else ""
    example_translation = (
        example_result.translation if example_result is not None else ""
    )
    final_example = (
        language_pack.format_example_html(example, primary, secondary)
        if example
        else ""
    )
    audio_field, audio_path = synthesize_candidate_word_audio(
        primary,
        term,
        pronunciation,
        language_pack=language_pack,
        audio_facade=audio_facade,
        media_dir=media_dir,
    )
    sentence_audio_field, sentence_audio_path = (
        synthesize_candidate_sentence_audio(
            final_example,
            primary,
            term,
            pronunciation,
            language_pack=language_pack,
            audio_facade=audio_facade,
            media_dir=media_dir,
        )
        if final_example
        else ("", None)
    )
    source = bundle.source_url or language_pack.dictionary_source_url(
        matched_term, bool(entries)
    )
    fields = render_candidate_fields(
        primary=primary,
        secondary=secondary,
        pos_label=pos_label,
        pronunciation=pronunciation,
        audio_field=audio_field,
        sentence_audio_field=sentence_audio_field,
        final_example=final_example,
        example_source=example_source,
        example_flag=example_flag,
        example_translation=example_translation,
        defs=defs,
        definition_source=definition_source,
        definition_flag=(
            normalized_override.definition_flag
            if normalized_override is not None
            else None
        ),
        image_field=shared_fields["image_field"],
        usage_notes=shared_fields["usage_notes"],
        alt_forms_field=shared_fields["alt_forms_field"],
        source=source,
        pos_key=pos_key,
        language_pack=language_pack,
        card_template=card_template,
        etymology_number=bundle.etymology_number,
    )
    note_key = card_template.candidate_note_key(fields)
    media = prepare_media_assets(
        str(audio_path) if audio_path else "",
        str(sentence_audio_path) if sentence_audio_path else "",
        str(shared_fields["image_path"]) if shared_fields["image_path"] else "",
    )
    tags = build_candidate_tags(
        pos_label, user_id, guild_id, shared_fields["alt_forms"], sentence_audio_field
    )
    return GeneratedNoteCandidate(
        term=term,
        note_key=note_key,
        fields=fields,
        tags=tags,
        media=media,
        display_label=primary or secondary or term,
        detail_label=pos_label,
        pronunciation=pronunciation,
        pronunciation_label=card_template.pronunciation_label,
    )


def build_candidates_from_bundles(
    term: str,
    primary: str,
    secondary: str,
    matched_term: str,
    entries: list[EntryRow],
    bundles: list[DictionaryBundle],
    seed_definitions: tuple[str, ...],
    seed_pronunciation: str,
    alt_forms: list[str],
    image_map: dict[str, str],
    user_id: int,
    guild_id: int | None,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    audio_facade: AudioSynthesisFacade,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
    bundle_definition_overrides: Mapping[int, DefinitionOverride],
    bundle_pronunciations: Mapping[int, str] | None = None,
    usage_notes_override: str | None = None,
) -> list[GeneratedNoteCandidate]:
    """Build note candidates from already-resolved dictionary bundles."""

    image_result = build_image_field(primary or term, image_map, media_dir)
    shared_fields = {
        "alt_forms": alt_forms,
        "alt_forms_field": join_alt_forms(alt_forms) if alt_forms else "",
        "usage_notes": (
            language_pack.usage_notes(bundles, primary, term)
            if usage_notes_override is None
            else usage_notes_override
        ),
        "image_field": image_result.field,
        "image_path": image_result.path,
    }
    allow_seed = allow_seed_definitions(entries, bundles)
    pronunciation_overrides = bundle_pronunciations or {}
    unknown_definition_overrides = set(bundle_definition_overrides) - set(
        range(len(bundles))
    )
    if unknown_definition_overrides:
        raise ValueError(
            "custom definition references unknown bundles: "
            f"{sorted(unknown_definition_overrides)}"
        )
    normalized_definition_overrides = {
        bundle_index: normalize_definition_override(override)
        for bundle_index, override in bundle_definition_overrides.items()
    }
    for override in normalized_definition_overrides.values():
        authoritative_custom_definition_senses(override)
    return [
        _note_candidate_from_bundle(
            term,
            primary,
            secondary,
            matched_term,
            entries,
            bundle,
            seed_definitions,
            seed_pronunciation,
            allow_seed,
            shared_fields,
            user_id,
            guild_id,
            language_pack=language_pack,
            card_template=card_template,
            audio_facade=audio_facade,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
            media_dir=media_dir,
            pronunciation_override=pronunciation_overrides.get(bundle_index, ""),
            definition_override=normalized_definition_overrides.get(bundle_index),
        )
        for bundle_index, bundle in enumerate(bundles)
    ]


def build_candidates_for_term(
    term: str,
    dictionary_lookup: DictionaryLookupResult,
    image_map: dict[str, str],
    user_id: int,
    guild_id: int | None,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    audio_facade: AudioSynthesisFacade,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
) -> list[CandidateResult]:
    match = dictionary_lookup.match
    entries = list(match.entries) if match else []
    matched_term = match.matched_term if match else term
    forms = language_pack.script_forms(
        term,
        entries,
        matched_term,
    )
    primary = forms.primary
    secondary = forms.secondary
    seed = language_pack.dictionary_seed(primary, secondary, term)
    alt_forms = alternate_forms_for_term(term, forms, language_pack)
    missing_entry_candidates = language_pack.missing_entry_redirect_candidates(
        term,
        primary,
        secondary,
        alt_forms,
    )
    redirect_candidate = redirect_patch(
        term,
        primary,
        entries,
        alt_forms,
        missing_entry_candidates,
    )
    if redirect_candidate:
        return [redirect_candidate]

    bundles = language_pack.dictionary_bundles(
        entries,
        term,
        primary,
        secondary,
        matched_term,
        seed,
    )
    bundles, patches = split_dictionary_bundles_and_patches(term, primary, bundles)
    if not bundles:
        return [
            patch
            for patch in patches_when_no_real_bundles(
                term, primary, alt_forms, patches
            )
        ]

    results: list[CandidateResult] = list(patches)

    results.extend(
        build_candidates_from_bundles(
            term,
            primary,
            secondary,
            matched_term,
            entries,
            bundles,
            seed.definitions,
            seed.pronunciation,
            alt_forms,
            image_map,
            user_id,
            guild_id,
            language_pack=language_pack,
            card_template=card_template,
            audio_facade=audio_facade,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
            media_dir=media_dir,
            bundle_definition_overrides={},
        )
    )
    return results


def build_candidates(
    raw_terms: str,
    user_id: int,
    guild_id: int | None,
    *,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    audio_facade: AudioSynthesisFacade,
    image_repository: ImageMapRepository,
    max_terms_per_command: int,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
) -> tuple[list[str], list[CandidateResult]]:
    parsed_terms = parse_term_batch(raw_terms, max_terms_per_command)

    lookups = [
        language_pack.dictionary_lookup(
            term,
            policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
        )
        for term in parsed_terms
    ]
    suggestions = tuple(
        (term, lookup.suggestion)
        for term, lookup in zip(parsed_terms, lookups, strict=True)
        if lookup.suggestion is not None
    )
    if suggestions:
        raise DictionaryConfirmationRequired(suggestions)

    image_map = image_repository.load()
    candidates: list[CandidateResult] = []
    for term, lookup in zip(parsed_terms, lookups, strict=True):
        candidates.extend(
            build_candidates_for_term(
                term,
                lookup,
                image_map=image_map,
                user_id=user_id,
                guild_id=guild_id,
                language_pack=language_pack,
                card_template=card_template,
                audio_facade=audio_facade,
                example_provider=example_provider,
                sense_fallback_provider=sense_fallback_provider,
                media_dir=media_dir,
            )
        )
    return parsed_terms, candidates

"""Session-aware preparation for add-card candidates."""

from __future__ import annotations

import html
from pathlib import Path

from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.candidate_helpers import (
    join_alt_forms,
    split_alt_forms,
)
from anki_builder_app.deck_content.models import AltFormPatch, GeneratedNoteCandidate
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.languages import DictionaryLookupPolicy, LanguagePack

from .add_card_candidates import build_candidates_for_term
from .add_card_examples import AddCardExampleProvider
from .add_card_models import CandidateResult
from .note_lookup import find_canonical_notes


def best_canonical_build_target(
    candidate: AltFormPatch,
    language_pack: LanguagePack,
) -> str:
    build_target = candidate.canonical_candidates[0]
    for canonical in candidate.canonical_candidates:
        seed = language_pack.dictionary_seed(
            canonical,
            language_pack.secondary_form(canonical),
            canonical,
        )
        if seed.definitions:
            return canonical
    return build_target


def _add_variant_to_candidate(
    candidate: GeneratedNoteCandidate,
    variant_form: str,
    card_template: CardTemplate,
) -> None:
    alt_forms_field = card_template.alt_forms_field
    if not alt_forms_field:
        return
    current_forms = split_alt_forms(
        card_template.field_value(candidate.fields, alt_forms_field)
    )
    if variant_form not in current_forms:
        current_forms.append(variant_form)
        candidate.fields[alt_forms_field] = join_alt_forms(current_forms)


def _build_missing_canonical_candidates(
    candidate: AltFormPatch,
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
    variant_form = html.escape(candidate.term)
    build_target = best_canonical_build_target(
        candidate,
        language_pack=language_pack,
    )
    lookup = language_pack.dictionary_lookup(
        build_target,
        policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
    )
    queued = build_candidates_for_term(
        build_target,
        lookup,
        image_map,
        user_id,
        guild_id,
        language_pack=language_pack,
        card_template=card_template,
        audio_facade=audio_facade,
        example_provider=example_provider,
        sense_fallback_provider=sense_fallback_provider,
        media_dir=media_dir,
    )
    for queued_candidate in queued:
        if isinstance(queued_candidate, GeneratedNoteCandidate):
            _add_variant_to_candidate(queued_candidate, variant_form, card_template)
    return queued


def prepare_candidate_results(
    candidates: list[CandidateResult],
    user_id: int,
    guild_id: int | None,
    *,
    repository_sessions: AnkiNoteRepositorySessionFactory,
    language_pack: LanguagePack,
    card_template: CardTemplate,
    audio_facade: AudioSynthesisFacade,
    image_repository: ImageMapRepository,
    example_provider: AddCardExampleProvider,
    sense_fallback_provider: SenseFallbackEnrichmentProvider,
    media_dir: Path,
) -> list[CandidateResult]:
    """Resolve redirect candidates without holding Anki during generation."""

    pending = list(candidates)
    prepared: list[CandidateResult] = []
    attempted_missing: set[tuple[str, tuple[str, ...]]] = set()
    image_map: dict[str, str] | None = None

    while pending:
        patches = [
            candidate for candidate in pending if isinstance(candidate, AltFormPatch)
        ]
        if not patches:
            prepared.extend(pending)
            break

        existing_patch_ids: set[int] = set()
        with repository_sessions.open() as repository:
            repository.ensure_ready()
            for patch_candidate in patches:
                _canonical, notes = find_canonical_notes(
                    patch_candidate.canonical_candidates,
                    repository=repository,
                    card_template=card_template,
                    language_pack=language_pack,
                )
                if notes:
                    existing_patch_ids.add(id(patch_candidate))

        next_pending: list[CandidateResult] = []
        for pending_candidate in pending:
            if isinstance(pending_candidate, GeneratedNoteCandidate):
                prepared.append(pending_candidate)
                continue
            if id(pending_candidate) in existing_patch_ids:
                prepared.append(pending_candidate)
                continue
            identity = (
                pending_candidate.term,
                pending_candidate.canonical_candidates,
            )
            if identity in attempted_missing:
                raise ValueError(
                    "dictionary redirect cycle while resolving "
                    f"{pending_candidate.term!r}"
                )
            attempted_missing.add(identity)
            if image_map is None:
                image_map = image_repository.load()
            next_pending.extend(
                _build_missing_canonical_candidates(
                    pending_candidate,
                    image_map,
                    user_id,
                    guild_id,
                    language_pack=language_pack,
                    card_template=card_template,
                    audio_facade=audio_facade,
                    example_provider=example_provider,
                    sense_fallback_provider=sense_fallback_provider,
                    media_dir=media_dir,
                )
            )
        pending = next_pending

    return prepared

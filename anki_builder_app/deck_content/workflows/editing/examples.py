"""Profile-scoped example candidate selection."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.content.corpora.example_retrieval import CorpusSourceOption
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EditExampleCandidate,
    EditExamplePicker,
    EditExamplePickerLoad,
    EditExampleProvider,
    EditExampleSourceResult,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.languages import LanguagePack

from .models import SentenceAudioPreview
from .note_query import EditNoteQueryService
from .sentence_audio import EditSentenceAudioService


@dataclass(frozen=True)
class EditExampleService:
    """Load, cache, and synthesize typed example candidates."""

    query: EditNoteQueryService
    sentence_audio: EditSentenceAudioService
    language_pack: LanguagePack
    example_provider: EditExampleProvider
    sense_fallback_provider: SenseFallbackEnrichmentProvider

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        return self.example_provider.source_options()

    def source_label(self, source_filter: str) -> str:
        return self.example_provider.source_label(source_filter)

    def create_picker(
        self,
        state: NoteEditState,
        source_filter: str = EXAMPLE_SOURCE_ALL,
    ) -> EditExamplePicker:
        candidates = self._fetch_candidates(state, source_filter)
        return EditExamplePicker(
            selected_source=source_filter,
            source_results=(
                EditExampleSourceResult(source_filter, candidates),
            ),
        )

    def load_picker_source(
        self,
        state: NoteEditState,
        picker: EditExamplePicker,
        source_filter: str,
    ) -> EditExamplePickerLoad:
        candidates = picker.cached_candidates(source_filter)
        cache_hit = candidates is not None
        if candidates is None:
            candidates = self._fetch_candidates(state, source_filter)
        return EditExamplePickerLoad(
            picker=picker.with_source(source_filter, candidates),
            cache_hit=cache_hit,
        )

    def create_sentence_audio_preview(
        self,
        state: NoteEditState,
        candidate: EditExampleCandidate,
    ) -> SentenceAudioPreview:
        return self.sentence_audio.create_preview(
            state,
            candidate.text,
            example_source=candidate.example_source,
            example_flag=candidate.example_flag,
            example_translation=candidate.translation,
        )

    def _fetch_candidates(
        self,
        state: NoteEditState,
        source_filter: str,
    ) -> tuple[EditExampleCandidate, ...]:
        template = self.query.card_template_for_state(state)
        values = self.query.template_values(state)
        example_terms = self.language_pack.example_lookup_terms(
            values.primary,
            values.secondary,
            values.primary,
        )
        return self.example_provider.fetch(
            primary=values.primary,
            secondary=values.secondary,
            part_of_speech=values.part_of_speech,
            pronunciation=values.pronunciation,
            definition=(
                state.fields.get(template.definition_field, "")
                if template.definition_field
                else ""
            ),
            definition_source=(
                state.fields.get(template.definition_source_field, "")
                if template.definition_source_field
                else ""
            ),
            source_filter=source_filter,
            example_terms=example_terms,
            language_pack=self.language_pack,
            sense_fallback_provider=self.sense_fallback_provider,
        )

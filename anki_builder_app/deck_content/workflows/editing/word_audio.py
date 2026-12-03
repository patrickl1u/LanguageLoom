"""Profile-scoped word-audio editing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.editing import AudioEditContext
from anki_builder_app.languages.chinese.spoken_text import validate_spoken_text
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationIdentity,
)
from anki_builder_app.languages import LanguagePack, WordAudioInput

from .media import discard_preview_audio, normalized_media_path, own_preview_audio
from .models import WordAudioPreview, WordAudioUnavailableError
from .note_mutation import EditNoteMutationService
from .note_query import EditNoteQueryService


@dataclass(frozen=True)
class EditWordAudioService:
    """Prepare, preview, save, and discard one note's word audio."""

    query: EditNoteQueryService
    mutations: EditNoteMutationService
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    media_dir: Path

    @property
    def edit_context(self) -> AudioEditContext:
        return self.audio_facade.edit_context

    def prepare_input(self, pronunciation_text: str) -> WordAudioInput:
        return self.language_pack.prepare_word_audio_input(pronunciation_text)

    def regenerate(
        self,
        state: NoteEditState,
        pronunciation_text: str = "",
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        """Regenerate and persist word audio without an interactive preview."""

        if self.edit_context.spoken_text and pronunciation_text.strip():
            raise ValueError("Edge audio edits require a spoken-text preview. Use the Discord audio editor.")
        template = self.query.card_template_for_state(state)
        values = self.query.template_values(state)
        prepared = self.prepare_input(
            pronunciation_text or values.pronunciation
        )
        sound_field, audio_path = self.audio_facade.synthesize_word(
            values.primary,
            prepared.tts_input,
            self.media_dir,
            True,
        )
        updates = dict(prepared.anki_field_updates)
        if template.word_audio_field:
            updates[template.word_audio_field] = sound_field
        return self.mutations.update_fields(
            state,
            updates,
            [audio_path] if audio_path else None,
            mutation_identity=mutation_identity, audio_origin="manual",
        )

    def create_preview(
        self,
        state: NoteEditState,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> WordAudioPreview:
        context.require_current(self.edit_context)
        pronunciation = pronunciation_text.strip()
        if not pronunciation:
            raise ValueError("pronunciation cannot be empty")
        if context.spoken_text:
            text = validate_spoken_text(pronunciation)
            prepared = WordAudioInput(
                display_pronunciation=text, tts_input=text, anki_field_updates={},
            )
            audio_field, audio_path = self.audio_facade.synthesize_word(
                text, output_dir=self.media_dir,
            )
        else:
            prepared = self.prepare_input(pronunciation)
            audio_field, audio_path = self.audio_facade.synthesize_raw(
                prepared.tts_input,
                self.media_dir,
            )
        if audio_path is None or not audio_path.exists():
            raise WordAudioUnavailableError("Synthesis produced no output.")
        candidate = normalized_media_path(audio_path)
        media_root = normalized_media_path(self.media_dir)
        if not candidate.is_relative_to(media_root):
            raise WordAudioUnavailableError(
                "Synthesis output is outside the configured media directory."
            )
        template = self.query.card_template_for_state(state)
        original_audio_field = (
            state.fields.get(template.word_audio_field, "")
            if template.word_audio_field
            else ""
        )
        return WordAudioPreview(
            pronunciation_input=pronunciation,
            display_pronunciation=prepared.display_pronunciation,
            tts_input=prepared.tts_input,
            anki_field_updates=tuple(prepared.anki_field_updates.items()),
            audio_field=audio_field,
            audio_path=own_preview_audio(audio_path, audio_field, self.media_dir),
            original_audio_field=original_audio_field,
            edit_context=context,
        )

    def save_preview(
        self,
        state: NoteEditState,
        preview: WordAudioPreview,
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        template = self.query.card_template_for_state(state)
        audio_field = template.require_field(
            template.word_audio_field,
            "saving word audio",
        )
        updates = dict(preview.anki_field_updates)
        updates[audio_field] = preview.audio_field
        result = self.mutations.update_fields(
            state,
            updates,
            [preview.audio_path],
            mutation_identity=mutation_identity, audio_origin="manual",
        )
        self.discard_preview(preview)
        return result

    def discard_preview(
        self,
        preview: WordAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        discard_preview_audio(
            preview.audio_path, self.media_dir, protected_paths=protected_paths,
        )

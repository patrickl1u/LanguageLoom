"""Profile-scoped example sentence and sentence-audio editing."""

from __future__ import annotations

from dataclasses import dataclass, replace
from anki_builder_app.audio.editing import AudioEditContext
from anki_builder_app.languages.chinese.spoken_text import validate_spoken_text
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.languages import LanguagePack

from .media import discard_preview_audio, normalized_media_path, own_preview_audio
from .models import (
    InvalidSentencePronunciationError,
    PreparedExampleSentenceAudio,
    SentenceAudioPreview,
    SentenceAudioUnavailableError,
)
from .note_mutation import EditNoteMutationService
from .note_query import EditNoteQueryService


@dataclass(frozen=True)
class EditSentenceAudioService:
    """Prepare, preview, save, and discard sentence audio."""

    query: EditNoteQueryService
    mutations: EditNoteMutationService
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    media_dir: Path

    def format_example_html(
        self,
        example_text: str,
        primary: str,
        secondary: str,
    ) -> str:
        return self.language_pack.format_example_html(
            example_text,
            primary,
            secondary,
        )

    def prepare_input(self, pronunciation_text: str) -> str:
        return self.language_pack.prepare_sentence_audio_input(pronunciation_text)

    @property
    def edit_context(self) -> AudioEditContext:
        return self.audio_facade.edit_context

    def regenerate(
        self,
        state: NoteEditState,
        sentence_text: str = "",
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        """Regenerate and persist sentence audio without an interactive preview."""

        if self.edit_context.spoken_text and sentence_text.strip():
            raise ValueError("Edge audio edits require a spoken-text preview. Use the Discord audio editor.")
        template = self.query.card_template_for_state(state)
        values = self.query.template_values(state)
        rendered = sentence_text.strip() or template.field_value(
            state.fields,
            template.example_field,
        )
        tts_input = self.prepare_input(self.strip_html_for_tts(rendered))
        sound_field, audio_path = self.audio_facade.synthesize_sentence(
            tts_input,
            values.primary,
            values.pronunciation,
            str(self.media_dir / "sentences"),
            True,
        )
        updates = (
            {template.sentence_audio_field: sound_field}
            if template.sentence_audio_field
            else {}
        )
        if updates:
            return self.mutations.update_fields(
                state,
                updates,
                [audio_path] if audio_path else None,
                mutation_identity=mutation_identity, audio_origin="manual",
            )
        return EditMutationResult(
            fields={},
            mutation=no_change_mutation(mutation_identity),
        )

    def prepare_example(
        self,
        state: NoteEditState,
        example_text: str,
    ) -> PreparedExampleSentenceAudio:
        values = self.query.template_values(state)
        example_html = self.format_example_html(
            example_text,
            values.primary,
            values.secondary,
        )
        audio_input = self.language_pack.generated_sentence_audio_input(
            example_html=example_html,
            primary=values.primary,
            term=values.secondary,
            pronunciation=values.pronunciation,
        )
        return PreparedExampleSentenceAudio(
            example_html=example_html,
            audio_input=audio_input,
        )

    def create_preview(
        self,
        state: NoteEditState,
        sentence_text: str,
        *,
        example_source: str,
        example_flag: str = "",
        example_translation: str = "",
    ) -> SentenceAudioPreview:
        text = sentence_text.strip()
        if not text:
            raise ValueError("example cannot be empty")
        prepared = self.prepare_example(state, text)
        audio_field, audio_path = self.audio_facade.synthesize_sentence(
            prepared.audio_input.sentence_text,
            prepared.audio_input.term_text,
            prepared.audio_input.pronunciation_hint,
            str(self.media_dir / "sentences"),
            False,
        )
        return self._preview(
            state,
            sentence_text=text,
            pronunciation_text=text,
            example_html=prepared.example_html,
            example_source=example_source,
            example_flag=example_flag,
            example_translation=example_translation,
            audio_field=audio_field,
            audio_path=audio_path,
        )

    def replace_text(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        sentence_text: str,
    ) -> SentenceAudioPreview:
        text = sentence_text.strip()
        if not text:
            raise ValueError("example cannot be empty")
        prepared = self.prepare_example(state, text)
        audio_field, audio_path = self.audio_facade.synthesize_sentence(
            prepared.audio_input.sentence_text,
            prepared.audio_input.term_text,
            prepared.audio_input.pronunciation_hint,
            str(self.media_dir / "sentences"),
            False,
        )
        return self._preview(
            state,
            sentence_text=text,
            pronunciation_text=text,
            example_html=prepared.example_html,
            example_source=preview.example_source,
            example_flag=preview.example_flag,
            example_translation=preview.example_translation,
            audio_field=audio_field,
            audio_path=audio_path,
            original_audio_field=preview.original_audio_field,
        )

    def replace_pronunciation(
        self,
        preview: SentenceAudioPreview,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> SentenceAudioPreview:
        context.require_current(self.edit_context)
        if context.spoken_text:
            text = validate_spoken_text(pronunciation_text)
            audio_field, audio_path = self.audio_facade.synthesize_sentence(
                text, "", "", str(self.media_dir / "sentences"),
            )
            if audio_path is None or not audio_path.exists():
                raise SentenceAudioUnavailableError("Synthesis produced no output.")
            if not normalized_media_path(audio_path).is_relative_to(
                normalized_media_path(self.media_dir / "sentences")
            ):
                raise SentenceAudioUnavailableError("Synthesis output is outside the sentence media directory.")
            return replace(
                preview, pronunciation_text=text, audio_field=audio_field,
                audio_path=own_preview_audio(audio_path, audio_field, self.media_dir / "sentences"),
                custom_audio=True, edit_context=context,
            )
        pronunciation = pronunciation_text.strip()
        tts_input = self.prepare_input(pronunciation)
        if not tts_input:
            raise InvalidSentencePronunciationError(
                "Pronunciation input must contain Chinese characters and/or "
                "tone-number pinyin like `li3 ji5`; sentence overrides may also "
                "use IndexTTS tags like `|en:CO2|`."
            )
        audio_field, audio_path = self.audio_facade.synthesize_raw(
            tts_input,
            self.media_dir / "sentences",
        )
        return self._preview(
            None,
            sentence_text=preview.sentence_text,
            pronunciation_text=pronunciation,
            example_html=preview.example_html,
            example_source=preview.example_source,
            example_flag=preview.example_flag,
            example_translation=preview.example_translation,
            audio_field=audio_field,
            audio_path=audio_path,
            original_audio_field=preview.original_audio_field, custom_audio=True,
        )

    def save_preview(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        *,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        template = self.query.card_template_for_state(state)
        updates = {
            template.require_field(
                template.example_field,
                "saving example text",
            ): preview.example_html,
            template.require_field(
                template.sentence_audio_field,
                "saving sentence audio",
            ): preview.audio_field,
        }
        if template.example_source_field:
            updates[template.example_source_field] = preview.example_source
        if template.example_flag_field:
            updates[template.example_flag_field] = preview.example_flag
        if template.example_translation_field:
            updates[template.example_translation_field] = preview.example_translation
        result = self.mutations.update_fields(
            state,
            updates,
            [preview.audio_path],
            mutation_identity=mutation_identity,
            audio_origin="manual" if preview.custom_audio else "generated",
        )
        self.discard_preview(preview)
        return result

    def discard_preview(
        self,
        preview: SentenceAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        discard_preview_audio(
            preview.audio_path, self.media_dir / "sentences", protected_paths=protected_paths,
        )

    def strip_html_for_tts(self, text: str) -> str:
        return self.audio_facade.strip_html_for_tts(text)

    def _preview(
        self,
        state: NoteEditState | None,
        *,
        sentence_text: str,
        pronunciation_text: str,
        example_html: str,
        example_source: str,
        example_flag: str,
        example_translation: str,
        audio_field: str,
        audio_path: Path | None,
        original_audio_field: str | None = None,
        custom_audio: bool = False,
    ) -> SentenceAudioPreview:
        if audio_path is None or not audio_path.exists():
            raise SentenceAudioUnavailableError("Synthesis produced no output.")
        candidate = normalized_media_path(audio_path)
        sentence_media_dir = normalized_media_path(self.media_dir / "sentences")
        if not candidate.is_relative_to(sentence_media_dir):
            raise SentenceAudioUnavailableError(
                "Synthesis output is outside the sentence media directory."
            )
        if original_audio_field is None:
            if state is None:
                raise ValueError("state is required for a new sentence preview")
            template = self.query.card_template_for_state(state)
            original_audio_field = (
                state.fields.get(template.sentence_audio_field, "")
                if template.sentence_audio_field
                else ""
            )
        return SentenceAudioPreview(
            sentence_text=sentence_text,
            custom_audio=custom_audio,
            pronunciation_text=pronunciation_text,
            example_html=example_html,
            example_source=example_source,
            example_flag=example_flag,
            audio_field=audio_field,
            audio_path=own_preview_audio(audio_path, audio_field, sentence_media_dir),
            original_audio_field=original_audio_field,
            example_translation=example_translation,
            edit_context=self.edit_context,
        )

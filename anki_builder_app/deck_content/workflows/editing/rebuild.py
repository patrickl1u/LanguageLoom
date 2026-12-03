"""Profile-scoped rebuild preview and persistence."""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.deck_content.candidate_helpers import (
    TAG_HAS_ALT_FORMS,
    join_alt_forms,
    split_alt_forms,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    EditMutationResult,
    MutationIdentity,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import (
    RebuildPreview,
    preserve_definition_fields,
    rebuild_note_fields,
)
from anki_builder_app.languages import LanguagePack

from .media import delete_audio_file, normalized_media_path
from .note_mutation import EditNoteMutationService
from .note_query import EditNoteQueryService


@dataclass(frozen=True)
class EditRebuildService:
    """Generate and apply non-destructive note rebuild previews."""

    query: EditNoteQueryService
    mutations: EditNoteMutationService
    language_pack: LanguagePack
    audio_facade: AudioSynthesisFacade
    media_dir: Path

    def card_template_for_state(self, state: NoteEditState) -> CardTemplate:
        return self.query.card_template_for_state(state)

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        return self.query.find_notes_by_lookup_term(word)

    def synthesize_word_audio(
        self,
        term: str,
        pronunciation: str = "",
        output_dir: str | Path = "media",
        force_refresh: bool = False,
    ) -> tuple[str, Path | None]:
        return self.audio_facade.synthesize_word(
            term,
            pronunciation,
            output_dir,
            force_refresh,
        )

    def synthesize_sentence_audio(
        self,
        sentence: str,
        term: str,
        pronunciation: str,
        output_dir: str | Path,
        force_refresh: bool = False,
    ) -> tuple[str, Path | None]:
        return self.audio_facade.synthesize_sentence(
            sentence,
            term,
            pronunciation,
            str(output_dir),
            force_refresh,
        )

    def create_preview(self, state: NoteEditState) -> RebuildPreview:
        template = self.card_template_for_state(state)
        fields, word_audio_path, sentence_audio_path, alt_form_patches = (
            rebuild_note_fields(state, self)
        )
        preview = RebuildPreview(
            field_updates=tuple(fields.items()),
            word_audio_path=word_audio_path,
            sentence_audio_path=sentence_audio_path,
            original_word_audio_field=(
                template.field_value(state.fields, template.word_audio_field)
                if template.word_audio_field
                else ""
            ),
            original_sentence_audio_field=(
                template.field_value(
                    state.fields,
                    template.sentence_audio_field,
                )
                if template.sentence_audio_field
                else ""
            ),
            alt_form_patches=alt_form_patches,
        )
        try:
            self._validate_preview_media(preview)
        except ValueError:
            self.discard_preview(preview)
            raise
        return preview

    def save_preview(
        self,
        state: NoteEditState,
        preview: RebuildPreview,
        *,
        preserve_definition: bool = False,
        mutation_identity: MutationIdentity,
    ) -> EditMutationResult:
        template = self.card_template_for_state(state)
        self._validate_preview_media(preview)
        fields = preview.fields
        if preserve_definition:
            fields = preserve_definition_fields(fields, state.fields, template)
        try:
            started = self.mutations.update_fields(
                state,
                fields,
                list(preview.media_paths),
                sync=False,
                mutation_identity=mutation_identity,
            )
        except EditMutationRecoveryRequiredError as exc:
            raise EditRebuildRecoveryRequiredError(
                EditMutationResult(
                    fields=dict(fields),
                    mutation=exc.result.mutation,
                )
            ) from exc

        try:
            self._delete_replaced_audio_fields(
                preview.original_word_audio_field,
                preview.original_sentence_audio_field,
                protected_paths=preview.media_paths,
            )
            self._apply_alt_form_patches(
                preview,
                mutation_identity=mutation_identity,
            )
        except EditMutationRecoveryRequiredError as exc:
            raise EditRebuildRecoveryRequiredError(
                EditMutationResult(
                    fields=dict(fields),
                    mutation=exc.result.mutation,
                )
            ) from exc
        except Exception as exc:
            result = self.mutations.block(
                started.mutation,
                fields=dict(fields),
                cause=exc,
            )
            raise EditRebuildRecoveryRequiredError(result) from exc
        return EditMutationResult(
            fields=dict(fields),
            mutation=self.mutations.complete(started.mutation),
        )

    def discard_preview(
        self,
        preview: RebuildPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        protected = {
            normalized_media_path(path)
            for path in protected_paths
        }
        self._delete_preview_media_path(
            preview.word_audio_path,
            self.media_dir,
            protected,
        )
        self._delete_preview_media_path(
            preview.sentence_audio_path,
            self.media_dir / "sentences",
            protected,
        )

    def delete_replaced_note_audio(
        self,
        state: NoteEditState,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        template = self.card_template_for_state(state)
        self._delete_replaced_audio_fields(
            (
                template.field_value(state.fields, template.word_audio_field)
                if template.word_audio_field
                else ""
            ),
            (
                template.field_value(
                    state.fields,
                    template.sentence_audio_field,
                )
                if template.sentence_audio_field
                else ""
            ),
            protected_paths=protected_paths,
        )

    def _validate_preview_media(self, preview: RebuildPreview) -> None:
        for path, directory, label in (
            (preview.word_audio_path, self.media_dir, "word audio"),
            (
                preview.sentence_audio_path,
                self.media_dir / "sentences",
                "sentence audio",
            ),
        ):
            if path is None:
                continue
            candidate = normalized_media_path(path)
            root = normalized_media_path(directory)
            if not candidate.is_relative_to(root):
                raise ValueError(f"rebuild {label} is outside its media directory")
            if not candidate.is_file():
                raise ValueError(f"rebuild {label} file is unavailable")

    @staticmethod
    def _delete_preview_media_path(
        path: Path | None,
        directory: Path,
        protected_paths: set[Path],
    ) -> None:
        if path is None:
            return
        candidate = normalized_media_path(path)
        root = normalized_media_path(directory)
        if (
            not candidate.is_relative_to(root)
            or candidate in protected_paths
            or not candidate.exists()
        ):
            return
        try:
            candidate.unlink()
            print(f"  [rebuild] discarded preview media: {candidate.name}")
        except OSError as exc:
            print(f"  [rebuild] preview media cleanup failed {candidate}: {exc}")

    def _delete_replaced_audio_fields(
        self,
        word_audio_field: str,
        sentence_audio_field: str,
        *,
        protected_paths: tuple[Path, ...],
    ) -> None:
        protected = list(protected_paths)
        delete_audio_file(
            word_audio_field,
            [self.media_dir],
            protected_paths=protected,
        )
        delete_audio_file(
            sentence_audio_field,
            [self.media_dir / "sentences"],
            protected_paths=protected,
        )

    def _apply_alt_form_patches(
        self,
        preview: RebuildPreview,
        *,
        mutation_identity: MutationIdentity,
    ) -> None:
        for patch in preview.alt_form_patches:
            variant_form = html.escape(patch.term)
            for canonical in patch.canonical_candidates:
                canonical_notes = self.find_notes_by_lookup_term(canonical)
                if not canonical_notes:
                    continue
                for note in canonical_notes:
                    template = self.card_template_for_state(note)
                    alt_forms_field = template.alt_forms_field
                    if not alt_forms_field:
                        continue
                    current_forms = split_alt_forms(
                        template.field_value(note.fields, alt_forms_field)
                    )
                    if variant_form in current_forms:
                        continue
                    current_forms.append(variant_form)
                    self.mutations.update_fields(
                        note,
                        {alt_forms_field: join_alt_forms(current_forms)},
                        sync=False,
                        mutation_identity=mutation_identity,
                    )
                    self.mutations.add_tags(
                        note,
                        [TAG_HAS_ALT_FORMS],
                        sync=False,
                        mutation_identity=mutation_identity,
                    )
                    print(
                        "  [recreate] patched AltForms on "
                        f"{canonical} \u2190 {patch.term}"
                    )
                break


class EditRebuildRecoveryRequiredError(EditMutationRecoveryRequiredError):
    """A compound rebuild failed after its first Anki change committed."""

    def __init__(self, result: EditMutationResult) -> None:
        super().__init__(
            result,
            message=(
                "Card rebuild changes were saved before a later step failed. "
                "Synchronization recovery is pending or required. Do not retry "
                "this preview; ask an administrator to inspect the recorded "
                "mutation."
            ),
        )

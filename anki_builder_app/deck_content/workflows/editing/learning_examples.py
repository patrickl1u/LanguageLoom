"""Learning-source cache policy for the Chinese existing-card editor."""

from dataclasses import dataclass

from anki_builder_app.content.learning_corpora.models import SOURCE_BY_ID
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleCandidate, EditExamplePicker, EditExamplePickerLoad
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from .examples import EditExampleService


def cached_edit_source(
    picker: EditExamplePicker, source_filter: str,
) -> tuple[EditExampleCandidate, ...] | None:
    """Use exact learning-source results; All may contain only a partial pool."""
    if source_filter in SOURCE_BY_ID:
        return next((result.candidates for result in picker.source_results
                     if result.source_filter == source_filter), None)
    return picker.cached_candidates(source_filter)


@dataclass(frozen=True)
class LearningEditExampleService(EditExampleService):
    def load_picker_source(
        self, state: NoteEditState, picker: EditExamplePicker, source_filter: str,
    ) -> EditExamplePickerLoad:
        candidates = cached_edit_source(picker, source_filter)
        cache_hit = candidates is not None
        if candidates is None:
            candidates = self._fetch_candidates(state, source_filter)
        return EditExamplePickerLoad(picker.with_source(source_filter, candidates), cache_hit)

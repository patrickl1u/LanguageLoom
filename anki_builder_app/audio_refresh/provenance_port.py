"""Injected manual preservation guard and confirmed audio observation port."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from anki_builder_app.deck_content.mutation_results import MutationIdentity, MutationResult
from anki_builder_app.anki_runtime.models import AnkiOperationContext
from anki_builder_app.study_profiles.models import StudyProfile


class AudioProvenanceRecorder(Protocol):
    def prepare_manual_audio(
        self, *, profile: StudyProfile, operation: AnkiOperationContext,
        note_id: int, fields: Mapping[str, str], paths: Sequence[Path],
        mutation_identity: MutationIdentity,
    ) -> None: ...

    def record_updated_audio(
        self, *, profile: StudyProfile, operation: AnkiOperationContext,
        note_id: int, state_fields: Mapping[str, str],
        fields: Mapping[str, str], paths: Sequence[Path], mutation: MutationResult,
        origin: str,
    ) -> None: ...

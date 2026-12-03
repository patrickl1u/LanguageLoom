"""Shared assembly for editing-service boundary tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from anki_builder_app.audio.editing import AudioEditContext
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EditExampleCandidate,
)
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    WordAudioPreview,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator
from tests.helpers.repository_sessions import FixedRepositorySessions


@dataclass(frozen=True)
class _EditingServices:
    query: EditNoteQueryService
    mutations: EditNoteMutationService
    definitions: EditDefinitionService
    examples: EditExampleService
    rebuild: EditRebuildService
    sentence_audio: EditSentenceAudioService
    word_audio: EditWordAudioService


def _editing_services(
    *,
    repository: object | None = None,
    card_template: object | None = None,
    language_pack: object | None = None,
    audio_facade: object | None = None,
    example_provider: object | None = None,
    sense_fallback_provider: object | None = None,
    definition_lookup_provider: object | None = None,
    media_dir: Path = Path("media"),
) -> _EditingServices:
    template = card_template or Mock()
    if card_template is None:
        template.template_id = "template"
    note_repository = repository or Mock()
    pack = language_pack or Mock()
    audio = audio_facade or Mock()
    audio.edit_context = AudioEditContext("zh", None)
    query = EditNoteQueryService(
        repository_sessions=FixedRepositorySessions(note_repository),
        card_template=template,
        language_pack=pack,
    )
    mutations = EditNoteMutationService(
        repository=note_repository,
        sync_coordinator=ImmediateMutationSyncCoordinator(),
    )
    sentence_audio = EditSentenceAudioService(
        query=query,
        mutations=mutations,
        language_pack=pack,
        audio_facade=audio,
        media_dir=media_dir,
    )
    return _EditingServices(
        query=query,
        mutations=mutations,
        definitions=EditDefinitionService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            definition_lookup_provider=definition_lookup_provider or Mock(),
        ),
        examples=EditExampleService(
            query=query,
            sentence_audio=sentence_audio,
            language_pack=pack,
            example_provider=example_provider or Mock(),
            sense_fallback_provider=sense_fallback_provider or Mock(),
        ),
        rebuild=EditRebuildService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            audio_facade=audio,
            media_dir=media_dir,
        ),
        sentence_audio=sentence_audio,
        word_audio=EditWordAudioService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            audio_facade=audio,
            media_dir=media_dir,
        ),
    )


def _word_preview(audio_path: Path) -> WordAudioPreview:
    return WordAudioPreview(
        pronunciation_input="pin1",
        display_pronunciation="pin",
        tts_input="tts:pin1",
        anki_field_updates=(),
        audio_field=f"[sound:{audio_path.name}]",
        audio_path=audio_path,
        original_audio_field="",
    )


def _sentence_language_pack() -> Mock:
    language_pack = Mock()
    language_pack.format_example_html.return_value = "<b>sentence</b>"
    language_pack.generated_sentence_audio_input.return_value = SimpleNamespace(
        sentence_text="sentence",
        term_text="term",
        pronunciation_hint="pin",
    )
    return language_pack


def _state() -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=42,
        note_key="key",
        fields={
            "Traditional": "term",
            "Simplified": "term",
            "Pinyin": "pin",
            "POS": "Verb",
            "Definition": "definition",
            "DefinitionSource": "dictionary",
            "ExampleFrag": "old sentence",
            "ExampleSource": "corpus",
            "ExampleFlag": "GEN",
            "SentenceAudio": "[sound:old.mp3]",
            "Audio": "[sound:old-word.mp3]",
        },
        revision="revision-1",
        template_id=template.template_id,
    )


def _japanese_state() -> NoteEditState:
    template = JapaneseVocabTemplate()
    return NoteEditState(
        note_id=43,
        note_key="ja-key",
        fields={
            "Expression": "\u732b",
            "Kana": "\u306d\u3053",
            "POS": "Noun",
            "Definition": "cat",
            "DefinitionSource": "jmdict",
            "ExampleFrag": "old sentence",
            "ExampleTranslation": "old translation",
            "ExampleSource": "jmdict",
            "ExampleFlag": "",
            "SentenceAudio": "[sound:old.mp3]",
            "Audio": "[sound:old-word.mp3]",
        },
        revision="revision-ja",
        template_id=template.template_id,
    )


def _example_candidate(text: str, source_filter: str) -> EditExampleCandidate:
    return EditExampleCandidate(
        text=text,
        translation="example translation",
        source="source",
        source_filter=source_filter,
        example_source="corpus",
        example_flag="SRC",
    )

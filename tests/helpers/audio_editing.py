"""Real manual-audio workflows with deterministic external ports."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import ChineseAudioPipeline, ChineseTtsSettings
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.service import AudioService
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_mutation import EditNoteMutationService
from anki_builder_app.deck_content.workflows.editing.note_query import EditNoteQueryService
from anki_builder_app.deck_content.workflows.editing.sentence_audio import EditSentenceAudioService
from anki_builder_app.deck_content.workflows.editing.word_audio import EditWordAudioService
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.languages.registry import LanguageRegistry
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


def audio_editor(directory, preset, *, service=None):
    media = Path(directory)
    pack = ChineseLanguagePack(Mock(), Mock(), Mock(), Mock())
    repository = Mock()
    repository.update_note_fields_after_revision_check.return_value = "revision-2"
    index, edge = Mock(), Mock()

    def write_audio(text, path, **kwargs):
        path.write_bytes(f"{kwargs['voice']}:{text}".encode())

    edge.synthesize_to_mp3.side_effect = write_audio
    service = service or AudioService(LanguageRegistry({
        "zh": ChineseAudioAdapter(ChineseAudioPipeline(
            index, edge, ChineseTtsSettings(True, True, "fallback", None), AudioCache(),
        )),
    }))
    facade = AudioSynthesisFacade(service, "zh", preset=preset)
    query = EditNoteQueryService(Mock(), ChineseVocabTemplate(), pack)
    mutation = EditNoteMutationService(repository, ImmediateMutationSyncCoordinator())
    state = NoteEditState(
        note_id=42, note_key="test", revision="revision-1",
        fields={
            "Traditional": "行", "Simplified": "行", "Pinyin": "háng",
            "Audio": "", "ExampleFrag": "這一行很長。", "SentenceAudio": "",
            "ExampleTranslation": "This line is long.",
        },
    )
    return SimpleNamespace(
        word=EditWordAudioService(query, mutation, pack, facade, media),
        sentence=EditSentenceAudioService(query, mutation, pack, facade, media),
        facade=facade, service=service, state=state, repository=repository, index=index, edge=edge,
    )

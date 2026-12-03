"""Shared edit card views; deterministic external-port fakes."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions

from anki_builder_app.study_profiles.models import StudyProfile

from tests.helpers.discord_display import ChineseDisplayFormatter
from anki_builder_app.audio.editing import AudioEditContext
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.deck_content.templates import CardTemplate, ChineseVocabTemplate
from anki_builder_app.deck_content.models import GeneratedNoteCandidate
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.note_state import (
    NoteEditState,
    format_edit_card,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.content.corpora.example_retrieval import CorpusSourceOption
from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionarySeed,
    PreparedSentenceAudioInput as GeneratedSentenceAudioInput,
    GeneratedWordAudioInput,
    LanguagePack,
    PronunciationOption,
    WordAudioInput,
)
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.examples import EditExampleService
from anki_builder_app.deck_content.workflows.editing.media import delete_audio_file
from anki_builder_app.deck_content.workflows.editing.models import (
    InvalidSentencePronunciationError,
    PreparedExampleSentenceAudio,
    SentenceAudioPreview,
    SentenceAudioUnavailableError,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import EditRebuildService
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation import (
    DefaultRebuildSplitNavigator,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    definition_update_fields,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EXAMPLE_SOURCE_LLM,
    EditExampleCandidate,
    EditExamplePicker,
    EditExamplePickerLoad,
    EditExampleSourceResult,
)
from anki_builder_app.content.corpora.indexed_examples import EXAMPLE_SOURCE_GENERAL
from anki_builder_app.deck_content.workflows.rebuild import (
    RebuildPreview,
    preserve_definition_fields,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    SelectiveSenseOption,
    selective_option_note_keys,
)
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.discord_callbacks import (
    FakeDiscordMessage,
    InlineWorkExecutor,
)
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor


TRAD_WUSHI = "\u52d9\u5be6"


SIMP_WUSHI = "\u52a1\u5b9e"


class FakeLanguagePack(LanguagePack):
    """Minimal language pack fake for edit runtime tests."""

    pack_id = "fake"

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        return DictionaryLookupResult(requested_term=term)

    def format_example_html(
        self, example_text: str, primary: str, secondary: str
    ) -> str:
        return f"fake:{example_text}:{primary}:{secondary}"

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        return WordAudioInput(
            display_pronunciation=f"display:{pronunciation_text}",
            tts_input=f"tts:{pronunciation_text}",
            anki_field_updates={"Pinyin": f"display:{pronunciation_text}"},
        )

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        return f"sentence:{pronunciation_text}"

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        return GeneratedWordAudioInput(
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedSentenceAudioInput:
        return GeneratedSentenceAudioInput(
            sentence_text=f"generated:{example_html}",
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [f"terms:{term}:{primary}:{secondary}"]

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        return pronunciation

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(),
            pronunciation="",
            part_of_speech_label=part_of_speech_label,
        )

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        return [
            DictionaryBundle(
                part_of_speech_key="",
                part_of_speech_label=seed.part_of_speech_label,
                definitions=seed.definitions,
                example_text="",
                pronunciation=self.normalize_pronunciation(
                    seed.pronunciation or "",
                    primary or term,
                ),
                source_url="",
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        return f"source:{matched_term}" if has_entries else ""

    def usage_notes(
        self, bundles: list[DictionaryBundle], primary: str, term: str
    ) -> str:
        return ""


@dataclass(frozen=True)
class _EditingServices:
    query: EditNoteQueryService
    mutations: EditNoteMutationService
    definitions: EditDefinitionService
    examples: EditExampleService
    rebuild: EditRebuildService
    sentence_audio: EditSentenceAudioService
    word_audio: EditWordAudioService
    language_pack: LanguagePack


def _edit_callback_scope(
    runtime: object,
    sessions: EditSessionService | None = None,
) -> DiscordEditCallbackScope:
    return DiscordEditCallbackScope(
        container=_SingleRuntimeContainer(runtime, sessions),
        context=DiscordRequestContext(
            user_id=123,
            guild_id=456,
            channel_id=789,
        ),
    )




class _SingleRuntimeContainer:
    def __init__(
        self,
        runtime: object,
        sessions: EditSessionService | None,
    ) -> None:
        self.runtime = runtime
        self.image_uploads = ImageUploadSessions()
        if sessions is None:
            session_services = build_edit_session_services()
            sessions = session_services.core
        self.sessions = sessions
        self.word_sessions = WordAudioSessionService(sessions.store)
        self.sentence_sessions = SentenceAudioSessionService(sessions.store)
        self.example_sessions = ExamplePickerSessionService(sessions.store)
        self.rebuild_sessions = RebuildSessionService(sessions.store)

    def __call__(self, context):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, dependency: type) -> object:
        if dependency is ImageUploadSessions:
            return self.image_uploads
        if dependency is StudyProfile:
            return StudyProfile("profile-test", "Test", "primary", "Test", "Test")
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency in {MutationExecutor, ProviderExecutor, LookupExecutor}:
            return InlineWorkExecutor()
        if dependency is AutoSplitExposurePolicy:
            return AutoSplitExposurePolicy(
                SenseAutoSplitConfig(False, frozenset(), "", None),
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            )
        if dependency is EditSessionService:
            return self.sessions
        if dependency is WordAudioSessionService:
            return self.word_sessions
        if dependency is SentenceAudioSessionService:
            return self.sentence_sessions
        if dependency is ExamplePickerSessionService:
            return self.example_sessions
        if dependency is RebuildSessionService:
            return self.rebuild_sessions
        if isinstance(self.runtime, _EditingServices):
            services = {
                EditNoteQueryService: self.runtime.query,
                EditNoteMutationService: self.runtime.mutations,
                EditWordAudioService: self.runtime.word_audio,
                EditSentenceAudioService: self.runtime.sentence_audio,
                EditRebuildService: self.runtime.rebuild,
                EditExampleService: self.runtime.examples,
                EditDefinitionService: self.runtime.definitions,
            }
            if dependency in services:
                return services[dependency]
        if dependency is EditNoteQueryService:
            return self.runtime
        if dependency is EditNoteMutationService:
            return _MutationServiceFake(self.runtime)
        if dependency is EditWordAudioService:
            return _WordAudioServiceFake(self.runtime)
        if dependency is EditSentenceAudioService:
            return _SentenceAudioServiceFake(self.runtime)
        if dependency is EditRebuildService:
            return _RebuildServiceFake(self.runtime)
        if dependency is EditExampleService:
            return _ExampleServiceFake(self.runtime)
        if dependency is EditDefinitionService:
            return _DefinitionServiceFake(self.runtime)
        if dependency.__name__ in {
            "SelectiveSensePreviewWorkflow",
            "SelectiveSenseExampleWorkflow",
            "ManualExampleLookup",
            "SenseSplitCardWorkflow",
        }:
            return _SelectiveSenseWorkflowFake(self.runtime)
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class _MutationServiceFake:
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def update_image_field(self, *args, **kwargs):
        identity = kwargs.pop("mutation_identity")
        field_name = args[1]
        field_html = self.runtime.update_image_field(*args, **kwargs)
        return _edit_result({field_name: field_html}, identity)


class _WordAudioServiceFake:
    edit_context = AudioEditContext("zh", None)
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def create_preview(self, *args, **kwargs):
        kwargs.pop("context").require_current(self.edit_context)
        return self.runtime.create_word_audio_preview(*args, **kwargs)

    def save_preview(self, *args, **kwargs):
        identity = kwargs.pop("mutation_identity")
        return _edit_result(
            self.runtime.save_word_audio_preview(*args, **kwargs),
            identity,
        )

    def discard_preview(self, *args, **kwargs):
        return self.runtime.discard_word_audio_preview(*args, **kwargs)


class _SentenceAudioServiceFake:
    edit_context = AudioEditContext("zh", None)
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def create_preview(self, *args, **kwargs):
        return self.runtime.create_sentence_audio_preview(*args, **kwargs)

    def replace_text(self, *args, **kwargs):
        return self.runtime.replace_sentence_preview_text(*args, **kwargs)

    def replace_pronunciation(self, *args, **kwargs):
        kwargs.pop("context").require_current(self.edit_context)
        return self.runtime.replace_sentence_preview_pronunciation(*args, **kwargs)

    def save_preview(self, *args, **kwargs):
        identity = kwargs.pop("mutation_identity")
        return _edit_result(
            self.runtime.save_sentence_audio_preview(*args, **kwargs),
            identity,
        )

    def discard_preview(self, *args, **kwargs):
        return self.runtime.discard_sentence_audio_preview(*args, **kwargs)

    def strip_html_for_tts(self, text: str) -> str:
        return self.runtime.strip_html_for_tts(text)


class _RebuildServiceFake:
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def create_preview(self, *args, **kwargs):
        return self.runtime.create_rebuild_preview(*args, **kwargs)

    def save_preview(self, *args, **kwargs):
        identity = kwargs.pop("mutation_identity")
        return _edit_result(
            self.runtime.save_rebuild_preview(*args, **kwargs),
            identity,
        )

    def discard_preview(self, *args, **kwargs):
        return self.runtime.discard_rebuild_preview(*args, **kwargs)

    def delete_replaced_note_audio(self, *args, **kwargs):
        return self.runtime.delete_replaced_note_audio(*args, **kwargs)


class _ExampleServiceFake:
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def source_options(self):
        return self.runtime.example_source_options()

    def source_label(self, source_filter: str) -> str:
        return self.runtime.example_source_label(source_filter)

    def create_picker(self, *args, **kwargs):
        return self.runtime.create_example_picker(*args, **kwargs)

    def load_picker_source(self, *args, **kwargs):
        return self.runtime.load_example_picker_source(*args, **kwargs)

    def create_sentence_audio_preview(self, *args, **kwargs):
        return self.runtime.create_candidate_sentence_audio_preview(*args, **kwargs)


class _DefinitionServiceFake:
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def lookup(self, *args, **kwargs):
        return self.runtime.lookup_definition(*args, **kwargs)

    def save(self, *args, **kwargs):
        identity = kwargs.pop("mutation_identity")
        return _edit_result(
            self.runtime.save_definition_update(*args, **kwargs),
            identity,
        )


def _edit_result(
    fields: dict[str, str],
    identity: MutationIdentity,
) -> EditMutationResult:
    return EditMutationResult(
        fields=dict(fields),
        mutation=no_change_mutation(identity),
    )


class _SelectiveSenseWorkflowFake:
    def __init__(self, runtime: object) -> None:
        self.runtime = runtime

    def build_rebuild_preview(self, state: NoteEditState):
        method = getattr(self.runtime, "build_rebuild_split_preview", None)
        if method is None:
            return SimpleNamespace(options=(), disabled_reason="")
        return method(state)

    def schedule_summary_for_state(self, state: NoteEditState):
        return self.runtime.schedule_summary_for_state(state)

    def fetch_examples(self, preview, selected_option_ids):
        return self.runtime.fetch_split_examples(preview, selected_option_ids)

    def generate_llm_examples(self, preview, option_id, *, pronunciation):
        return self.runtime.generate_split_llm_examples(
            preview,
            option_id,
            pronunciation=pronunciation,
        )

    def migrate_unsplit_rebuild_selection(self, *args, **kwargs):
        return self.runtime.migrate_unsplit_rebuild_selection(*args, **kwargs)


class _RuntimeTemplateMixin:
    card_template: CardTemplate = ChineseVocabTemplate()

    def card_template_for_state(self, state: NoteEditState) -> CardTemplate:
        return self.card_template

    def template_values(self, state: NoteEditState):
        return state.template_values(self.card_template)

    def format_edit_card(self, state: NoteEditState) -> str:
        return format_edit_card(state, self.card_template)


class FakeUiRuntime(_RuntimeTemplateMixin):
    """Runtime fake matching the methods used by edit-card Discord views."""

    def __init__(
        self,
        media_dir: Path,
        *,
        examples: tuple[EditExampleCandidate, ...] | None = None,
    ) -> None:
        self.card_template = ChineseVocabTemplate()
        self.language_pack = FakeLanguagePack()
        self.media_dir = media_dir
        (self.media_dir / "sentences").mkdir(parents=True, exist_ok=True)
        self.examples = (
            examples
            if examples is not None
            else (
                _example_candidate(
                    "runtime example",
                    source="runtime",
                    source_filter=EXAMPLE_SOURCE_GENERAL,
                    example_source="corpus",
                    example_flag="GEN",
                ),
            )
        )
        self.update_calls: list[dict[str, object]] = []
        self.audio_calls: list[dict[str, object]] = []
        self.fetch_calls: list[dict[str, object]] = []
        self.find_calls: list[str] = []
        self.tag_calls: list[tuple[int, tuple[str, ...]]] = []
        self.sync_calls = 0
        self.lookup_definition_result = DefinitionLookupResult(status="disabled")
        self.lookup_definition_calls: list[NoteEditState] = []
        self.siblings: list[NoteEditState] = []
        self.lookup_notes: dict[str, list[NoteEditState]] = {}
        self.raise_update: Exception | None = None
        self.raise_raw_audio: Exception | None = None
        self.raise_sentence_audio: Exception | None = None
        self.raise_example_fetch: Exception | None = None
        self.raise_rebuild_creation: Exception | None = None
        self.raw_audio_returns_none = False
        self.sentence_audio_returns_none = False
        self.next_rebuild_preview: RebuildPreview | None = None
        self.rebuild_creation_calls: list[NoteEditState] = []
        self.rebuild_save_calls: list[dict[str, object]] = []
        self.rebuild_discard_calls: list[RebuildPreview] = []
        self.replaced_audio_calls: list[dict[str, object]] = []

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}:{state.fields.get('Traditional', '')}"

    def format_example_html(
        self, example_text: str, primary: str, secondary: str
    ) -> str:
        return f"<b>{example_text}</b> for {primary}/{secondary}"

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        return WordAudioInput(
            display_pronunciation=f"display:{pronunciation_text}",
            tts_input=f"tts:{pronunciation_text}",
            anki_field_updates={"Pinyin": f"display:{pronunciation_text}"},
        )

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        return "" if pronunciation_text == "empty" else f"sentence:{pronunciation_text}"

    def prepare_example_sentence_audio(
        self,
        state: NoteEditState,
        example_text: str,
    ) -> PreparedExampleSentenceAudio:
        values = self.template_values(state)
        example_html = self.format_example_html(
            example_text, values.primary, values.secondary
        )
        audio_input = self.language_pack.generated_sentence_audio_input(
            example_html=example_html,
            primary=values.primary,
            term=values.secondary,
            pronunciation=values.pronunciation,
        )
        return PreparedExampleSentenceAudio(
            example_html=example_html, audio_input=audio_input
        )

    def create_sentence_audio_preview(
        self,
        state: NoteEditState,
        sentence_text: str,
        *,
        example_source: str,
        example_flag: str = "",
    ) -> SentenceAudioPreview:
        text = sentence_text.strip()
        prepared = self.prepare_example_sentence_audio(state, text)
        audio_input = prepared.audio_input
        audio_field, audio_path = self.synthesize_sentence_audio(
            audio_input.sentence_text,
            audio_input.term_text,
            audio_input.pronunciation_hint,
            self.media_dir / "sentences",
        )
        return self._sentence_preview(
            state,
            text,
            text,
            prepared.example_html,
            example_source,
            example_flag,
            audio_field,
            audio_path,
        )

    def replace_sentence_preview_text(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        sentence_text: str,
    ) -> SentenceAudioPreview:
        text = sentence_text.strip()
        prepared = self.prepare_example_sentence_audio(state, text)
        audio_input = prepared.audio_input
        audio_field, audio_path = self.synthesize_sentence_audio(
            audio_input.sentence_text,
            audio_input.term_text,
            audio_input.pronunciation_hint,
            self.media_dir / "sentences",
        )
        return self._sentence_preview(
            state,
            text,
            text,
            prepared.example_html,
            preview.example_source,
            preview.example_flag,
            audio_field,
            audio_path,
            original_audio_field=preview.original_audio_field,
        )

    def replace_sentence_preview_pronunciation(
        self,
        preview: SentenceAudioPreview,
        pronunciation_text: str,
    ) -> SentenceAudioPreview:
        tts_input = self.prepare_sentence_audio_input(pronunciation_text)
        if not tts_input:
            raise InvalidSentencePronunciationError(
                "Pronunciation input must contain Chinese characters and/or tone-number pinyin"
            )
        audio_field, audio_path = self.synthesize_raw_audio(
            tts_input,
            self.media_dir / "sentences",
        )
        return self._sentence_preview(
            None,
            preview.sentence_text,
            pronunciation_text.strip(),
            preview.example_html,
            preview.example_source,
            preview.example_flag,
            audio_field,
            audio_path,
            original_audio_field=preview.original_audio_field,
        )

    def save_sentence_audio_preview(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
    ) -> dict[str, str]:
        template = self.card_template_for_state(state)
        updates = {
            template.require_field(
                template.example_field, "saving example text"
            ): preview.example_html,
            template.require_field(
                template.sentence_audio_field, "saving sentence audio"
            ): preview.audio_field,
        }
        if template.example_source_field:
            updates[template.example_source_field] = preview.example_source
        if template.example_flag_field:
            updates[template.example_flag_field] = preview.example_flag
        self.update_fields(state.note_id, updates, [preview.audio_path])
        delete_audio_file(
            preview.original_audio_field,
            [self.media_dir / "sentences"],
            protected_paths=[preview.audio_path],
        )
        state.fields.update(updates)
        return updates

    def save_definition_update(
        self,
        state: NoteEditState,
        override: DefinitionOverride,
    ) -> dict[str, str]:
        fields = definition_update_fields(
            self.card_template_for_state(state),
            override,
        )
        self.update_fields(state.note_id, fields)
        state.fields.update(fields)
        return fields

    def discard_sentence_audio_preview(
        self,
        preview: SentenceAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        if preview.audio_path.resolve() in {path.resolve() for path in protected_paths}:
            return
        if preview.audio_path.exists():
            preview.audio_path.unlink()

    def create_rebuild_preview(self, state: NoteEditState) -> RebuildPreview:
        if self.raise_rebuild_creation is not None:
            raise self.raise_rebuild_creation
        self.rebuild_creation_calls.append(state)
        if self.next_rebuild_preview is not None:
            return self.next_rebuild_preview
        template = self.card_template_for_state(state)
        return RebuildPreview(
            field_updates=tuple(state.fields.items()),
            word_audio_path=None,
            sentence_audio_path=None,
            original_word_audio_field=(
                state.fields.get(template.word_audio_field, "")
                if template.word_audio_field
                else ""
            ),
            original_sentence_audio_field=(
                state.fields.get(template.sentence_audio_field, "")
                if template.sentence_audio_field
                else ""
            ),
            alt_form_patches=(),
        )

    def save_rebuild_preview(
        self,
        state: NoteEditState,
        preview: RebuildPreview,
        *,
        preserve_definition: bool = False,
    ) -> dict[str, str]:
        if self.raise_update:
            raise self.raise_update
        template = self.card_template_for_state(state)
        fields = preview.fields
        if preserve_definition:
            fields = preserve_definition_fields(fields, state.fields, template)
        self.rebuild_save_calls.append(
            {
                "state": state,
                "preview": preview,
                "preserve_definition": preserve_definition,
            }
        )
        self.update_fields(state.note_id, fields, list(preview.media_paths))
        state.fields.update(fields)
        return fields

    def discard_rebuild_preview(
        self,
        preview: RebuildPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self.rebuild_discard_calls.append(preview)
        protected = {path.resolve() for path in protected_paths}
        for path in preview.media_paths:
            if path.resolve() not in protected and path.exists():
                path.unlink()

    def delete_replaced_note_audio(
        self,
        state: NoteEditState,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self.replaced_audio_calls.append(
            {"state": state, "protected_paths": protected_paths}
        )
        template = self.card_template_for_state(state)
        delete_audio_file(
            state.fields.get(template.word_audio_field or "", ""),
            [self.media_dir],
            protected_paths=list(protected_paths),
        )
        delete_audio_file(
            state.fields.get(template.sentence_audio_field or "", ""),
            [self.media_dir / "sentences"],
            protected_paths=list(protected_paths),
        )

    def _sentence_preview(
        self,
        state: NoteEditState | None,
        sentence_text: str,
        pronunciation_text: str,
        example_html: str,
        example_source: str,
        example_flag: str,
        audio_field: str,
        audio_path: Path | None,
        *,
        original_audio_field: str | None = None,
    ) -> SentenceAudioPreview:
        if audio_path is None or not audio_path.exists():
            raise SentenceAudioUnavailableError("Synthesis produced no output.")
        if original_audio_field is None:
            assert state is not None
            template = self.card_template_for_state(state)
            original_audio_field = state.fields.get(
                template.sentence_audio_field or "", ""
            )
        return SentenceAudioPreview(
            sentence_text=sentence_text,
            pronunciation_text=pronunciation_text,
            example_html=example_html,
            example_source=example_source,
            example_flag=example_flag,
            audio_field=audio_field,
            audio_path=audio_path,
            original_audio_field=original_audio_field,
        )

    def example_source_options(self) -> tuple[CorpusSourceOption, ...]:
        return (
            CorpusSourceOption(EXAMPLE_SOURCE_ALL, "All sources"),
            CorpusSourceOption(EXAMPLE_SOURCE_GENERAL, "General corpora"),
            CorpusSourceOption(EXAMPLE_SOURCE_LLM, "LLM"),
        )

    def example_source_label(self, source_filter: str) -> str:
        return {
            EXAMPLE_SOURCE_ALL: "All sources",
            EXAMPLE_SOURCE_GENERAL: "General corpora",
            EXAMPLE_SOURCE_LLM: "LLM",
        }.get(source_filter, source_filter)

    def create_example_picker(
        self,
        state: NoteEditState,
        source_filter: str = EXAMPLE_SOURCE_ALL,
    ) -> EditExamplePicker:
        candidates = self._fetch_example_candidates(state, source_filter)
        return EditExamplePicker(
            source_filter,
            (EditExampleSourceResult(source_filter, candidates),),
        )

    def load_example_picker_source(
        self,
        state: NoteEditState,
        picker: EditExamplePicker,
        source_filter: str,
    ) -> EditExamplePickerLoad:
        candidates = picker.cached_candidates(source_filter)
        cache_hit = candidates is not None
        if candidates is None:
            candidates = self._fetch_example_candidates(state, source_filter)
        return EditExamplePickerLoad(
            picker.with_source(source_filter, candidates),
            cache_hit,
        )

    def create_candidate_sentence_audio_preview(
        self,
        state: NoteEditState,
        candidate: EditExampleCandidate,
    ) -> SentenceAudioPreview:
        return self.create_sentence_audio_preview(
            state,
            candidate.text,
            example_source=candidate.example_source,
            example_flag=candidate.example_flag,
        )

    def _fetch_example_candidates(
        self,
        state: NoteEditState,
        source_filter: str,
    ) -> tuple[EditExampleCandidate, ...]:
        if self.raise_example_fetch is not None:
            raise self.raise_example_fetch
        template = self.card_template_for_state(state)
        values = self.template_values(state)
        self.fetch_calls.append(
            {
                "primary": values.primary,
                "secondary": values.secondary,
                "part_of_speech": values.part_of_speech,
                "pronunciation": values.pronunciation,
                "definition": (
                    state.fields.get(template.definition_field, "")
                    if template.definition_field
                    else ""
                ),
                "definition_source": (
                    state.fields.get(template.definition_source_field, "")
                    if template.definition_source_field
                    else ""
                ),
                "source_filter": source_filter,
            }
        )
        return tuple(self.examples)

    def _write_audio(self, output_dir: str | Path, filename: str) -> Path:
        path = Path(output_dir) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("audio", encoding="utf-8")
        return path

    def synthesize_raw_audio(self, text: str, output_dir: str | Path = "media"):
        if self.raise_raw_audio:
            raise self.raise_raw_audio
        if self.raw_audio_returns_none:
            return "[sound:missing.mp3]", None
        self.audio_calls.append(
            {"kind": "raw", "text": text, "output_dir": str(output_dir)}
        )
        path = self._write_audio(output_dir, f"raw_{len(self.audio_calls)}.mp3")
        return f"[sound:{path.name}]", path

    def synthesize_sentence_audio(
        self,
        sentence: str,
        term: str,
        pronunciation: str,
        output_dir: str | Path,
        force_refresh: bool = False,
    ):
        if self.raise_sentence_audio:
            raise self.raise_sentence_audio
        if self.sentence_audio_returns_none:
            return "[sound:missing-sentence.mp3]", None
        self.audio_calls.append(
            {
                "kind": "sentence",
                "sentence": sentence,
                "term": term,
                "pronunciation": pronunciation,
                "output_dir": str(output_dir),
                "force_refresh": force_refresh,
            }
        )
        path = self._write_audio(output_dir, f"sentence_{len(self.audio_calls)}.mp3")
        return f"[sound:{path.name}]", path

    def strip_html_for_tts(self, text: str) -> str:
        return text.replace("<b>", "").replace("</b>", "").strip()

    def update_fields(
        self,
        note_id: int,
        fields: dict[str, str],
        media_paths: list[Path] | None = None,
        sync: bool = True,
    ) -> None:
        if self.raise_update:
            raise self.raise_update
        self.update_calls.append(
            {
                "note_id": note_id,
                "fields": dict(fields),
                "media_paths": [Path(path).name for path in media_paths or []],
                "sync": sync,
            }
        )

    def find_split_siblings(self, state: NoteEditState) -> list[NoteEditState]:
        return list(self.siblings)

    def find_notes_by_lookup_term(self, word: str) -> list[NoteEditState]:
        self.find_calls.append(word)
        return list(self.lookup_notes.get(word, []))

    def lookup_definition(self, state: NoteEditState) -> DefinitionLookupResult:
        self.lookup_definition_calls.append(state)
        return self.lookup_definition_result

    def add_tags(self, note_id: int, tags: list[str]) -> None:
        self.tag_calls.append((note_id, tuple(tags)))

    def sync(self) -> None:
        self.sync_calls += 1


class FakeRebuildSplitRuntime(FakeUiRuntime):
    """Runtime fake with split workflow methods used by rebuild split views."""

    def __init__(
        self,
        media_dir: Path,
        *,
        preview: SelectiveAddPreview | None = None,
        schedule_summary: CardScheduleSummary | None = None,
    ) -> None:
        super().__init__(media_dir)
        self.split_preview = preview or _split_preview()
        self.schedule_summary = schedule_summary or CardScheduleSummary(
            note_id=1,
            card_ids=(201,),
            studied=False,
        )
        self.split_examples: dict[str, tuple[SelectiveExampleCandidate, ...]] = {
            "b0:s1": (
                SelectiveExampleCandidate(
                    "b0:s1:c0",
                    "sense one example",
                    "",
                    "General",
                    "general",
                    "corpus",
                    "GEN",
                ),
            ),
            "b0:s2": (
                SelectiveExampleCandidate(
                    "b0:s2:c0",
                    "sense two example",
                    "",
                    "General",
                    "general",
                    "corpus",
                    "GEN",
                ),
            ),
        }
        self.split_lookup_calls: list[tuple[str, ...]] = []
        self.migrate_calls: list[dict[str, object]] = []
        self.migration_summary: UpsertSummary | None = None

    def build_rebuild_split_preview(self, state: NoteEditState) -> SelectiveAddPreview:
        return self.split_preview

    def schedule_summary_for_state(self, state: NoteEditState) -> CardScheduleSummary:
        return self.schedule_summary

    def fetch_split_examples(self, preview, selected_option_ids):
        self.split_lookup_calls.append(tuple(selected_option_ids))
        return {
            option_id: tuple(self.split_examples.get(option_id, ()))
            for option_id in selected_option_ids
        }

    def generate_split_llm_examples(self, preview, option_id, *, pronunciation):
        return ()

    def migrate_unsplit_rebuild_selection(
        self,
        state: NoteEditState,
        preview,
        selected_examples,
        *,
        preserve_option_id: str,
        user_id: int,
        guild_id: int | None,
        definition_overrides=None,
        sense_pronunciations=None,
    ) -> UpsertSummary:
        self.migrate_calls.append(
            {
                "state": state,
                "preview": preview,
                "selected_examples": dict(selected_examples),
                "definition_overrides": dict(definition_overrides or {}),
                "sense_pronunciations": dict(sense_pronunciations or {}),
                "preserve_option_id": preserve_option_id,
                "user_id": user_id,
                "guild_id": guild_id,
            }
        )
        if self.migration_summary is not None:
            return self.migration_summary
        preserved = preview.option_by_id(preserve_option_id)
        pronunciation = (sense_pronunciations or {}).get(
            preserve_option_id,
            preserved.pronunciation,
        )
        _base_key, note_key = selective_option_note_keys(
            preserved,
            pronunciation,
        )
        candidate = GeneratedNoteCandidate(
            term=preview.term,
            note_key=note_key,
            fields={
                "NoteKey": note_key,
                "Traditional": TRAD_WUSHI,
                "Simplified": SIMP_WUSHI,
                "POS": preserved.pos_label,
                "Pinyin": pronunciation,
            },
            tags=["sense-split"],
            media=[],
            display_label=TRAD_WUSHI,
            detail_label=f"{preserved.pos_label} sense {preserved.sense_index}",
        )
        return UpsertSummary(
            parsed_terms=[preview.term],
            total_candidates=len(selected_examples),
            added=max(0, len(selected_examples) - 1),
            updated=1,
            rejected=0,
            candidates=[candidate],
            messages=[f"migrated {TRAD_WUSHI} ({candidate.detail_label})"],
            positioning_results=[],
            mutation=no_change_mutation(MutationIdentity("edit-cards-test")),
        )


async def _immediate_to_thread(func, /, *args, **kwargs):
    return func(*args, **kwargs)


def _split_preview() -> SelectiveAddPreview:
    base_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
    options = (
        SelectiveSenseOption(
            option_id="b0:s1",
            bundle_index=0,
            sense_index=1,
            pos_key="verb",
            pos_label="Verb",
            definition="practical; pragmatic",
            definition_source="wiktionary",
            pronunciation="wushi",
            pronunciation_options=(PronunciationOption("wushi"),),
            base_note_key=base_key,
            note_key=base_key + "\u241fs1",
        ),
        SelectiveSenseOption(
            option_id="b0:s2",
            bundle_index=0,
            sense_index=2,
            pos_key="verb",
            pos_label="Verb",
            definition="to deal with concrete matters",
            definition_source="wiktionary",
            pronunciation="wushi",
            pronunciation_options=(PronunciationOption("wushi"),),
            base_note_key=base_key,
            note_key=base_key + "\u241fs2",
        ),
    )
    return SelectiveAddPreview(
        raw_term=TRAD_WUSHI,
        term=TRAD_WUSHI,
        primary=TRAD_WUSHI,
        secondary=SIMP_WUSHI,
        matched_term=TRAD_WUSHI,
        entries=(),
        seed_definitions=(),
        seed_pronunciation="wushi",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=options,
    )


def _example_candidate(
    text: str,
    *,
    source: str = "source",
    source_filter: str = EXAMPLE_SOURCE_ALL,
    translation: str = "",
    example_source: str = "corpus",
    example_flag: str = "SRC",
) -> EditExampleCandidate:
    return EditExampleCandidate(
        text=text,
        translation=translation,
        source=source,
        source_filter=source_filter,
        example_source=example_source,
        example_flag=example_flag,
    )


def _sample_state(
    *, note_id: int = 1, note_key: str = "key", example: str = "<b>old example</b>"
) -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=note_id,
        note_key=note_key,
        revision="test-revision",
        fields={
            "NoteKey": note_key,
            "Traditional": TRAD_WUSHI,
            "Simplified": SIMP_WUSHI,
            "POS": "Verb",
            "Pinyin": "wushi",
            "Definition": "old definition",
            "DefinitionSource": "wiktionary",
            "DefinitionFlag": "",
            "ExampleFrag": example,
            "ExampleSource": "corpus",
            "ExampleFlag": "GEN",
            "Audio": "[sound:old-word.mp3]",
            "SentenceAudio": "[sound:old-sentence.mp3]",
            "AltForms": "",
        },
        template_id=template.template_id,
    )


def _store_edit_session(
    state: NoteEditState,
    *,
    user_id: int = 123,
    guild_id: int | None = 456,
) -> tuple[EditSessionId, EditSessionService]:
    sessions = build_edit_session_services().core
    session_id = sessions.create(state, user_id=user_id, guild_id=guild_id)
    return session_id, sessions


def _store_rebuild_session(
    state: NoteEditState,
    *,
    preview: SelectiveAddPreview,
    schedule_summary: CardScheduleSummary,
    selected_option_ids: tuple[str, ...] = (),
    examples_by_option: dict[str, tuple[SelectiveExampleCandidate, ...]] | None = None,
    selected_examples: dict[str, SelectiveExampleCandidate] | None = None,
    definition_overrides: dict[str, DefinitionOverride] | None = None,
    pronunciation_selections: dict[str, str] | None = None,
    preserve_option_id: str = "",
    index: int = 0,
) -> tuple[EditSessionId, EditSessionService]:
    session_id, repository = _store_edit_session(state)
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=selected_option_ids,
        example_groups=tuple((examples_by_option or {}).items()),
        chosen_examples=tuple((selected_examples or {}).items()),
        definition_overrides=tuple((definition_overrides or {}).items()),
        pronunciation_selections=tuple(
            (
                option_id,
                (pronunciation_selections or {}).get(
                    option_id,
                    preview.option_by_id(option_id).pronunciation,
                ),
            )
            for option_id in selected_option_ids
        ),
        preserve_option_id=preserve_option_id,
        index=index,
    )
    RebuildSessionService(repository.store).set_selection(
        session_id,
        RebuildSelectionState(
            word=TRAD_WUSHI,
            schedule_summary=schedule_summary,
            selection=selection,
        ),
    )
    return session_id, repository


def _runtime_provider(
    runtime: FakeUiRuntime,
    sessions: EditSessionService | None = None,
) -> DiscordEditCallbackScope:
    return _edit_callback_scope(runtime, sessions)


def _rebuild_split_navigator(
    session_id,
    sessions,
    runtime,
    *,
    edit_message=None,
) -> DefaultRebuildSplitNavigator:
    return DefaultRebuildSplitNavigator(
        session_id,
        edit_message or FakeDiscordMessage(),
        sessions=sessions,
        rebuild_sessions=RebuildSessionService(sessions.store),
        callback_scope=_runtime_provider(runtime, sessions),
        presenter=DiscordMessagePresenter(),
        view_factory=EditCardView,
    )


def _text_input_set_value(text_input, value: str) -> None:
    text_input._value = value


def _item_with_label(view, label: str):
    for item in view.children:
        if getattr(item, "label", None) == label:
            return item
    raise AssertionError(f"no item labelled {label!r}")

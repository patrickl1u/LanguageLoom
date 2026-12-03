"""Inject learning corpora only into the manual existing-card editor."""

from dishka import Provider, Scope, provide

from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.content.corpora.example_retrieval import CorpusExampleLookupProvider, CorpusExampleSourceRegistry
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.llm.sense_fallback.ports import SenseFallbackEnrichmentProvider
from anki_builder_app.deck_content.workflows.edit_examples import DefaultEditExampleProvider, EditExampleProvider
from anki_builder_app.deck_content.workflows.edit_learning_examples import LearningEditExampleProvider
from anki_builder_app.deck_content.workflows.editing.examples import EditExampleService
from anki_builder_app.deck_content.workflows.editing.learning_examples import LearningEditExampleService
from anki_builder_app.deck_content.workflows.editing.note_query import EditNoteQueryService
from anki_builder_app.deck_content.workflows.editing.sentence_audio import EditSentenceAudioService
from anki_builder_app.languages import LanguagePack
from anki_builder_app.study_profiles.models import StudyProfile


class EditLearningProvider(Provider):
    @provide(scope=Scope.REQUEST, override=True)
    def edit_example_provider(
        self, profile: StudyProfile, learning: LearningExampleSelection,
        forms: BeginnerFormPolicy, readability_ranker: ChineseReadabilityRanker,
        config: AppConfig, corpus_provider: CorpusExampleLookupProvider,
        corpus_source_registry: CorpusExampleSourceRegistry, tatoeba_provider: ContentExampleProvider,
    ) -> EditExampleProvider:
        original = DefaultEditExampleProvider(
            corpus_provider, corpus_source_registry, tatoeba_provider,
            corpus_timeout_seconds=config.corpus.edit_lookup_timeout_seconds,
            difficulty="advanced",
            readability_ranker=readability_ranker,
        )
        if profile.language_pack_id != "chinese":
            return original
        return LearningEditExampleProvider(
            corpus_provider, corpus_source_registry, tatoeba_provider, learning, forms,
            profile.language_pack_id, original,
            corpus_timeout_seconds=config.corpus.edit_lookup_timeout_seconds,
            difficulty=profile.example_difficulty, readability_ranker=readability_ranker,
        )

    @provide(scope=Scope.REQUEST, override=True)
    def edit_example_service(
        self, profile: StudyProfile, query: EditNoteQueryService,
        sentence_audio: EditSentenceAudioService, language_pack: LanguagePack,
        edit_example_provider: EditExampleProvider, sense_fallback_provider: SenseFallbackEnrichmentProvider,
    ) -> EditExampleService:
        service = LearningEditExampleService if profile.language_pack_id == "chinese" else EditExampleService
        return service(query, sentence_audio, language_pack, edit_example_provider, sense_fallback_provider)

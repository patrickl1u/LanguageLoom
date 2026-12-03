"""Real manual lookup workflows with deterministic external corpus ports."""

from dataclasses import fields, replace

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleSourceRegistry,
    CorpusSourcePolicy,
)
from anki_builder_app.content.examples.beginner import (
    INITIAL_BEGINNER_POLICY,
    ChineseBeginnerExampleRanker,
)
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerCandidateResult
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.manual_example_lookup import (
    ManualExampleLookup,
)
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.unsplit_example_lookup import (
    UnsplitExampleLookup,
)
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.beginner_forms import FormDictionaryFixture
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.selective_add_views import selective_preview
from tests.helpers.learning_corpora import empty_learning_selection


def candidate(text, *, translation="A corpus example.", source="general", review=False):
    return CorpusExampleCandidate(
        text,
        translation,
        "Fixture corpus",
        source,
        "心动过速",
        "corpus",
        "Fixture",
        "sqlite_index",
        "sync",
        requires_review_before_auto_apply=review,
        ref="fixture:1",
    )


def preview():
    base = selective_preview()
    definition = "tachycardia"
    bundle = replace(
        base.bundles[0],
        part_of_speech_key="noun",
        part_of_speech_label="Noun",
        definitions=(definition,),
        entries=({"word": "心動過速", "senses": [{"glosses": [definition]}]},),
    )
    option = replace(
        base.options[0], pos_key="noun", pos_label="Noun", definition=definition
    )
    return replace(
        base,
        term="心動過速",
        primary="心動過速",
        secondary="心动过速",
        bundles=(bundle,),
        options=(option,),
        language_pack_id="chinese",
        example_difficulty="beginner",
        anki_account_binding="test-account-binding",
        unsplit_target_identities=((0, "whole", "Noun"),),
    )


class Corpus:
    def __init__(self, primary=(), supplemental=()):
        self.primary = primary
        self.supplemental = supplemental
        self.queries = []
        self.failure = None
        self.on_lookup = lambda query: None

    def source_policies(self):
        return (
            CorpusSourcePolicy(
                "general", "General", "sqlite_index", "sync", True, True, False
            ),
            CorpusSourcePolicy(
                "review", "Reviewed", "remote", "interactive_worker", False, True, True
            ),
        )

    def lookup(self, query):
        self.queries.append(query)
        self.on_lookup(query)
        if query.selection_policy == "standard" and self.failure:
            raise self.failure
        return CorpusExampleLookupResult(
            self.primary
            if query.selection_policy == "chinese_beginner_v1"
            else self.supplemental,
            (),
        )


class Frequencies:
    def __init__(self):
        self.deadlines = []
        self.unavailable = ""

    def frequencies(self, terms, *, deadline_monotonic):
        self.deadlines.append(deadline_monotonic)
        return FrequencyLookupResult({term: 1000 for term in terms}, self.unavailable)


class NoExamples:
    def find(self, **kwargs):
        return None

    def find_candidates(self, **kwargs):
        return BeginnerCandidateResult((), "complete")


class NoModels:
    def generate_examples(self, *args, **kwargs):
        raise AssertionError("Manual supplementation must not generate examples")

    def judge_examples(self, *args, **kwargs):
        raise AssertionError("Manual supplementation must not judge examples")


def lookup(
    corpus, *, difficulty="beginner", language=None, dictionary=None, timeout=3.0
):
    language = language or chinese_language_pack()
    frequencies = Frequencies()
    forms = BeginnerFormPolicy(dictionary or FormDictionaryFixture())
    registry = CorpusExampleSourceRegistry(corpus.source_policies())
    ranker = ChineseBeginnerExampleRanker(
        frequencies, to_simplified, INITIAL_BEGINNER_POLICY
    )
    senses = SelectiveSenseExampleWorkflow(
        language,
        corpus,
        registry,
        NoExamples(),
        NoModels(),
        NoExamples(),
        difficulty=difficulty,
        beginner_ranker=ranker,
        beginner_forms=forms,
    )
    whole = UnsplitExampleLookup(
        **{f.name: getattr(senses, f.name) for f in fields(UnsplitExampleLookup)}
    )
    return ManualExampleLookup(
        senses, whole, language, corpus, registry, ranker, forms, timeout,
        empty_learning_selection(ranker),
    )

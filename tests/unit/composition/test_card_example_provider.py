"""Manual lookup resolves profile-bound dependencies through the production graph."""

from dataclasses import fields, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.composition import create_app_container
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex
from anki_builder_app.content.learning_corpora.frequencies import ManualFrequencyMemo
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.auto_split.ports import AutoSplitCorpusLookup
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.deck_content.workflows.manual_example_lookup import (
    ManualExampleLookup,
)
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.unsplit_example_lookup import (
    UnsplitExampleLookup,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.database import RuntimeDatabase


class CardExampleProviderTests(unittest.TestCase):
    def test_manual_lookup_uses_the_requested_profile_and_configured_timeout(self):
        with TemporaryDirectory() as directory:
            config = load_app_config(
                values={
                    "ANKI_BUILDER_RUNTIME_DIR": directory,
                    "ADD_CARD_CORPUS_LOOKUP_TIMEOUT_SECONDS": "1.25",
                }
            )
            RuntimeDatabase.initialize(Path(directory) / "profiles.sqlite3")
            container = create_app_container(config)
            try:
                profiles = container.get(StudyProfileRepository)
                initial = StudyProfile(
                    profile_id="beginner",
                    display_name="Chinese",
                    anki_runtime_id="primary",
                    deck_name="Chinese",
                    model_name="Chinese JSON Vocab+++",
                    owner_user_id=123,
                    example_difficulty="beginner",
                )
                memos = []
                for difficulty in ("beginner", "advanced"):
                    profile = replace(
                        initial, profile_id=difficulty, example_difficulty=difficulty
                    )
                    profiles.upsert_profile(profile)
                    context = DiscordRequestContext(user_id=123, profile_id=difficulty)
                    with container({DiscordRequestContext: context}) as request:
                        owner = request.get(ManualExampleLookup)
                        memo = request.get(ManualFrequencyMemo)
                        memos.append(memo)
                        for manual, original in (
                            (owner.sense_lookup, request.get(SelectiveSenseExampleWorkflow)),
                            (owner.whole_lookup, request.get(UnsplitExampleLookup)),
                        ):
                            for field in fields(original):
                                if field.name != "beginner_ranker":
                                    self.assertEqual(getattr(manual, field.name), getattr(original, field.name))
                            self.assertIs(manual.beginner_ranker.frequencies, memo)
                            self.assertIs(original.beginner_ranker.frequencies, container.get(CorpusServiceClient))
                        self.assertIs(owner.learning.ranker.frequencies, memo)
                        self.assertIs(owner.learning.cached_frequencies.memo, memo)
                        self.assertEqual(
                            owner.sense_lookup.effective_difficulty, difficulty
                        )
                        self.assertEqual(
                            owner.whole_lookup.effective_difficulty, difficulty
                        )
                        self.assertEqual(owner.timeout_seconds, 1.25)
                        self.assertIs(owner.learning.index, container.get(LearningCorpusIndex))
                        self.assertEqual(owner.learning.index.source_ids, ())
                        self.assertIs(owner.learning.tagger, container.get(TatoebaExampleSource))
                        # The measured provider remains the original corpus client.
                        self.assertIs(container.get(AutoSplitCorpusLookup), container.get(CorpusServiceClient))
                self.assertIsNot(memos[0], memos[1])
            finally:
                container.close()

from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from tests.helpers.canonical_users import canonical_user_adapters

from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.composition.auto_split_provider import (
    AutoSplitProvider,
    ProviderEventAutoSplitEvidenceSink,
)
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig
from anki_builder_app.content.auto_split.ollama_reviewer import (
    UnavailableAutoSplitCandidateReviewer,
)
from anki_builder_app.content.auto_split.ports import (
    AutoSplitCandidateReviewer,
    AutoSplitCorpusLookup,
    AutoSplitCorpusReleaseIdentity,
    AutoSplitQualificationTraceSink,
    NoOpAutoSplitQualificationTraceSink,
    SenseAutoSplitProvider,
)
from anki_builder_app.content.auto_split.service import AutoSplitService
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
    AutoSplitReviewWorkflow,
)


class AutoSplitProviderTests(unittest.TestCase):
    def test_provider_projects_exact_config_and_disabled_reviewer(self) -> None:
        provider = AutoSplitProvider()
        config = load_app_config(values={})

        self.assertIs(provider.sense_auto_split_config(config), config.sense_auto_split)
        self.assertIsInstance(
            provider.auto_split_reviewer(
                config.sense_auto_split,
                provider.auto_split_policy_release(),
                Mock(),
                NoOpAutoSplitQualificationTraceSink(),
            ),
            UnavailableAutoSplitCandidateReviewer,
        )

    def test_container_uses_direct_corpus_client_and_request_scoped_service(self) -> None:
        with TemporaryDirectory() as temp_dir:
            config = load_app_config(
                values={"ANKI_BUILDER_RUNTIME_DIR": temp_dir}
            )
            canonical_user_adapters(config.paths.runtime_root / "profiles.sqlite3")
            container = create_app_container(config)
            try:
                self.assertIs(container.get(SenseAutoSplitConfig), config.sense_auto_split)
                self.assertIsInstance(
                    container.get(AutoSplitExposurePolicy),
                    AutoSplitExposurePolicy,
                )
                client = container.get(CorpusServiceClient)
                self.assertIs(container.get(AutoSplitCorpusLookup), client)
                self.assertIs(container.get(AutoSplitCorpusReleaseIdentity), client)
                self.assertIsInstance(
                    container.get(AutoSplitCandidateReviewer),
                    UnavailableAutoSplitCandidateReviewer,
                )
                self.assertIsInstance(
                    container.get(AutoSplitQualificationTraceSink),
                    NoOpAutoSplitQualificationTraceSink,
                )
                with container(
                    {DiscordRequestContext: DiscordRequestContext(user_id=123)}
                ) as request:
                    service = request.get(SenseAutoSplitProvider)
                    review = request.get(AutoSplitReviewWorkflow)
            finally:
                container.close()

        self.assertIsInstance(service, AutoSplitService)
        self.assertIs(service.config, config.sense_auto_split)
        self.assertIs(service.corpus_lookup, client)
        self.assertEqual(service.entrypoint, "discord_request")
        self.assertIs(review.provider, service)

    def test_evidence_adapter_rejects_any_non_allowlisted_field(self) -> None:
        sink = Mock()
        adapter = ProviderEventAutoSplitEvidenceSink(sink)
        fields = (
            ("profile_id", "profile"),
            ("language_pack_id", "chinese"),
            ("card_template_id", "template"),
            ("user_id", 123),
            ("entrypoint", "addcards"),
            ("status", "abstained"),
            ("reason", "not_allowed"),
            ("suggestion_count", 0),
            ("abstention_count", 2),
            ("elapsed_ms", 1),
            ("cache_hit", False),
            ("policy_version", "v1"),
            ("model_digest", "a" * 64),
            ("corpus_release_id", "b" * 64),
        )

        adapter.record("auto_split_proposal", fields)

        details = sink.record.call_args.kwargs["details"]
        self.assertNotIn("profile_id", details)
        self.assertNotIn("user_id", details)
        with self.assertRaisesRegex(ValueError, "privacy"):
            adapter.record("auto_split_proposal", (*fields, ("term", "secret")))

        confirmed_fields = (
            ("profile_id", "profile"),
            ("language_pack_id", "chinese"),
            ("card_template_id", "template"),
            ("user_id", 123),
            ("entrypoint", "add_card"),
            ("active_sense_count", 1),
            ("suspended_sense_count", 1),
            ("omitted_sense_count", 0),
            ("policy_version", "v1"),
            ("model_digest", "a" * 64),
            ("corpus_release_id", "b" * 64),
        )
        adapter.record("auto_split_confirmed", confirmed_fields)
        self.assertEqual(
            sink.record.call_args.kwargs["details"]["suspended_sense_count"],
            1,
        )

        coverage_fields = (
            ("profile_id", "profile"),
            ("language_pack_id", "chinese"),
            ("card_template_id", "template"),
            ("user_id", 123),
            ("entrypoint", "add_card"),
            ("review_case_count", 6),
            ("assigned_sense_count", 3),
            ("fallback_suggestion_count", 2),
            ("exhausted_sense_count", 0),
            ("policy_version", "v1"),
        )
        adapter.record("auto_split_candidate_coverage", coverage_fields)
        self.assertEqual(
            sink.record.call_args.kwargs["details"]["review_case_count"],
            6,
        )
        self.assertNotIn(
            "profile_id",
            sink.record.call_args.kwargs["details"],
        )


if __name__ == "__main__":
    unittest.main()

"""Tests for fail-closed Discord content preparation."""

from __future__ import annotations

from unittest.mock import Mock
import unittest

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.auto_split.models import (
    AutoSplitLinguisticAnalysis,
    AutoSplitLinguisticToken,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
    AutoSplitPolicyRelease,
)
from anki_builder_app.content.auto_split.ports import (
    AutoSplitCandidateReviewer,
    AutoSplitCorpusReleaseIdentity,
    AutoSplitLinguisticAnalyzer,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.interfaces.discord.content_prewarm import (
    CONTENT_PREWARM_PROBE,
    prewarm_discord_content,
)


class DiscordContentPrewarmTests(unittest.TestCase):
    def test_disabled_auto_split_does_not_resolve_or_warm_dependencies(self) -> None:
        container = _Container({})

        result = prewarm_discord_content(
            container,
            load_app_config(values={"SENSE_AUTO_SPLIT_ENABLED": "false"}),
        )

        self.assertFalse(result.enabled)
        self.assertEqual(container.resolved, [])

    def test_enabled_auto_split_warms_actual_dependencies_without_proposing(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        calls: list[str] = []
        analyzer = Mock()
        analyzer.analyze.side_effect = lambda *args, **kwargs: (
            calls.append("analyzer")
            or AutoSplitLinguisticAnalysis(
                release.hanlp_analyzer_identity,
                (AutoSplitLinguisticToken("\u94f6\u884c", "NN", 2, 4),),
            )
        )
        tatoeba = Mock()
        tatoeba.prewarm_hanlp.side_effect = lambda probe: calls.append("tatoeba")
        corpus = Mock()
        corpus.current_release_id.side_effect = lambda **kwargs: (
            calls.append("corpus") or release.corpus_release_id
        )
        reviewer = Mock()
        reviewer.verify_model.side_effect = lambda **kwargs: calls.append(
            "reviewer_identity"
        )
        reviewer.preload_model.side_effect = lambda **kwargs: calls.append(
            "reviewer_preload"
        )
        container = _Container(
            {
                AutoSplitPolicyRelease: release,
                AutoSplitLinguisticAnalyzer: analyzer,
                TatoebaExampleSource: tatoeba,
                AutoSplitCorpusReleaseIdentity: corpus,
                AutoSplitCandidateReviewer: reviewer,
            }
        )

        result = prewarm_discord_content(container, _enabled_config())

        self.assertTrue(result.enabled)
        self.assertEqual(
            calls,
            [
                "analyzer",
                "tatoeba",
                "corpus",
                "reviewer_identity",
                "reviewer_preload",
            ],
        )
        self.assertEqual(analyzer.analyze.call_args.args, (CONTENT_PREWARM_PROBE,))
        tatoeba.prewarm_hanlp.assert_called_once_with(CONTENT_PREWARM_PROBE)
        reviewer.preload_model.assert_called_once()
        self.assertNotIn("SenseAutoSplitProvider", [str(item) for item in container.resolved])

    def test_identity_failure_aborts_before_later_dependencies(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        analyzer = Mock()
        analyzer.analyze.return_value = AutoSplitLinguisticAnalysis(
            "wrong-analyzer",
            (AutoSplitLinguisticToken("\u94f6\u884c", "NN", 2, 4),),
        )
        tatoeba = Mock()
        container = _Container(
            {
                AutoSplitPolicyRelease: release,
                AutoSplitLinguisticAnalyzer: analyzer,
                TatoebaExampleSource: tatoeba,
            }
        )

        with self.assertRaisesRegex(RuntimeError, "HanLP identity"):
            prewarm_discord_content(container, _enabled_config())

        tatoeba.prewarm_hanlp.assert_not_called()

    def test_model_preload_failure_aborts_startup_after_identity_verification(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        analyzer = Mock()
        analyzer.analyze.return_value = AutoSplitLinguisticAnalysis(
            release.hanlp_analyzer_identity,
            (AutoSplitLinguisticToken("\u94f6\u884c", "NN", 2, 4),),
        )
        tatoeba = Mock()
        corpus = Mock()
        corpus.current_release_id.return_value = release.corpus_release_id
        reviewer = Mock()
        reviewer.preload_model.side_effect = RuntimeError("preload failed")
        container = _Container(
            {
                AutoSplitPolicyRelease: release,
                AutoSplitLinguisticAnalyzer: analyzer,
                TatoebaExampleSource: tatoeba,
                AutoSplitCorpusReleaseIdentity: corpus,
                AutoSplitCandidateReviewer: reviewer,
            }
        )

        with self.assertRaisesRegex(RuntimeError, "preload failed"):
            prewarm_discord_content(container, _enabled_config())

        reviewer.verify_model.assert_called_once()
        reviewer.preload_model.assert_called_once()


class _Container:
    def __init__(self, services: dict[object, object]) -> None:
        self.services = services
        self.resolved: list[object] = []

    def get(self, dependency: object) -> object:
        self.resolved.append(dependency)
        return self.services[dependency]


def _enabled_config():
    return load_app_config(
        values={
            "SENSE_AUTO_SPLIT_ENABLED": "true",
            "SENSE_AUTO_SPLIT_ALLOWED_USER_IDS": "123",
            "SENSE_AUTO_SPLIT_OLLAMA_BASE_URL": "http://ollama.invalid",
            "SENSE_AUTO_SPLIT_HANLP_MODEL_PATH": "/tmp/hanlp-model",
        }
    )


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest

from anki_builder_app.content.auto_split.models import AutoSplitGateCode
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)


class AutoSplitPolicyReleaseTests(unittest.TestCase):
    def test_attested_cleanup_release_preserves_runtime_policy(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE

        self.assertTrue(release.attested)
        self.assertEqual(len(release.evidence_digests), 3)
        self.assertEqual(len(set(release.evidence_digests)), 3)
        for digest in release.evidence_digests:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(
            release.source_ids, ("general", "literary", "zhwiki", "mnbvc", "wmt")
        )
        self.assertEqual(release.max_results_per_source, 25)
        self.assertEqual(release.maximum_review_candidates_per_sense, 2)
        self.assertEqual(release.maximum_manual_review_candidates_per_sense, 5)
        self.assertEqual(release.minimum_reviewed_senses, 2)
        self.assertEqual(release.maximum_reviewed_senses, 3)
        self.assertEqual(release.maximum_definition_characters, 160)
        self.assertEqual(release.model_name, "qwen3:14b")
        self.assertEqual(len(release.model_digest), 64)
        self.assertEqual(release.policy_version, "auto-split-v5-reviewable-15")
        self.assertEqual(
            release.ranking_policy_version,
            "auto-split-ranking-v3-profile-readability-and-sense-fallback",
        )
        self.assertEqual(release.definition_affinity_weight, 10.0)
        self.assertEqual(
            release.prompt_version,
            "auto-split-review-v9-full-rank-isolation-translation-independent",
        )
        self.assertEqual(
            release.semantic_critic_version,
            "auto-split-semantic-critic-v4-batched-translation-independent",
        )
        self.assertEqual(
            release.cache_schema_version,
            "auto-split-cache-v5-example-provenance",
        )
        self.assertEqual(release.reviewer_context_size, 12_288)
        self.assertEqual(release.critic_context_size, 12_288)
        self.assertEqual(
            release.hanlp_analyzer_identity,
            "hanlp-2.1.3-open-electra-small-zh-20201223-bundle-v1",
        )
        self.assertEqual(
            release.hanlp_artifact_sha256,
            "9a24ff39372898ae03eba69585453637e9ebf7fb591f0ce0d7dfb8f5a15bd51a",
        )
        self.assertEqual(
            release.hanlp_primary_artifact_sha256,
            "6277c48325bc2a1b3ec2789194408e28594213f41a4307cb983cf351d26f1de4",
        )
        self.assertEqual(
            release.hanlp_electra_archive_sha256,
            "0ba4fef7aaa3354986fe7a6865c85875e4dad6dd5b2de32f94a4c9553dc7c617",
        )
        self.assertEqual(
            release.hanlp_electra_artifact_sha256,
            "fa2027c90fa8e319372fb27844d0d710b78bf7835b2a6e15b2b5f16d1faf0fff",
        )
        self.assertEqual(
            release.hanlp_character_table_archive_sha256,
            "59162ff12934a7a68e30d0583ed4a7be6577f13f088ed9f3ce5f17a1022d633f",
        )
        self.assertEqual(
            release.hanlp_character_table_sha256,
            "dc4d833861f1ed3639cad72554bd294bd28a655e933dd9b82943ce80f41a4181",
        )
        self.assertEqual(
            release.corpus_release_id,
            "50acfc5f166dabcb6c9abda49d3f39844ccdf7bdd22485e8f0b58f721c12c04f",
        )
        self.assertEqual(release.required_gates, tuple(AutoSplitGateCode))
        self.assertEqual(release.family_deadline_seconds, 65.0)
        self.assertEqual(release.ollama_unload_reserve_seconds, 2.0)


if __name__ == "__main__":
    unittest.main()

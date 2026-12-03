from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.content.auto_split.cache import (
    CACHEABLE_ABSTENTION_REASONS,
    AutoSplitCacheRegistry,
    JsonAutoSplitProposalCache,
    auto_split_cache_key,
    proposal_is_cacheable,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitExampleSuggestion,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
    AutoSplitReviewCandidate,
    AutoSplitRequest,
    AutoSplitSenseAbstention,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)


def _request() -> AutoSplitRequest:
    return AutoSplitRequest(
        "詞",
        "chinese",
        "template",
        (
            AutoSplitSenseInput("one", "noun", "first"),
            AutoSplitSenseInput("two", "noun", "second"),
        ),
    )


def _proposal(status: AutoSplitProposalStatus) -> AutoSplitProposal:
    release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
    if status is AutoSplitProposalStatus.READY:
        suggestions = tuple(
            AutoSplitExampleSuggestion(
                sense_id=sense_id,
                sentence=f"第{index}句。",
                translation=f"Sentence {index}.",
                source_id="general",
                source_label="General",
                source_ref=f"ref-{index}",
                example_source="corpus",
                example_flag="General",
                matched_target="詞",
                gate_codes=release.required_gates,
            )
            for index, sense_id in enumerate(("one", "two"), 1)
        )
        abstentions = ()
    else:
        suggestions = ()
        abstentions = tuple(
            AutoSplitSenseAbstention(
                sense_id,
                AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
                (
                    AutoSplitReviewCandidate(
                        sentence=f"第{index}個候選句。",
                        translation="",
                        source_id="general",
                        source_label="General",
                        source_ref=f"candidate-{index}",
                        example_source="corpus",
                        example_flag="General",
                        matched_target="詞",
                        candidate_rank=0,
                        reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                    ),
                ),
            )
            for index, sense_id in enumerate(("one", "two"), 1)
        )
    return AutoSplitProposal(
        status,
        suggestions,
        abstentions,
        release.policy_version,
        release.model_name,
        release.model_digest,
        release.hanlp_analyzer_identity,
        release.hanlp_artifact_sha256,
        release.corpus_release_id,
    )


class AutoSplitCacheTests(unittest.TestCase):
    def test_key_changes_with_request_profile_and_policy_identity(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        key = auto_split_cache_key(_request(), profile_id="profile", release=release)

        self.assertEqual(len(key), 64)
        self.assertNotEqual(
            key,
            auto_split_cache_key(_request(), profile_id="other", release=release),
        )
        self.assertNotEqual(
            key,
            auto_split_cache_key(
                _request(),
                profile_id="profile",
                release=replace(release, corpus_release_id="1" * 64),
            ),
        )
        self.assertNotEqual(
            key,
            auto_split_cache_key(
                _request(),
                profile_id="profile",
                release=replace(
                    release,
                    maximum_review_candidates_per_sense=1,
                ),
            ),
        )
        self.assertNotEqual(
            key,
            auto_split_cache_key(
                _request(), profile_id="profile", release=release,
                example_difficulty="beginner",
            ),
        )

    def test_ready_and_evidence_abstentions_round_trip_bounded(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            cache = JsonAutoSplitProposalCache(path, max_entries=1)
            ready = _proposal(AutoSplitProposalStatus.READY)
            abstained = _proposal(AutoSplitProposalStatus.ABSTAINED)

            cache.put("ready", ready)
            self.assertEqual(cache.get("ready"), ready)
            cache.put("abstained", abstained)

            self.assertIsNone(cache.get("ready"))
            self.assertEqual(cache.get("abstained"), abstained)

    def test_legacy_entries_missing_provenance_fields_are_ignored(self) -> None:
        cases = tuple(
            (status, field)
            for status in (
                AutoSplitProposalStatus.READY,
                AutoSplitProposalStatus.ABSTAINED,
            )
            for field in ("source_id", "example_source", "example_flag")
        )
        for status, field in cases:
            with self.subTest(status=status, field=field), TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "cache.json"
                cache = JsonAutoSplitProposalCache(path, max_entries=1)
                cache.put("entry", _proposal(status))
                payload = json.loads(path.read_text(encoding="utf-8"))
                proposal = payload["entry"]
                if status is AutoSplitProposalStatus.READY:
                    del proposal["suggestions"][0][field]
                else:
                    del proposal["abstentions"][0]["review_candidates"][0][field]
                path.write_text(
                    json.dumps(payload, ensure_ascii=False),
                    encoding="utf-8",
                )

                self.assertIsNone(
                    JsonAutoSplitProposalCache(path, max_entries=1).get("entry")
                )

    def test_runtime_and_identity_failures_are_never_cacheable(self) -> None:
        proposal = _proposal(AutoSplitProposalStatus.ABSTAINED)
        for reason in AutoSplitReasonCode:
            with self.subTest(reason=reason):
                changed = replace(
                    proposal,
                    abstentions=tuple(
                        replace(abstention, reason_code=reason)
                        for abstention in proposal.abstentions
                    ),
                )
                self.assertIs(
                    proposal_is_cacheable(changed),
                    reason in CACHEABLE_ABSTENTION_REASONS,
                )

    def test_corrupt_entry_is_ignored_and_registry_reuses_exact_bound(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cache.json"
            path.write_text('{"bad":{"status":"ready"}}', encoding="utf-8")
            registry = AutoSplitCacheRegistry()
            first = registry.for_path(path, max_entries=2)

            self.assertIsNone(first.get("bad"))
            self.assertIs(first, registry.for_path(path, max_entries=2))
            self.assertIs(
                first,
                registry.for_path(path.parent / "." / path.name, max_entries=2),
            )
            with self.assertRaisesRegex(ValueError, "conflicting"):
                registry.for_path(path, max_entries=3)


if __name__ == "__main__":
    unittest.main()

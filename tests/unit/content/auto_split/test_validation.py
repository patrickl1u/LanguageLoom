from __future__ import annotations

import unittest
from dataclasses import replace
from typing import cast

from anki_builder_app.content.auto_split.identity import sense_identity
from anki_builder_app.content.auto_split.models import (
    AutoSplitExampleSuggestion,
    AutoSplitGateCode,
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
from anki_builder_app.content.auto_split.validation import validate_proposal


def _request() -> AutoSplitRequest:
    senses = tuple(
        AutoSplitSenseInput(
            sense_identity(
                term="詞",
                part_of_speech="noun",
                definition=definition,
                pronunciation="cí",
            ),
            "noun",
            definition,
            "cí",
            order,
        )
        for order, definition in enumerate(("first", "second"))
    )
    return AutoSplitRequest("詞", "chinese", "template", senses)


def _proposal(request: AutoSplitRequest) -> AutoSplitProposal:
    release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
    suggestions = tuple(
        AutoSplitExampleSuggestion(
            sense_id=sense.sense_id,
            sentence=f"第{index}個詞。",
            translation=f"Word {index}.",
            source_id="general",
            source_label="General",
            source_ref=f"ref-{index}",
            example_source="corpus",
            example_flag="General",
            matched_target="詞",
            gate_codes=release.required_gates,
        )
        for index, sense in enumerate(request.senses, 1)
    )
    return AutoSplitProposal(
        AutoSplitProposalStatus.READY,
        suggestions,
        (),
        release.policy_version,
        release.model_name,
        release.model_digest,
        release.hanlp_analyzer_identity,
        release.hanlp_artifact_sha256,
        release.corpus_release_id,
    )


class AutoSplitProposalValidationTests(unittest.TestCase):
    def test_complete_exact_identity_proposal_is_valid(self) -> None:
        request = _request()
        proposal = _proposal(request)
        self.assertIs(
            validate_proposal(request, proposal, INITIAL_AUTO_SPLIT_POLICY_RELEASE),
            proposal,
        )

    def test_missing_extra_duplicate_content_gate_and_identity_drift_fail(self) -> None:
        request = _request()
        proposal = _proposal(request)
        cases = (
            replace(proposal, suggestions=proposal.suggestions[:1]),
            replace(
                proposal,
                abstentions=(
                    AutoSplitSenseAbstention("unknown", AutoSplitReasonCode.NO_CORPUS_CANDIDATE),
                ),
            ),
            replace(
                proposal,
                suggestions=(
                    proposal.suggestions[0],
                    replace(proposal.suggestions[1], sentence=proposal.suggestions[0].sentence),
                ),
            ),
            replace(
                proposal,
                suggestions=(
                    replace(proposal.suggestions[0], gate_codes=proposal.suggestions[0].gate_codes[:-1]),
                    proposal.suggestions[1],
                ),
            ),
            replace(proposal, corpus_release_id="1" * 64),
            replace(proposal, model_digest="1" * 64),
            replace(proposal, analyzer_artifact_sha256="1" * 64),
            replace(proposal, cache_hit=1),  # type: ignore[arg-type]
            replace(proposal, status="ready"),  # type: ignore[arg-type]
            replace(
                proposal,
                suggestions=(
                    replace(
                        proposal.suggestions[0],
                        gate_codes=cast(
                            "tuple[AutoSplitGateCode, ...]",
                            tuple(
                                gate.value
                                for gate in proposal.suggestions[0].gate_codes
                            ),
                        ),
                    ),
                    proposal.suggestions[1],
                ),
            ),
        )
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_proposal(request, value, INITIAL_AUTO_SPLIT_POLICY_RELEASE)

    def test_abstained_proposal_accounts_for_every_sense(self) -> None:
        request = _request()
        ready = _proposal(request)
        abstained = replace(
            ready,
            status=AutoSplitProposalStatus.ABSTAINED,
            suggestions=(),
            abstentions=tuple(
                AutoSplitSenseAbstention(
                    sense.sense_id, AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                )
                for sense in request.senses
            ),
        )

        self.assertEqual(
            validate_proposal(request, abstained, INITIAL_AUTO_SPLIT_POLICY_RELEASE),
            abstained,
        )

    def test_partial_ready_proposal_and_blank_translation_are_valid(self) -> None:
        request = _request()
        ready = _proposal(request)
        partial = replace(
            ready,
            suggestions=(replace(ready.suggestions[0], translation=""),),
            abstentions=(
                AutoSplitSenseAbstention(
                    request.senses[1].sense_id,
                    AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                ),
            ),
        )

        self.assertEqual(
            validate_proposal(request, partial, INITIAL_AUTO_SPLIT_POLICY_RELEASE),
            partial,
        )

    def test_suggestions_require_canonical_corpus_metadata(self) -> None:
        request = _request()
        ready = _proposal(request)
        for label, changes in (
            ("blank source identity", {"source_id": ""}),
            ("unknown source identity", {"source_id": "unknown"}),
            ("non-corpus source", {"example_source": "General"}),
            ("invented flag", {"example_flag": "Auto-split reviewed"}),
            ("unrecognized label", {"source_label": "Unknown fixture"}),
            (
                "canonical non-corpus metadata",
                {
                    "source_label": "Tatoeba",
                    "example_source": "tatoeba",
                    "example_flag": "Tatoeba",
                },
            ),
        ):
            with self.subTest(label=label):
                changed = replace(
                    ready,
                    suggestions=(
                        replace(ready.suggestions[0], **changes),
                        ready.suggestions[1],
                    ),
                )
                with self.assertRaises(ValueError):
                    validate_proposal(
                        request,
                        changed,
                        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
                    )

    def test_specific_source_label_can_have_its_canonical_short_flag(self) -> None:
        request = _request()
        ready = _proposal(request)
        shortened = replace(
            ready,
            suggestions=(
                replace(
                    ready.suggestions[0],
                    source_label="News-Commentary11",
                    example_flag="NewsComm",
                ),
                ready.suggestions[1],
            ),
        )

        self.assertIs(
            validate_proposal(
                request,
                shortened,
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            ),
            shortened,
        )

    def test_review_candidates_require_canonical_corpus_metadata(self) -> None:
        request = _request()
        ready = _proposal(request)
        candidate = AutoSplitReviewCandidate(
            sentence="候選詞句。",
            translation="Candidate word sentence.",
            source_id="general",
            source_label="General",
            source_ref="candidate-ref",
            example_source="corpus",
            example_flag="General",
            matched_target="詞",
            candidate_rank=0,
            reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        )
        partial = replace(
            ready,
            suggestions=ready.suggestions[:1],
            abstentions=(
                AutoSplitSenseAbstention(
                    request.senses[1].sense_id,
                    AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
                    (candidate,),
                ),
            ),
        )
        self.assertIs(
            validate_proposal(
                request,
                partial,
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            ),
            partial,
        )
        for field, value in (
            ("source_id", "unknown"),
            ("example_source", "General"),
            ("example_flag", "Auto-split needs review"),
        ):
            with self.subTest(field=field):
                changed = replace(
                    partial,
                    abstentions=(
                        replace(
                            partial.abstentions[0],
                            review_candidates=(replace(candidate, **{field: value}),),
                        ),
                    ),
                )
                with self.assertRaises(ValueError):
                    validate_proposal(
                        request,
                        changed,
                        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
                    )

    def test_failed_proposal_requires_one_global_operational_reason(self) -> None:
        request = _request()
        ready = _proposal(request)
        failed = replace(
            ready,
            status=AutoSplitProposalStatus.FAILED,
            suggestions=(),
            abstentions=tuple(
                AutoSplitSenseAbstention(
                    sense.sense_id,
                    AutoSplitReasonCode.OLLAMA_UNAVAILABLE,
                )
                for sense in request.senses
            ),
        )

        self.assertEqual(
            validate_proposal(request, failed, INITIAL_AUTO_SPLIT_POLICY_RELEASE),
            failed,
        )
        with self.assertRaisesRegex(ValueError, "per-sense content"):
            validate_proposal(
                request,
                replace(failed, status=AutoSplitProposalStatus.ABSTAINED),
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            )
        with self.assertRaisesRegex(ValueError, "global operational"):
            validate_proposal(
                request,
                replace(
                    failed,
                    abstentions=tuple(
                        AutoSplitSenseAbstention(
                            sense.sense_id,
                            AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                        )
                        for sense in request.senses
                    ),
                ),
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            )


if __name__ == "__main__":
    unittest.main()

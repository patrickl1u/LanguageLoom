from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitExampleSuggestion,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
    AutoSplitReviewCandidate,
    AutoSplitSenseAbstention,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureReason,
    AutoSplitExposureState,
    AutoSplitExposurePolicy,
    AutoSplitReviewEntryPoint,
    AutoSplitReviewWorkflow,
    auto_split_request,
    auto_split_review_result,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveSenseOption,
    SplitEligibilityCode,
)
from anki_builder_app.study_profiles.models import StudyProfile


class _Provider:
    def __init__(self, proposal: AutoSplitProposal) -> None:
        self.proposal = proposal
        self.requests = []

    def propose(self, request, *, progress=None):
        del progress
        self.requests.append(request)
        return self.proposal


class _Evidence:
    def __init__(self) -> None:
        self.events = []

    def record(self, event: str, fields) -> None:
        self.events.append((event, dict(fields)))


class AutoSplitReviewWorkflowTests(unittest.TestCase):
    def test_all_authorized_exposes_registered_chinese_but_not_japanese(self) -> None:
        release = _release()
        config = SenseAutoSplitConfig(
            True,
            frozenset(),
            "http://ollama",
            Path("/hanlp"),
            exposure_mode=AutoSplitExposureMode.ALL_AUTHORIZED,
        )
        exposure = AutoSplitExposurePolicy(config, release)
        chinese = _preview()
        japanese = replace(chinese, language_pack_id="japanese")

        self.assertTrue(
            exposure.decision(
                chinese,
                user_id=999,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            ).enabled
        )
        decision = exposure.decision(
            japanese,
            user_id=999,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )
        self.assertFalse(decision.visible)
        self.assertIs(decision.reason, AutoSplitExposureReason.NOT_CHINESE)

    def test_exposed_chinese_ineligible_previews_are_visible_and_disabled(
        self,
    ) -> None:
        exposure = AutoSplitExposurePolicy(_config(), _release())
        preview = _preview()
        scenarios = (
            (
                replace(preview, options=(preview.options[0],)),
                AutoSplitExposureReason.TOO_FEW_SENSES,
                "at least 2 visible senses; this preview has 1",
            ),
            (
                replace(
                    preview,
                    options=tuple(
                        _option(str(index), index, f"meaning {index}")
                        for index in range(1, 5)
                    ),
                ),
                AutoSplitExposureReason.TOO_MANY_SENSES,
                "at most 3 visible senses; this preview has 4",
            ),
            (
                replace(
                    preview,
                    options=(
                        replace(
                            preview.options[0],
                            pos_key="character",
                            pos_label="Character",
                        ),
                        preview.options[1],
                    ),
                ),
                AutoSplitExposureReason.CHARACTER_POS,
                "does not support Character senses",
            ),
            (
                replace(
                    preview,
                    split_eligibility_code=(
                        SplitEligibilityCode.ALTERNATE_FORM_PATCH
                    ),
                ),
                AutoSplitExposureReason.ALTERNATE_FORM,
                "unavailable for alternate-form updates",
            ),
            (
                replace(preview, term=""),
                AutoSplitExposureReason.INVALID_PREVIEW,
                "invalid or incomplete sense data",
            ),
            (
                replace(
                    preview,
                    options=(
                        preview.options[0],
                        replace(preview.options[1], option_id="one"),
                    ),
                ),
                AutoSplitExposureReason.DUPLICATE_SENSES,
                "duplicate sense identities",
            ),
            (
                replace(
                    preview,
                    options=(
                        _option("one", 1, "same meaning"),
                        _option("two", 2, "same meaning"),
                    ),
                ),
                AutoSplitExposureReason.DUPLICATE_SENSES,
                "duplicate sense identities",
            ),
        )

        for candidate, expected_reason, expected_copy in scenarios:
            with self.subTest(reason=expected_reason):
                decision = exposure.decision(
                    candidate,
                    user_id=42,
                    entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
                )

                self.assertIs(decision.state, AutoSplitExposureState.DISABLED)
                self.assertIs(decision.reason, expected_reason)
                self.assertIn(expected_copy, decision.explanation)

    def test_unexposed_users_and_languages_keep_auto_split_hidden(self) -> None:
        release = _release()
        preview = _preview()
        scenarios = (
            (
                AutoSplitExposurePolicy(
                    replace(
                        _config(),
                        enabled=False,
                        exposure_mode=AutoSplitExposureMode.DISABLED,
                    ),
                    release,
                ),
                preview,
                42,
                AutoSplitExposureReason.FEATURE_DISABLED,
            ),
            (
                AutoSplitExposurePolicy(_config(), replace(release, attested=False)),
                preview,
                42,
                AutoSplitExposureReason.POLICY_UNATTESTED,
            ),
            (
                AutoSplitExposurePolicy(_config(), release),
                preview,
                7,
                AutoSplitExposureReason.USER_NOT_ALLOWED,
            ),
            (
                AutoSplitExposurePolicy(_config(), release),
                replace(preview, language_pack_id="japanese"),
                42,
                AutoSplitExposureReason.NOT_CHINESE,
            ),
        )

        for exposure, candidate, user_id, expected_reason in scenarios:
            with self.subTest(reason=expected_reason):
                decision = exposure.decision(
                    candidate,
                    user_id=user_id,
                    entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
                )

                self.assertIs(decision.state, AutoSplitExposureState.HIDDEN)
                self.assertIs(decision.reason, expected_reason)
                self.assertFalse(decision.visible)
                self.assertEqual(decision.explanation, "")

    def test_existing_family_is_disabled_for_add_but_available_for_rebuild(
        self,
    ) -> None:
        exposure = AutoSplitExposurePolicy(_config(), _release())
        preview = replace(
            _preview(),
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="base",
                        label="Noun",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )

        add_decision = exposure.decision(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )
        rebuild_decision = exposure.decision(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
        )

        self.assertIs(add_decision.state, AutoSplitExposureState.DISABLED)
        self.assertIs(
            add_decision.reason,
            AutoSplitExposureReason.EXISTING_ADD_FAMILY,
        )
        self.assertIn(
            "`/edit` → `Rebuild Card` → `Choose Senses`",
            add_decision.explanation,
        )
        self.assertTrue(rebuild_decision.enabled)

    def test_local_exposure_uses_typed_alternate_form_gate(self) -> None:
        release = _release()
        exposure = AutoSplitExposurePolicy(_config(), release)
        preview = replace(
            _preview(),
            disabled_reason="arbitrary user-facing wording",
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )

        self.assertIs(
            exposure.decision(
                preview,
                user_id=42,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            ).state,
            AutoSplitExposureState.DISABLED,
        )
        self.assertTrue(
            exposure.decision(
                replace(
                    preview,
                    split_eligibility_code=SplitEligibilityCode.ELIGIBLE,
                ),
                user_id=42,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            ).enabled
        )

    def test_ready_proposal_maps_to_existing_selection_without_anki_boundary(self) -> None:
        release = _release()
        preview = _preview()
        proposal = _ready_proposal(preview, release)
        provider = _Provider(proposal)
        evidence = _Evidence()
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=provider,
            release=release,
            evidence_sink=evidence,
        )

        result = workflow.propose(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )

        self.assertTrue(result.ready)
        self.assertIsNotNone(result.selection)
        assert result.selection is not None
        self.assertEqual(result.selection.selected_option_ids, ("one", "two"))
        self.assertTrue(result.selection.complete)
        self.assertEqual(
            {
                (candidate.example_source, candidate.example_flag)
                for candidate in result.selection.selected_examples.values()
            },
            {("corpus", "UNPC")},
        )
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(evidence.events, [])

    def test_old_advanced_preview_cannot_run_for_current_beginner_profile(self) -> None:
        release = _release()
        preview = _preview()
        provider = _Provider(_ready_proposal(preview, release))
        workflow = AutoSplitReviewWorkflow(
            profile=replace(_profile(), example_difficulty="beginner"),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=provider, release=release, evidence_sink=_Evidence(),
        )
        for entrypoint in AutoSplitReviewEntryPoint:
            with self.subTest(entrypoint=entrypoint):
                with self.assertRaises(PermissionError):
                    workflow.propose(preview, user_id=42, entrypoint=entrypoint)
        self.assertEqual(provider.requests, [])

    def test_confirmed_event_contains_only_content_free_identity(self) -> None:
        release = _release()
        preview = _preview()
        request = auto_split_request(preview)
        proposal = _ready_proposal(preview, release)
        evidence = _Evidence()
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=_Provider(proposal),
            release=release,
            evidence_sink=evidence,
        )
        result = workflow.propose(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )

        workflow.record_confirmed(
            result.provenance,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            active_sense_count=2,
            suspended_sense_count=0,
            omitted_sense_count=0,
        )

        event, fields = evidence.events[-1]
        self.assertEqual(event, "auto_split_confirmed")
        self.assertEqual(fields["active_sense_count"], 2)
        self.assertEqual(fields["suspended_sense_count"], 0)
        self.assertEqual(fields["omitted_sense_count"], 0)
        self.assertNotIn(preview.term, repr(fields))
        self.assertEqual(request.language_pack_id, "chinese")

    def test_request_and_review_cover_every_visible_cross_pos_sense(self) -> None:
        release = _release()
        preview = replace(
            _preview(),
            options=(
                _singleton_option("verb", "verb meaning"),
                _singleton_option("noun", "noun meaning", pos_label="noun"),
            ),
        )
        request = auto_split_request(preview)
        proposal = _ready_proposal(preview, release)
        provider = _Provider(proposal)
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=provider,
            release=release,
            evidence_sink=_Evidence(),
        )

        result = workflow.propose(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )

        self.assertEqual(
            tuple(sense.definition for sense in request.senses),
            ("verb meaning", "noun meaning"),
        )
        self.assertEqual(tuple(sense.preview_order for sense in request.senses), (0, 1))
        self.assertEqual(provider.requests, [request])
        assert result.selection is not None
        self.assertEqual(result.selection.selected_option_ids, ("verb", "noun"))
        self.assertTrue(result.selection.complete)
        self.assertEqual(result.provenance.suggestion_count, 2)

    def test_exposure_accepts_two_visible_cross_pos_singletons(self) -> None:
        release = _release()
        preview = replace(
            _preview(),
            options=(
                _singleton_option("noun", "noun meaning", pos_label="noun"),
                _singleton_option("verb", "verb meaning", pos_label="verb"),
            ),
        )
        provider = _Provider(_ready_proposal(preview, release))
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=provider,
            release=release,
            evidence_sink=_Evidence(),
        )

        self.assertTrue(
            workflow.exposure.decision(
                preview,
                user_id=42,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            ).enabled
        )
        self.assertTrue(
            workflow.propose(
                preview,
                user_id=42,
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            ).ready
        )

    def test_partial_ready_result_maps_unmatched_sense_to_needs_review(self) -> None:
        release = _release()
        preview = _preview()
        request = auto_split_request(preview)
        complete = _ready_proposal(preview, release)
        proposal = replace(
            complete,
            suggestions=(complete.suggestions[0],),
            abstentions=(
                AutoSplitSenseAbstention(
                    request.senses[1].sense_id,
                    AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
                    (
                        AutoSplitReviewCandidate(
                            sentence="fallback sentence",
                            translation="fallback translation",
                            source_id="general",
                            source_label="UNPC",
                            source_ref="fallback-ref",
                            example_source="corpus",
                            example_flag="UNPC",
                            matched_target=preview.term,
                            candidate_rank=1,
                            reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                        ),
                    ),
                ),
            ),
        )
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=_Provider(proposal),
            release=release,
            evidence_sink=_Evidence(),
        )

        result = workflow.propose(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )

        self.assertTrue(result.reviewable)
        assert result.selection is not None
        self.assertEqual(result.selection.selected_option_ids, ("one",))
        self.assertEqual(
            tuple(entry.disposition for entry in result.dispositions),
            (
                AutoSplitSenseDisposition.ACTIVE,
                AutoSplitSenseDisposition.NEEDS_REVIEW,
            ),
        )
        self.assertEqual(
            result.dispositions[1].reason_code,
            AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
        )
        self.assertEqual(len(result.review_candidates), 1)
        fallback = result.review_candidates[0]
        self.assertEqual(fallback.option_id, "two")
        self.assertEqual(fallback.example.text, "fallback sentence")
        self.assertEqual(fallback.example.translation, "fallback translation")
        self.assertEqual(fallback.example.source_label, "UNPC")
        self.assertEqual(fallback.example.example_source, "corpus")
        self.assertEqual(fallback.example.example_flag, "UNPC")
        self.assertEqual(fallback.example.difficulty_note, "")

        for sentence, should_label in (
            ("我每天都喝粥。", False),
            ("他雖然一直強調包容的重要性，卻始終無法接受那些與自己不同的意見。", True),
        ):
            with self.subTest(sentence=sentence):
                beginner_proposal = replace(proposal, abstentions=(replace(
                    proposal.abstentions[0], review_candidates=(replace(
                        proposal.abstentions[0].review_candidates[0], sentence=sentence
                    ),),
                ),))
                beginner = auto_split_review_result(
                    preview, auto_split_request(preview), beginner_proposal,
                    example_difficulty="beginner",
                )
                candidate = beginner.review_candidates[0]
                self.assertEqual(bool(candidate.example.difficulty_note), should_label)
                self.assertEqual(candidate.reason_code, AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO)

    def test_zero_content_match_remains_reviewable_with_per_sense_reasons(self) -> None:
        release = _release()
        preview = _preview()
        request = auto_split_request(preview)
        proposal = replace(
            _ready_proposal(preview, release),
            status=AutoSplitProposalStatus.ABSTAINED,
            suggestions=(),
            abstentions=tuple(
                AutoSplitSenseAbstention(
                    sense.sense_id,
                    AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                )
                for sense in request.senses
            ),
        )
        workflow = AutoSplitReviewWorkflow(
            profile=_profile(),
            exposure=AutoSplitExposurePolicy(_config(), release),
            provider=_Provider(proposal),
            release=release,
            evidence_sink=_Evidence(),
        )

        result = workflow.propose(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
        )

        self.assertTrue(result.reviewable)
        self.assertFalse(result.ready)
        assert result.selection is not None
        self.assertEqual(result.selection.selected_option_ids, ())
        self.assertEqual(
            tuple(entry.option_id for entry in result.dispositions),
            ("one", "two"),
        )
        self.assertTrue(
            all(
                entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
                for entry in result.dispositions
            )
        )


def _release():
    return replace(
        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
        attested=True,
        hanlp_analyzer_identity="hanlp-test",
        hanlp_artifact_sha256="a" * 64,
        corpus_release_id="b" * 64,
    )


def _config() -> SenseAutoSplitConfig:
    return SenseAutoSplitConfig(
        True,
        frozenset({42}),
        "http://ollama",
        Path("/hanlp"),
        exposure_mode=AutoSplitExposureMode.ALLOWLIST,
    )


def _ready_proposal(preview, release) -> AutoSplitProposal:
    request = auto_split_request(preview)
    return AutoSplitProposal(
        AutoSplitProposalStatus.READY,
        tuple(
            AutoSplitExampleSuggestion(
                sense_id=sense.sense_id,
                sentence=f"sentence {index}",
                translation=f"translation {index}",
                source_id="general",
                source_label="UNPC",
                source_ref=f"source-{index}",
                example_source="corpus",
                example_flag="UNPC",
                matched_target=preview.term,
                gate_codes=release.required_gates,
            )
            for index, sense in enumerate(request.senses, 1)
        ),
        (),
        release.policy_version,
        release.model_name,
        release.model_digest,
        release.hanlp_analyzer_identity,
        release.hanlp_artifact_sha256,
        release.corpus_release_id,
    )


def _profile() -> StudyProfile:
    return StudyProfile(
        "profile",
        "Chinese",
        "runtime",
        "Deck",
        "Model",
        language_pack_id="chinese",
        card_template_id="template",
        owner_user_id=42,
    )


def _preview() -> SelectiveAddPreview:
    return SelectiveAddPreview(
        raw_term="term",
        term="term",
        primary="term",
        secondary="",
        matched_term="term",
        entries=(),
        seed_definitions=(),
        seed_pronunciation="",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=(
            _option("one", 1, "first meaning"),
            _option("two", 2, "second meaning"),
        ),
        language_pack_id="chinese",
        card_template_id="template",
    )


def _option(option_id: str, sense_index: int, definition: str) -> SelectiveSenseOption:
    return SelectiveSenseOption(
        option_id,
        0,
        sense_index,
        "noun",
        "noun",
        definition,
        "dictionary",
        "term",
        (),
        "base",
        f"base:s{sense_index}",
    )


def _singleton_option(
    option_id: str,
    definition: str,
    *,
    pos_label: str = "verb",
) -> SelectiveSenseOption:
    return SelectiveSenseOption(
        option_id,
        1,
        0,
        pos_label,
        pos_label,
        definition,
        "dictionary",
        "term",
        (),
        f"{option_id}:base",
        f"{option_id}:base",
    )


if __name__ == "__main__":
    unittest.main()

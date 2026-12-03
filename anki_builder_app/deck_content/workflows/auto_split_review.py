"""Read-only mapping from Auto-Split proposals to editable card selections."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.eligibility import request_eligibility_reason
from anki_builder_app.content.auto_split.identity import sense_identity
from anki_builder_app.content.auto_split.models import (
    AUTO_SPLIT_CONTENT_ABSTENTION_REASONS,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
    AutoSplitRequest,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.policy_release import AutoSplitPolicyRelease
from anki_builder_app.content.auto_split.ports import (
    AutoSplitPolicyEvidenceSink,
    SenseAutoSplitProvider,
)
from anki_builder_app.content.auto_split.validation import validate_proposal
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    SplitEligibilityCode,
    validated_option_pronunciation,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.content.examples.readability import chinese_beginner_fit


AUTO_SPLIT_EXAMPLE_SOURCE_FILTER = "auto-split"


class AutoSplitReviewEntryPoint(StrEnum):
    """User-visible workflow that requested one recommendation."""

    ADD_CARD = "add_card"
    REBUILD_CARD = "rebuild_card"


class AutoSplitExposureState(StrEnum):
    """Closed presentation state for the local Auto-Split control."""

    HIDDEN = "hidden"
    DISABLED = "disabled"
    ENABLED = "enabled"


class AutoSplitExposureReason(StrEnum):
    """Closed reason behind one local Auto-Split exposure decision."""

    FEATURE_DISABLED = "feature_disabled"
    POLICY_UNATTESTED = "policy_unattested"
    USER_NOT_ALLOWED = "user_not_allowed"
    NOT_CHINESE = "not_chinese"
    BEGINNER_PROFILE = "beginner_profile"
    EXISTING_ADD_FAMILY = "existing_add_family"
    TOO_FEW_SENSES = "too_few_senses"
    TOO_MANY_SENSES = "too_many_senses"
    CHARACTER_POS = "character_pos"
    ALTERNATE_FORM = "alternate_form"
    INVALID_PREVIEW = "invalid_preview"
    DUPLICATE_SENSES = "duplicate_senses"


@dataclass(frozen=True, slots=True)
class AutoSplitExposureDecision:
    """Typed local decision used to render one Auto-Split control."""

    state: AutoSplitExposureState
    reason: AutoSplitExposureReason | None = None
    explanation: str = ""

    def __post_init__(self) -> None:
        if self.state is AutoSplitExposureState.ENABLED:
            if self.reason is not None or self.explanation:
                raise ValueError("enabled Auto-Split exposure cannot carry a reason")
            return
        if not isinstance(self.reason, AutoSplitExposureReason):
            raise ValueError("unavailable Auto-Split exposure requires a closed reason")
        if self.state is AutoSplitExposureState.DISABLED and not self.explanation.strip():
            raise ValueError("disabled Auto-Split exposure requires an explanation")
        if self.state is AutoSplitExposureState.HIDDEN and self.explanation:
            raise ValueError("hidden Auto-Split exposure cannot carry an explanation")

    @property
    def visible(self) -> bool:
        """Return whether Discord should render the Auto-Split control."""

        return self.state is not AutoSplitExposureState.HIDDEN

    @property
    def enabled(self) -> bool:
        """Return whether Discord should enable the Auto-Split control."""

        return self.state is AutoSplitExposureState.ENABLED


def _hidden_exposure(reason: AutoSplitExposureReason) -> AutoSplitExposureDecision:
    return AutoSplitExposureDecision(AutoSplitExposureState.HIDDEN, reason)


def _disabled_exposure(
    reason: AutoSplitExposureReason,
    explanation: str,
) -> AutoSplitExposureDecision:
    return AutoSplitExposureDecision(
        AutoSplitExposureState.DISABLED,
        reason,
        explanation,
    )


@dataclass(frozen=True, slots=True)
class AutoSplitReviewProvenance:
    """Content-free proposal identity retained until explicit confirmation."""

    policy_version: str
    model_name: str
    model_digest: str
    analyzer_identity: str
    analyzer_artifact_sha256: str
    corpus_release_id: str
    suggestion_count: int
    abstention_count: int
    abstention_reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AutoSplitReviewResult:
    """Validated proposal projected onto the current preview option ids."""

    proposal_status: AutoSplitProposalStatus
    selection: SelectiveSenseSelection | None
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...]
    provenance: AutoSplitReviewProvenance
    review_candidates: tuple[AutoSplitReviewCandidateOption, ...] = ()

    @property
    def ready(self) -> bool:
        return self.proposal_status is AutoSplitProposalStatus.READY

    @property
    def reviewable(self) -> bool:
        """Return whether the content partition can be shown for disposition review."""

        return self.proposal_status in {
            AutoSplitProposalStatus.READY,
            AutoSplitProposalStatus.ABSTAINED,
        }


@dataclass(frozen=True, slots=True)
class AutoSplitExposurePolicy:
    """Memory-only gate used while constructing long-lived Discord views."""

    config: SenseAutoSplitConfig
    release: AutoSplitPolicyRelease

    def decision(
        self,
        preview: SelectiveAddPreview,
        *,
        user_id: int | None,
        entrypoint: AutoSplitReviewEntryPoint,
    ) -> AutoSplitExposureDecision:
        """Return a local visibility decision without external work."""

        if not isinstance(entrypoint, AutoSplitReviewEntryPoint):
            raise ValueError("Auto-Split exposure requires a closed entry point")
        if (
            not self.config.enabled
            or self.config.exposure_mode is AutoSplitExposureMode.DISABLED
        ):
            return _hidden_exposure(AutoSplitExposureReason.FEATURE_DISABLED)
        if not self.release.attested:
            return _hidden_exposure(AutoSplitExposureReason.POLICY_UNATTESTED)
        if not self.config.allows_user(user_id):
            return _hidden_exposure(AutoSplitExposureReason.USER_NOT_ALLOWED)
        if preview.language_pack_id.strip().casefold() != "chinese":
            return _hidden_exposure(AutoSplitExposureReason.NOT_CHINESE)
        if preview.example_difficulty == "beginner":
            return _hidden_exposure(AutoSplitExposureReason.BEGINNER_PROFILE)
        if (
            entrypoint is AutoSplitReviewEntryPoint.ADD_CARD
            and preview.has_existing_cards
        ):
            return _disabled_exposure(
                AutoSplitExposureReason.EXISTING_ADD_FAMILY,
                "Review Auto-Split supports new families only. Update existing split "
                "senses manually, or use `/edit` → `Rebuild Card` → `Choose Senses` "
                "for an unsplit family.",
            )
        try:
            option_ids = tuple(option.option_id.strip() for option in preview.options)
        except (AttributeError, TypeError):
            option_ids = ()
        if len(option_ids) != len(preview.options) or any(
            not value for value in option_ids
        ):
            return _disabled_exposure(
                AutoSplitExposureReason.INVALID_PREVIEW,
                "Review Auto-Split is unavailable because this preview has invalid "
                "or incomplete sense data.",
            )
        if len(option_ids) != len(set(option_ids)):
            return _disabled_exposure(
                AutoSplitExposureReason.DUPLICATE_SENSES,
                "Review Auto-Split is unavailable because this preview contains "
                "duplicate sense identities.",
            )
        try:
            request = auto_split_request(preview)
            eligibility_reason = request_eligibility_reason(request, self.release)
        except (AttributeError, TypeError, ValueError):
            return _disabled_exposure(
                AutoSplitExposureReason.INVALID_PREVIEW,
                "Review Auto-Split is unavailable because this preview has invalid "
                "or incomplete sense data.",
            )
        if eligibility_reason is None:
            return AutoSplitExposureDecision(AutoSplitExposureState.ENABLED)
        if eligibility_reason is AutoSplitReasonCode.NOT_CHINESE:
            return _hidden_exposure(AutoSplitExposureReason.NOT_CHINESE)
        if eligibility_reason is AutoSplitReasonCode.NOT_MULTI_SENSE:
            sense_count = len(request.senses)
            if sense_count < self.release.minimum_reviewed_senses:
                return _disabled_exposure(
                    AutoSplitExposureReason.TOO_FEW_SENSES,
                    "Review Auto-Split requires at least "
                    f"{self.release.minimum_reviewed_senses} visible senses; this "
                    f"preview has {sense_count}.",
                )
            return _disabled_exposure(
                AutoSplitExposureReason.TOO_MANY_SENSES,
                "Review Auto-Split supports at most "
                f"{self.release.maximum_reviewed_senses} visible senses; this "
                f"preview has {sense_count}.",
            )
        reason_and_explanation = {
            AutoSplitReasonCode.CHARACTER_POS_DISABLED: (
                AutoSplitExposureReason.CHARACTER_POS,
                "Review Auto-Split does not support Character senses; choose senses "
                "manually.",
            ),
            AutoSplitReasonCode.ALTERNATE_FORM_PATCH: (
                AutoSplitExposureReason.ALTERNATE_FORM,
                "Review Auto-Split is unavailable for alternate-form updates; "
                "continue manually.",
            ),
            AutoSplitReasonCode.DUPLICATE_SENSE_IDENTITY: (
                AutoSplitExposureReason.DUPLICATE_SENSES,
                "Review Auto-Split is unavailable because this preview contains "
                "duplicate sense identities.",
            ),
            AutoSplitReasonCode.INVALID_REQUEST: (
                AutoSplitExposureReason.INVALID_PREVIEW,
                "Review Auto-Split is unavailable because this preview has invalid "
                "or incomplete sense data.",
            ),
        }.get(eligibility_reason)
        if reason_and_explanation is None:
            return _disabled_exposure(
                AutoSplitExposureReason.INVALID_PREVIEW,
                "Review Auto-Split is unavailable because this preview has invalid "
                "or incomplete sense data.",
            )
        return _disabled_exposure(*reason_and_explanation)


@dataclass(frozen=True, slots=True)
class AutoSplitReviewWorkflow:
    """Authorize proposal identity and map it without performing Anki writes."""

    profile: StudyProfile
    exposure: AutoSplitExposurePolicy
    provider: SenseAutoSplitProvider
    release: AutoSplitPolicyRelease
    evidence_sink: AutoSplitPolicyEvidenceSink

    def propose(
        self,
        preview: SelectiveAddPreview,
        *,
        user_id: int | None,
        entrypoint: AutoSplitReviewEntryPoint,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitReviewResult:
        if preview.language_pack_id != self.profile.language_pack_id:
            raise ValueError("the preview language no longer matches the active profile")
        if preview.card_template_id != self.profile.card_template_id:
            raise ValueError("the preview template no longer matches the active profile")
        if self.profile.example_difficulty == "beginner":
            raise PermissionError("Review Auto-Split requires an Advanced example profile")
        if not self.exposure.decision(
            preview,
            user_id=user_id,
            entrypoint=entrypoint,
        ).enabled:
            raise PermissionError("Review Auto-Split is unavailable for this preview")
        request = auto_split_request(preview)
        proposal = validate_proposal(
            request,
            self.provider.propose(request, progress=progress),
            self.release,
        )
        return auto_split_review_result(
            preview, request, proposal,
            example_difficulty=self.profile.example_difficulty,
        )

    def record_confirmed(
        self,
        provenance: AutoSplitReviewProvenance,
        *,
        user_id: int | None,
        entrypoint: AutoSplitReviewEntryPoint,
        active_sense_count: int,
        suspended_sense_count: int,
        omitted_sense_count: int,
    ) -> None:
        """Record a content-free outcome only after the existing write succeeds."""

        counts = (active_sense_count, suspended_sense_count, omitted_sense_count)
        if any(type(count) is not int or count < 0 for count in counts):
            raise ValueError("confirmed Auto-Split disposition counts are invalid")
        if active_sense_count + suspended_sense_count < 1:
            raise ValueError("confirmed Auto-Split must retain at least one sense")
        if sum(counts) != provenance.suggestion_count + provenance.abstention_count:
            raise ValueError("confirmed Auto-Split counts do not match the review")
        self.evidence_sink.record(
            "auto_split_confirmed",
            (
                ("profile_id", self.profile.profile_id),
                ("language_pack_id", self.profile.language_pack_id),
                ("card_template_id", self.profile.card_template_id),
                ("user_id", user_id or 0),
                ("entrypoint", entrypoint.value),
                ("active_sense_count", active_sense_count),
                ("suspended_sense_count", suspended_sense_count),
                ("omitted_sense_count", omitted_sense_count),
                ("policy_version", provenance.policy_version),
                ("model_digest", provenance.model_digest),
                ("corpus_release_id", provenance.corpus_release_id),
            ),
        )


def auto_split_request(preview: SelectiveAddPreview) -> AutoSplitRequest:
    """Build the content-owned request from typed preview state."""

    return AutoSplitRequest(
        term=preview.term,
        primary=preview.primary,
        secondary=preview.secondary,
        language_pack_id=preview.language_pack_id,
        card_template_id=preview.card_template_id,
        senses=tuple(
            AutoSplitSenseInput(
                sense_id=sense_identity(
                    term=preview.term,
                    part_of_speech=option.pos_label,
                    definition=option.definition,
                    pronunciation=option.pronunciation,
                ),
                part_of_speech=option.pos_label,
                definition=option.definition,
                pronunciation=option.pronunciation,
                preview_order=index,
            )
            for index, option in enumerate(preview.options)
        ),
        alternate_form_patch=(
            preview.split_eligibility_code
            is SplitEligibilityCode.ALTERNATE_FORM_PATCH
        ),
    )


def auto_split_review_result(
    preview: SelectiveAddPreview,
    request: AutoSplitRequest,
    proposal: AutoSplitProposal,
    *,
    example_difficulty: str = "advanced",
) -> AutoSplitReviewResult:
    """Map stable sense identities back to the current immutable preview."""

    option_id_by_sense_id = dict(
        zip(
            (sense.sense_id for sense in request.senses),
            (option.option_id for option in preview.options),
            strict=True,
        )
    )
    provenance = AutoSplitReviewProvenance(
        policy_version=proposal.policy_version,
        model_name=proposal.model_name,
        model_digest=proposal.model_digest,
        analyzer_identity=proposal.analyzer_identity,
        analyzer_artifact_sha256=proposal.analyzer_artifact_sha256,
        corpus_release_id=proposal.corpus_release_id,
        suggestion_count=len(proposal.suggestions),
        abstention_count=len(proposal.abstentions),
        abstention_reason_codes=tuple(
            sorted({value.reason_code.value for value in proposal.abstentions})
        ),
    )
    if proposal.status is AutoSplitProposalStatus.FAILED:
        return AutoSplitReviewResult(proposal.status, None, (), provenance)

    suggestions_by_id = {value.sense_id: value for value in proposal.suggestions}
    abstentions_by_id = {value.sense_id: value for value in proposal.abstentions}
    selected_option_ids: list[str] = []
    examples: list[tuple[str, tuple[SelectiveExampleCandidate, ...]]] = []
    chosen: list[tuple[str, SelectiveExampleCandidate]] = []
    pronunciations: list[tuple[str, str]] = []
    dispositions: list[AutoSplitSenseDispositionEntry] = []
    review_candidates: list[AutoSplitReviewCandidateOption] = []
    for sense in request.senses:
        option_id = option_id_by_sense_id[sense.sense_id]
        option = preview.option_by_id(option_id)
        suggestion = suggestions_by_id.get(sense.sense_id)
        if suggestion is None:
            abstention = abstentions_by_id[sense.sense_id]
            if abstention.reason_code not in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS:
                raise ValueError("reviewable Auto-Split result has an operational reason")
            dispositions.append(
                AutoSplitSenseDispositionEntry(
                    option_id,
                    AutoSplitSenseDisposition.NEEDS_REVIEW,
                    abstention.reason_code,
                )
            )
            for review_candidate in abstention.review_candidates:
                reference_id = hashlib.sha256(
                    review_candidate.source_ref.encode("utf-8")
                ).hexdigest()[:16]
                review_candidates.append(
                    AutoSplitReviewCandidateOption(
                        option_id,
                        SelectiveExampleCandidate(
                            option_id=(
                                f"{option_id}:auto-review:{reference_id}:"
                                f"{review_candidate.candidate_rank}"
                            ),
                            text=review_candidate.sentence,
                            translation=review_candidate.translation,
                            source_label=review_candidate.source_label,
                            source_filter=AUTO_SPLIT_EXAMPLE_SOURCE_FILTER,
                            example_source=review_candidate.example_source,
                            example_flag=review_candidate.example_flag,
                            difficulty_note=(
                                "Best available — this example may be harder than Beginner."
                                if example_difficulty == "beginner"
                                and not chinese_beginner_fit(review_candidate.sentence)
                                else ""
                            ),
                        ),
                        review_candidate.reason_code,
                    )
                )
            continue
        reference_id = hashlib.sha256(
            suggestion.source_ref.encode("utf-8")
        ).hexdigest()[:16]
        candidate = SelectiveExampleCandidate(
            option_id=f"{option_id}:auto:{reference_id}",
            text=suggestion.sentence,
            translation=suggestion.translation,
            source_label=suggestion.source_label,
            source_filter=AUTO_SPLIT_EXAMPLE_SOURCE_FILTER,
            example_source=suggestion.example_source,
            example_flag=suggestion.example_flag,
            difficulty_note=(
                "Best available — this example may be harder than Beginner."
                if example_difficulty == "beginner"
                and not chinese_beginner_fit(suggestion.sentence)
                else ""
            ),
        )
        selected_option_ids.append(option_id)
        examples.append((option_id, (candidate,)))
        chosen.append((option_id, candidate))
        pronunciations.append(
            (option_id, validated_option_pronunciation(option, option.pronunciation))
        )
        dispositions.append(
            AutoSplitSenseDispositionEntry(
                option_id,
                AutoSplitSenseDisposition.ACTIVE,
            )
        )
    selection = SelectiveSenseSelection(
        preview=preview,
        selected_option_ids=tuple(selected_option_ids),
        example_groups=tuple(examples),
        chosen_examples=tuple(chosen),
        pronunciation_selections=tuple(pronunciations),
    )
    return AutoSplitReviewResult(
        proposal.status,
        selection,
        tuple(dispositions),
        provenance,
        tuple(review_candidates),
    )

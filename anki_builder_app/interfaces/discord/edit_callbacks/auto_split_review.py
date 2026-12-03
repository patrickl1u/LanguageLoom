"""Fresh request-scope gateway for Discord Auto-Split callbacks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewEntryPoint,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
    AutoSplitReviewWorkflow,
)
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile


@dataclass(frozen=True, slots=True)
class AutoSplitReviewCallbackGateway:
    """Resolve and reauthorize one long-lived Discord action."""

    container: DiscordAppContainer
    context: DiscordRequestContext

    def propose(
        self,
        preview: SelectiveAddPreview,
        *,
        entrypoint: AutoSplitReviewEntryPoint,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitReviewResult:
        with self.container({DiscordRequestContext: self.context}) as request_container:
            policy = request_container.get(AnkiAccessPolicy)
            profile = request_container.get(StudyProfile)
            policy.ensure_can_write(context=self.context, profile=profile)
            workflow = request_container.get(AutoSplitReviewWorkflow)
            return workflow.propose(
                preview,
                user_id=self.context.user_id,
                entrypoint=entrypoint,
                progress=progress,
            )

    def record_confirmed(
        self,
        provenance: AutoSplitReviewProvenance,
        *,
        entrypoint: AutoSplitReviewEntryPoint,
        active_sense_count: int,
        suspended_sense_count: int,
        omitted_sense_count: int,
    ) -> None:
        with self.container({DiscordRequestContext: self.context}) as request_container:
            workflow = request_container.get(AutoSplitReviewWorkflow)
            workflow.record_confirmed(
                provenance,
                user_id=self.context.user_id,
                entrypoint=entrypoint,
                active_sense_count=active_sense_count,
                suspended_sense_count=suspended_sense_count,
                omitted_sense_count=omitted_sense_count,
            )


def auto_split_review_failure_message(result: AutoSplitReviewResult) -> str:
    """Return one content-free explanation without exposing provider internals."""

    reasons = frozenset(result.provenance.abstention_reason_codes)
    if AutoSplitReasonCode.DEADLINE_EXCEEDED.value in reasons:
        return (
            "Automatic split review timed out. Nothing was changed; "
            "choose senses manually."
        )
    if AutoSplitReasonCode.PROVIDER_BUSY.value in reasons:
        return (
            "Auto-Split is busy with other reviews. Nothing was changed; "
            "try again shortly."
        )
    if AutoSplitReasonCode.NOT_ALLOWED.value in reasons:
        return "Auto-Split is unavailable for this account. Nothing was changed."
    runtime_reasons = {
        AutoSplitReasonCode.CORPUS_UNAVAILABLE.value,
        AutoSplitReasonCode.HANLP_UNAVAILABLE.value,
        AutoSplitReasonCode.OLLAMA_UNAVAILABLE.value,
        AutoSplitReasonCode.CORPUS_IDENTITY_MISMATCH.value,
        AutoSplitReasonCode.HANLP_IDENTITY_MISMATCH.value,
        AutoSplitReasonCode.OLLAMA_IDENTITY_MISMATCH.value,
        AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE.value,
    }
    if reasons & runtime_reasons:
        return "Automatic split review is temporarily unavailable. Nothing was changed."
    return (
        "Automatic split review is unavailable for this selection. "
        "Nothing was changed; choose senses manually."
    )

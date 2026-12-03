from __future__ import annotations

import unittest
from types import SimpleNamespace

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.auto_split.models import (
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewEntryPoint,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
    AutoSplitReviewWorkflow,
)
from anki_builder_app.interfaces.discord.edit_callbacks.auto_split_review import (
    AutoSplitReviewCallbackGateway,
    auto_split_review_failure_message,
)
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile


def _policy():
    return AnkiAccessPolicy(
        SimpleNamespace(user_for_identity=lambda *args: SimpleNamespace(id=1)),
        SimpleNamespace(account_for_user=lambda user_id: SimpleNamespace(
            registration_status="registered", sync_status="succeeded"
        )),
    )


class AutoSplitReviewCallbackGatewayTests(unittest.TestCase):
    def test_each_action_opens_a_fresh_scope_and_rechecks_write_access(self) -> None:
        profile = _profile()
        workflow = _Workflow()
        container = _Container(
            {
                AnkiAccessPolicy: _policy(),
                StudyProfile: profile,
                AutoSplitReviewWorkflow: workflow,
            }
        )
        context = DiscordRequestContext(user_id=42, profile_id="profile")
        gateway = AutoSplitReviewCallbackGateway(container, context)

        def progress(_event) -> None:
            return None

        self.assertEqual(
            gateway.propose(
                "preview",
                entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
                progress=progress,
            ),
            "result",
        )
        gateway.record_confirmed(
            _provenance(),
            entrypoint=AutoSplitReviewEntryPoint.ADD_CARD,
            active_sense_count=1,
            suspended_sense_count=1,
            omitted_sense_count=0,
        )

        self.assertEqual(container.scope_count, 2)
        self.assertEqual(
            workflow.proposals,
            [("preview", 42, AutoSplitReviewEntryPoint.ADD_CARD, progress)],
        )
        self.assertEqual(workflow.confirmations[0][2:5], (1, 1, 0))

    def test_foreign_profile_is_rejected_before_provider_work(self) -> None:
        workflow = _Workflow()
        container = _Container(
            {
                AnkiAccessPolicy: _policy(),
                StudyProfile: _profile(owner_user_id=999),
                AutoSplitReviewWorkflow: workflow,
            }
        )
        gateway = AutoSplitReviewCallbackGateway(
            container,
            DiscordRequestContext(user_id=42, profile_id="profile"),
        )

        with self.assertRaises(PermissionError):
            gateway.propose(
                "preview",
                entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
            )

        self.assertEqual(workflow.proposals, [])

    def test_access_denial_does_not_claim_examples_were_rejected(self) -> None:
        result = AutoSplitReviewResult(
            AutoSplitProposalStatus.FAILED, None, (),
            _provenance(AutoSplitReasonCode.NOT_ALLOWED.value),
        )
        self.assertEqual(auto_split_review_failure_message(result), "Auto-Split is unavailable for this account. Nothing was changed.")
        for reason in (AutoSplitReasonCode.POLICY_UNATTESTED, AutoSplitReasonCode.INVALID_REQUEST):
            result = AutoSplitReviewResult(AutoSplitProposalStatus.FAILED, None, (), _provenance(reason.value))
            self.assertNotIn("examples", auto_split_review_failure_message(result))

    def test_failure_message_is_content_free_and_actionable(self) -> None:
        quality = AutoSplitReviewResult(
            AutoSplitProposalStatus.FAILED,
            None,
            (),
            _provenance(
                AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE.value,
            ),
        )
        deadline = AutoSplitReviewResult(
            AutoSplitProposalStatus.FAILED,
            None,
            (),
            _provenance(AutoSplitReasonCode.DEADLINE_EXCEEDED.value),
        )

        self.assertEqual(
            auto_split_review_failure_message(quality),
            "Automatic split review is temporarily unavailable. Nothing was changed.",
        )
        self.assertNotIn(
            "invalid_provider_response",
            auto_split_review_failure_message(quality),
        )
        self.assertIn("timed out", auto_split_review_failure_message(deadline))


class _Container:
    def __init__(self, values) -> None:
        self.values = values
        self.scope_count = 0

    def __call__(self, context):
        del context
        self.scope_count += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb

    def get(self, dependency):
        return self.values[dependency]


class _Workflow:
    def __init__(self) -> None:
        self.proposals = []
        self.confirmations = []

    def propose(self, preview, *, user_id, entrypoint, progress=None):
        self.proposals.append((preview, user_id, entrypoint, progress))
        return "result"

    def record_confirmed(
        self,
        provenance,
        *,
        user_id,
        entrypoint,
        active_sense_count,
        suspended_sense_count,
        omitted_sense_count,
    ) -> None:
        self.confirmations.append(
            (
                provenance,
                user_id,
                active_sense_count,
                suspended_sense_count,
                omitted_sense_count,
                entrypoint,
            )
        )


def _profile(*, owner_user_id: int = 42) -> StudyProfile:
    return StudyProfile(
        "profile",
        "Chinese",
        "runtime",
        "Deck",
        "Model",
        owner_user_id=owner_user_id,
    )


def _provenance(*reasons: str) -> AutoSplitReviewProvenance:
    return AutoSplitReviewProvenance(
        "policy",
        "model",
        "digest",
        "analyzer",
        "artifact",
        "corpus",
        2,
        len(reasons),
        reasons,
    )


if __name__ == "__main__":
    unittest.main()

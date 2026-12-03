"""Safe write feedback distinguishes readiness from ambiguous write outcomes."""

import hashlib
import logging
import unittest

from anki_builder_app.anki_runtime.errors import (
    AnkiAdmissionTimeoutError,
    AnkiBusyError,
    AnkiRuntimeUnavailableError,
)
from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
)
from anki_builder_app.interfaces.anki_write_errors import (
    AnkiConnectionNotReadyError,
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.deck_content.workflows.dictionary_card_families import DictionaryFamilyConflictError
from anki_builder_app.deck_content.workflows.editing.models import EditMediaUnavailableError


class WriteFailureTests(unittest.TestCase):
    def test_typed_failures_have_safe_actionable_feedback_and_reasons(self):
        private = "private-card-and-credential"
        cases = [
            (EditMediaUnavailableError(), "edit_media_unavailable", "Generate a new preview"),
            (DictionaryFamilyConflictError(private), "dictionary_family_conflict", "Use /edit"),
            (AnkiConnectionNotReadyError(private), "registration_not_ready", "Check /setup"),
            (AnkiAdmissionTimeoutError(private), "admission_timeout", "waiting limit"),
            (BlockingWorkBusyError(private), "write_queue_full", "Anki queue is full"),
            (AnkiBusyError(private), "anki_busy", "still busy"),
            (AnkiRuntimeUnavailableError(private), "anki_unavailable", "currently unavailable"),
            (MutationRecoveryRequiredError(None, message=private), "mutation_recovery_required", "Do not retry"),
            (PermissionError(private), "unknown", "Review the current result"),
            (ValueError(private), "unknown", "Review the current result"),
        ]
        for code in ("sync_worker_active", "mutation_postcondition_pending", private):
            known = code != private
            cases.append((
                PreWriteSyncRetryableError(PreWriteSyncOutcome(
                    PreWriteSyncState.RETRYABLE_FAILURE, error_code=code, error_text=private,
                )),
                "prior_sync_pending" if known else "pre_write_sync_unavailable",
                "earlier change" if known else "before saving",
            ))
        for code in ("account_binding_changed", "mutation_recovery_required", "full_sync_required", private):
            changed = code == "account_binding_changed"
            cases.append((
                PreWriteSyncBlockedError(PreWriteSyncOutcome(
                    PreWriteSyncState.BLOCKED, error_code=code, error_text=private,
                )),
                "account_binding_changed" if changed else "pre_write_recovery_required",
                "start a new Add" if changed else "Do not retry",
            ))
        logger = logging.getLogger("test.write.failure")
        for error, reason, guidance in cases:
            with self.subTest(reason=reason, error=type(error).__name__):
                message = write_failure_message(error)
                self.assertIn(guidance, message)
                self.assertNotIn(private, message)
                with self.assertLogs(logger, "WARNING") as captured:
                    log_write_failure(logger, operation="test_add", error=error, request_id=private)
                text = captured.output[0]
                self.assertIn("reason=" + reason, text)
                self.assertIn("correlation=sha256:" + hashlib.sha256(private.encode()).hexdigest(), text)
                self.assertNotIn(private, text)

    def test_absent_correlation_does_not_invent_an_operation_identity(self):
        logger = logging.getLogger("test.write.failure")
        with self.assertLogs(logger, "WARNING") as captured:
            log_write_failure(logger, operation="test_add", error=ValueError("private"))
        self.assertIn("correlation=unavailable", captured.output[0])

"""Content-free diagnostics and user-facing outcomes for Anki writes."""

from __future__ import annotations

import hashlib
import logging

from anki_builder_app.anki_runtime.errors import (
    AnkiAdmissionTimeoutError,
    AnkiBusyError,
    AnkiRuntimeUnavailableError,
)
from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncRetryableError,
)
from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    DictionaryFamilyConflictError,
)
from anki_builder_app.deck_content.workflows.editing.models import EditMediaUnavailableError


# User guidance belongs to the presentation boundary, not a domain exception's
# historical text. In particular, defined words no longer offer a sound browser.
DICTIONARY_FAMILY_CONFLICT_MESSAGE = (
    "An existing card could belong to more than one dictionary group. "
    "Nothing was saved. Use /edit and Rebuild to choose its group before adding. "
    "You can still inspect the current preview."
)


class AnkiConnectionNotReadyError(PermissionError):
    """The requester has no fully registered personal Anki connection."""


def _failure_reason(error: Exception) -> str:
    """Classify known outcomes without copying arbitrary exception attributes."""

    if isinstance(error, EditMediaUnavailableError):
        return "edit_media_unavailable"
    if isinstance(error, DictionaryFamilyConflictError):
        return "dictionary_family_conflict"
    if isinstance(error, MutationRecoveryRequiredError):
        return "mutation_recovery_required"
    if isinstance(error, AnkiConnectionNotReadyError):
        return "registration_not_ready"
    if isinstance(error, BlockingWorkBusyError):
        return "write_queue_full"
    if isinstance(error, AnkiAdmissionTimeoutError):
        return "admission_timeout"
    if isinstance(error, PreWriteSyncBlockedError):
        if error.outcome.error_code == "account_binding_changed":
            return "account_binding_changed"
        return "pre_write_recovery_required"
    if isinstance(error, PreWriteSyncRetryableError):
        if error.outcome.error_code in {
            "sync_worker_active", "mutation_postcondition_pending",
        }:
            return "prior_sync_pending"
        return "pre_write_sync_unavailable"
    if isinstance(error, AnkiBusyError):
        return "anki_busy"
    if isinstance(error, AnkiRuntimeUnavailableError):
        return "anki_unavailable"
    return "unknown"


def write_failure_message(error: Exception) -> str:
    """Explain coordination failures without exposing provider response bodies."""

    reason = _failure_reason(error)
    if reason == "edit_media_unavailable":
        return "Preview audio is unavailable. Generate a new preview before saving."
    if reason == "dictionary_family_conflict":
        return DICTIONARY_FAMILY_CONFLICT_MESSAGE
    if reason == "mutation_recovery_required":
        return (
            "This card operation requires recovery. Do not retry; "
            "ask an operator to inspect it."
        )
    if reason == "registration_not_ready":
        return (
            "Your Anki connection is not ready. Nothing was saved. "
            "Check /setup and wait for initial synchronization to finish."
        )
    if reason == "write_queue_full":
        return (
            "The Anki queue is full. Wait for an earlier card operation to finish, "
            "then try this request again."
        )
    if reason == "admission_timeout":
        return (
            "The waiting limit for Anki access was reached. "
            "Review any earlier operation before retrying this request."
        )
    if reason == "account_binding_changed":
        return (
            "Your Anki connection or study profile changed. Nothing was saved. "
            "Check /setup and /profile, then start a new Add request."
        )
    if reason == "pre_write_recovery_required":
        return (
            "Anki needs recovery before this request can save. Nothing was saved "
            "by this request. Do not retry; ask an operator to inspect the "
            "earlier operation and preserve any unsynced changes."
        )
    if reason == "prior_sync_pending":
        return (
            "Anki is still synchronizing or verifying an earlier change. "
            "Nothing was saved by this request; try again after it finishes."
        )
    if reason == "pre_write_sync_unavailable":
        return (
            "Anki synchronization could not finish before saving. Nothing was "
            "saved by this request; try again when synchronization is available."
        )
    if reason == "anki_busy":
        return "Anki is still busy. Please retry once the current operation finishes."
    if reason == "anki_unavailable":
        return (
            "Anki is currently unavailable. Please try again when the service is ready."
        )
    return "The card operation could not finish. Review the current result before retrying."


def log_write_failure(
    logger: logging.Logger, *, operation: str, error: Exception,
    request_id: str | None = None,
) -> None:
    """Record a fixed reason and correlation, never card/HTTP data or raw IDs."""

    logger.warning(
        "Anki write failed operation=%s failure_type=%s reason=%s correlation=%s",
        operation,
        type(error).__name__,
        _failure_reason(error),
        "sha256:" + hashlib.sha256(request_id.encode()).hexdigest()
        if request_id else "unavailable",
    )

"""Guarded, resumable cloning of one study target into another user's account."""

from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Iterator, Mapping

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.libs.anki_connect import AnkiClientProtocol
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import (
    SYNC_ACTION_TIMEOUT_SECONDS,
    AnkiUserSyncWorkKind,
)
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)

from .errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationNotFoundError,
    AdministrationValidationError,
)
from .study_target_clone_data import (
    PreparedCloneNote,
    PreparedStudyTargetClone,
    StudyTargetCloneSnapshot,
    build_clone_snapshot,
    extract_local_media_references,
    media_prefix_for_target,
    prepare_clone,
)

_JOURNAL_VERSION = 2
_NOTE_KEY_FIELD = "NoteKey"
_HEX_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAINTENANCE_OWNER_PREFIX = "maintenance:study_target_clone:"


@dataclass(frozen=True, slots=True)
class StudyTargetCloneRequest:
    """Exact operator assertions for one isolated cross-user target clone."""

    source_discord_user_id: int
    destination_discord_user_id: int
    expected_source_profile_name: str
    expected_source_target_id: str
    expected_source_deck_name: str
    expected_source_model_name: str
    expected_source_note_count: int
    expected_source_card_count: int
    expected_destination_profile_name: str
    expected_destination_current_target_id: str
    destination_target_id: str
    destination_display_name: str
    destination_deck_name: str
    expected_destination_model_name: str
    expected_source_media_count: int | None = None
    expected_content_fingerprint: str = ""
    expected_clone_note_count: int | None = None
    expected_clone_card_count: int | None = None
    confirmation: str = ""

    @property
    def required_apply_confirmation(self) -> str:
        return (
            f"CLONE-STUDY-TARGET-{self.source_discord_user_id}-TO-"
            f"{self.destination_discord_user_id}-{self.destination_target_id}"
        )

    @property
    def required_cleanup_confirmation(self) -> str:
        return (
            f"DELETE-CLONED-STUDY-TARGET-{self.destination_discord_user_id}-"
            f"{self.destination_target_id}"
        )


@dataclass(frozen=True, slots=True)
class StudyTargetClonePreflight:
    """Sanitized source and destination inventory for an operator decision."""

    operation: str
    source_app_user_id: int
    destination_app_user_id: int
    source_account_id: str
    destination_account_id: str
    source_profile_name: str
    destination_profile_name: str
    source_target_id: str
    destination_current_target_id: str
    destination_target_id: str
    source_note_count: int
    source_card_count: int
    source_media_count: int
    clone_note_count: int
    clone_card_count: int
    content_fingerprint: str
    clone_fingerprint: str
    required_confirmation: str


@dataclass(frozen=True, slots=True)
class StudyTargetCloneStatus:
    """Durable progress for one apply or cleanup operation."""

    operation: str
    destination_target_id: str
    phase: str
    source_note_count: int
    source_card_count: int
    source_media_count: int
    staged_media_count: int
    cloned_note_count: int
    destination_note_count: int
    destination_card_count: int
    target_enabled: bool
    destination_collection_synced: bool
    media_sync_enqueued: bool
    source_verified_unchanged: bool
    source_matches_journal: bool
    physical_verified: bool
    destination_maintenance: bool
    cleanup_completed: bool


@dataclass(frozen=True, slots=True)
class StudyTargetCloneResult:
    """Successful or resumable apply result."""

    operation: str
    destination_target_id: str
    source_note_count: int
    source_card_count: int
    source_media_count: int
    cloned_note_count: int
    cloned_card_count: int
    content_fingerprint: str
    clone_fingerprint: str
    target_enabled: bool
    destination_collection_synced: bool
    media_sync_enqueued: bool
    source_verified_unchanged: bool


@dataclass(frozen=True, slots=True)
class StudyTargetCloneCleanupResult:
    """Successful cleanup result for the exact canary namespace."""

    operation: str
    destination_target_id: str
    deleted_note_count: int
    deleted_media_count: int
    deleted_deck_count: int
    destination_collection_synced: bool
    media_sync_enqueued: bool
    source_verified_unchanged: bool
    cleanup_completed: bool


@dataclass(frozen=True, slots=True)
class _ResolvedParty:
    discord_user_id: int
    app_user_id: int
    account: AnkiAccount
    target: StudyTarget


@dataclass(frozen=True, slots=True)
class _ResolvedClone:
    source: _ResolvedParty
    destination: _ResolvedParty


@dataclass(frozen=True, slots=True)
class _ResolvedExistingOperation:
    destination: _ResolvedParty


@dataclass(frozen=True, slots=True)
class _Inspection:
    resolved: _ResolvedClone
    source_snapshot: StudyTargetCloneSnapshot
    prepared: PreparedStudyTargetClone
    source_model_fields: tuple[str, ...]


class StudyTargetCloneService:
    """Clone through gateway-fenced sessions without ever mutating the source."""

    def __init__(
        self,
        *,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        audit: AuditEventSink,
        operation_root: Path,
        batch_size: int = 100,
        session_batch_size: int = 1_000,
        progress: Callable[[str, int, int], None] | None = None,
        max_staged_media_bytes: int = 1_536 * 1024 * 1024,
        min_staging_free_bytes: int = 512 * 1024 * 1024,
        disk_usage: Callable[[Path], object] = shutil.disk_usage,
    ) -> None:
        if batch_size < 1 or batch_size > 500:
            raise ValueError("clone batch size must be between 1 and 500")
        if session_batch_size < batch_size or session_batch_size > 5_000:
            raise ValueError(
                "clone session batch size must be between batch size and 5000"
            )
        if max_staged_media_bytes < 1:
            raise ValueError("maximum staged media bytes must be positive")
        if min_staging_free_bytes < 0:
            raise ValueError("minimum staging free bytes cannot be negative")
        self.unit_of_work = unit_of_work
        self.gateway = gateway
        self.audit = audit
        self.operation_root = Path(operation_root)
        self.batch_size = batch_size
        self.session_batch_size = session_batch_size
        self.progress = progress
        self.max_staged_media_bytes = max_staged_media_bytes
        self.min_staging_free_bytes = min_staging_free_bytes
        self.disk_usage = disk_usage

    def preflight(self, request: StudyTargetCloneRequest) -> StudyTargetClonePreflight:
        """Inspect both accounts without synchronizing or mutating either profile."""

        _validate_request(request)
        with self._operation_lock(request, create_directory=True):
            resolved = self._resolve(request, allow_existing_clone_target=False)
            inspection = self._inspect(request, resolved)
            result = self._preflight_result(request, inspection)
            self._audit(
                "administration.study_target_clone.preflighted",
                request,
                details={
                    "source_note_count": result.source_note_count,
                    "source_card_count": result.source_card_count,
                    "source_media_count": result.source_media_count,
                    "content_fingerprint": result.content_fingerprint,
                },
            )
            return result

    def apply(self, request: StudyTargetCloneRequest) -> StudyTargetCloneResult:
        """Run apply and persist a sanitized failure phase on any exception."""

        try:
            return self._apply(request)
        except Exception as exc:
            self._audit_failure("apply", request, exc)
            raise

    def _apply(self, request: StudyTargetCloneRequest) -> StudyTargetCloneResult:
        """Create or resume an isolated clone, then sync only the destination."""

        _validate_request(request)
        if request.confirmation != request.required_apply_confirmation:
            raise AdministrationValidationError("study-target clone confirmation does not match")
        with self._operation_lock(request, create_directory=True):
            journal = self._read_journal(request)
            resolved = self._resolve(
                request,
                allow_existing_clone_target=journal is not None,
            )
            if journal is not None:
                self._assert_journal_envelope(request, journal)
                if journal.get("identity") != _identity_envelope(request, resolved):
                    raise AdministrationConflictError(
                        "clone journal identity no longer matches canonical state"
                    )
                if bool(journal.get("completed")):
                    self._discard_staged_media(request)
                    return self._apply_result(request, journal)
                if bool(journal.get("cleanup_completed")):
                    raise AdministrationConflictError(
                        "cleaned-up clone operations cannot be applied again"
                    )
                if self._finish_committed_publication(request, resolved, journal):
                    self._discard_staged_media(request)
                    return self._apply_result(request, journal)
            inspection = self._inspect(
                request,
                resolved,
                allow_destination_clone=journal is not None,
            )
            if journal is None:
                journal = self._new_journal(request, inspection)
                self._write_journal(request, journal)
            else:
                self._assert_journal(request, inspection, journal)

            self._stage_source_media(request, inspection, journal)
            self._assert_destination_media_capacity(request, journal)
            self._enter_destination_maintenance(
                request,
                resolved,
                allow_registered=not bool(
                    journal.get("destination_maintenance")
                ),
            )
            if not bool(journal.get("destination_maintenance")):
                journal["destination_maintenance"] = True
                self._write_journal(request, journal)
            with self.gateway.open_session(
                self._destination_context(request, resolved, "pre_sync")
            ) as destination:
                self._assert_destination_maintenance_fence(request, resolved)
                if not bool(journal.get("destination_pre_sync_completed")):
                    self._report_progress("destination_pre_sync", 0, 1)
                    destination.sync_collection(
                        include_media=False,
                        timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
                    )
                    journal["destination_pre_sync_completed"] = True
                    journal["phase"] = "pre_sync_completed"
                    self._write_journal(request, journal)
                    self._report_progress("destination_pre_sync", 1, 1)

            self._ensure_disabled_target(request, resolved, journal)
            self._copy_destination(request, inspection, journal)
            cloned_cards = self._verify_destination(
                request,
                inspection,
                journal,
            )
            journal["cloned_card_count"] = cloned_cards
            journal["phase"] = "destination_verified"
            self._write_journal(request, journal)
            self._report_progress(
                "destination_verify",
                len(inspection.prepared.notes),
                len(inspection.prepared.notes),
            )
            self._verify_source_unchanged(request, inspection, journal)
            with self.gateway.open_session(
                self._destination_context(request, resolved, "post_sync")
            ) as destination:
                self._assert_destination_maintenance_fence(request, resolved)
                self._report_progress("destination_post_sync", 0, 1)
                destination.sync_collection(
                    include_media=False,
                    timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
                )
                exported_state = destination.invoke("ankiBuilderExportSyncState")
                journal["destination_collection_synced"] = True
                journal["phase"] = "destination_collection_synced"
                self._write_journal(request, journal)
                self._report_progress("destination_post_sync", 1, 1)
                self._publish_target_and_media_sync(
                    request,
                    resolved,
                    exported_state=exported_state,
                )
            journal["destination_maintenance"] = False
            journal["target_enabled"] = True
            journal["media_sync_enqueued"] = True
            journal["completed"] = True
            journal["phase"] = "completed"
            journal["staged_media"] = {}
            journal["staged_media_bytes"] = 0
            journal["stored_media"] = []
            self._write_journal(request, journal)
            self._discard_staged_media(request)
            result = self._apply_result(request, journal)
            self._audit(
                "administration.study_target_clone.completed",
                request,
                details={
                    "cloned_note_count": result.cloned_note_count,
                    "cloned_card_count": result.cloned_card_count,
                    "source_verified_unchanged": True,
                },
            )
            return result

    def status(self, request: StudyTargetCloneRequest) -> StudyTargetCloneStatus:
        """Return journaled progress without loading either Anki profile."""

        _validate_request(request)
        with self._operation_lock(request, create_directory=False):
            journal = self._read_journal(request)
            if journal is None:
                return StudyTargetCloneStatus(
                    operation="status",
                    destination_target_id=request.destination_target_id,
                    phase="not_started",
                    source_note_count=0,
                    source_card_count=0,
                    source_media_count=0,
                    staged_media_count=0,
                    cloned_note_count=0,
                    destination_note_count=0,
                    destination_card_count=0,
                    target_enabled=False,
                    destination_collection_synced=False,
                    media_sync_enqueued=False,
                    source_verified_unchanged=False,
                    source_matches_journal=False,
                    physical_verified=False,
                    destination_maintenance=False,
                    cleanup_completed=False,
                )
            self._assert_journal_envelope(request, journal)
            resolved = self._resolve_existing_operation(request, journal)
            destination_notes, destination_cards = self._destination_scope_counts(
                request,
                resolved,
            )
            source_matches = False
            try:
                source_resolved = self._resolve(
                    request,
                    allow_existing_clone_target=True,
                )
                with self.gateway.open_session(
                    self._source_context(request, source_resolved)
                ) as source:
                    source_snapshot, _ = self._source_snapshot(
                        replace(
                            request,
                            expected_content_fingerprint="",
                            expected_source_media_count=None,
                            expected_clone_note_count=None,
                            expected_clone_card_count=None,
                        ),
                        source_resolved,
                        source,
                    )
                source_matches = (
                    source_snapshot.content_fingerprint
                    == journal.get("source_content_fingerprint")
                )
            except (AdministrationConflictError, AdministrationNotFoundError):
                source_matches = False
            if bool(journal.get("cleanup_completed")):
                expected_notes = 0
                expected_cards = 0
            else:
                requested_notes = request.expected_clone_note_count
                expected_notes = (
                    requested_notes
                    if requested_notes is not None
                    else len(
                        _mapping_dict(
                            journal.get("cloned_note_ids"),
                            "cloned_note_ids",
                        )
                    )
                )
                requested_cards = request.expected_clone_card_count
                expected_cards = (
                    requested_cards
                    if requested_cards is not None
                    else _nonnegative_int(
                        journal.get("cloned_card_count"),
                        "cloned_card_count",
                    )
                )
            physical_verified = (
                destination_notes == expected_notes
                and destination_cards == expected_cards
                and (
                    bool(journal.get("completed"))
                    or bool(journal.get("cleanup_completed"))
                )
            )
            return _status_from_journal(
                request.destination_target_id,
                journal,
                destination_note_count=destination_notes,
                destination_card_count=destination_cards,
                source_matches_journal=source_matches,
                physical_verified=physical_verified,
            )

    def cleanup(self, request: StudyTargetCloneRequest) -> StudyTargetCloneCleanupResult:
        """Run cleanup and persist a sanitized failure phase on any exception."""

        try:
            return self._cleanup(request)
        except Exception as exc:
            self._audit_failure("cleanup", request, exc)
            raise

    def _cleanup(
        self,
        request: StudyTargetCloneRequest,
    ) -> StudyTargetCloneCleanupResult:
        """Delete only the exact clone namespace and synchronize the destination."""

        _validate_request(request)
        if request.confirmation != request.required_cleanup_confirmation:
            raise AdministrationValidationError("study-target cleanup confirmation does not match")
        if (
            request.expected_clone_note_count is None
            or request.expected_clone_card_count is None
        ):
            raise AdministrationValidationError(
                "cleanup requires exact current destination note and card counts"
            )
        with self._operation_lock(request, create_directory=False):
            journal = self._read_journal(request)
            if journal is None:
                raise AdministrationNotFoundError("study-target clone journal was not found")
            self._assert_journal_envelope(request, journal)
            resolved = self._resolve_existing_operation(request, journal)
            selected = self._selected_target(resolved.destination.app_user_id)
            if selected is not None and selected.target_id == request.destination_target_id:
                raise AdministrationConflictError(
                    "select another study target before cleaning up the clone"
                )
            committed_cleanup = self._finish_committed_cleanup(
                request,
                resolved,
                journal,
            )
            if committed_cleanup is not None:
                return committed_cleanup
            if self._abort_unmutated_clone(request, resolved, journal):
                journal["cleanup_completed"] = True
                journal["completed"] = False
                journal["target_created"] = False
                journal["target_enabled"] = False
                journal["destination_maintenance"] = False
                journal["cloned_note_ids"] = {}
                journal["cloned_card_count"] = 0
                journal["stored_media"] = []
                journal["staged_media"] = {}
                journal["staged_media_bytes"] = 0
                journal["media_sync_enqueued"] = False
                journal["phase"] = "cleanup_completed_without_mutation"
                self._write_journal(request, journal)
                self._discard_staged_media(request)
                result = StudyTargetCloneCleanupResult(
                    operation="cleanup",
                    destination_target_id=request.destination_target_id,
                    deleted_note_count=0,
                    deleted_media_count=0,
                    deleted_deck_count=0,
                    destination_collection_synced=False,
                    media_sync_enqueued=False,
                    source_verified_unchanged=bool(
                        journal.get("source_verified_unchanged")
                    ),
                    cleanup_completed=True,
                )
                self._audit(
                    "administration.study_target_clone.cleaned_up",
                    request,
                    details=asdict(result),
                )
                return result
            deleted_notes, deleted_media, deleted_decks = (
                self._delete_destination_clone(request, resolved, journal)
            )
            journal["cleanup_completed"] = True
            journal["completed"] = False
            journal["target_created"] = False
            journal["target_enabled"] = False
            journal["destination_maintenance"] = False
            journal["cloned_note_ids"] = {}
            journal["cloned_card_count"] = 0
            journal["stored_media"] = []
            journal["staged_media"] = {}
            journal["staged_media_bytes"] = 0
            journal["media_sync_enqueued"] = True
            journal["phase"] = "cleanup_completed"
            journal["deleted_note_count"] = deleted_notes
            journal["deleted_media_count"] = deleted_media
            journal["deleted_deck_count"] = deleted_decks
            self._write_journal(request, journal)
            self._discard_staged_media(request)
            result = StudyTargetCloneCleanupResult(
                operation="cleanup",
                destination_target_id=request.destination_target_id,
                deleted_note_count=deleted_notes,
                deleted_media_count=deleted_media,
                deleted_deck_count=deleted_decks,
                destination_collection_synced=True,
                media_sync_enqueued=True,
                source_verified_unchanged=bool(
                    journal.get("source_verified_unchanged")
                ),
                cleanup_completed=True,
            )
            self._audit(
                "administration.study_target_clone.cleaned_up",
                request,
                details=asdict(result),
            )
            return result

    def _resolve(
        self,
        request: StudyTargetCloneRequest,
        *,
        allow_existing_clone_target: bool,
    ) -> _ResolvedClone:
        with self.unit_of_work.open() as users:
            source_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER, str(request.source_discord_user_id)
            )
            destination_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER, str(request.destination_discord_user_id)
            )
            if source_user is None or destination_user is None:
                raise AdministrationNotFoundError("source or destination Discord user is not registered")
            source_account = users.accounts.account_for_user(source_user.id)
            destination_account = users.accounts.account_for_user(destination_user.id)
            if source_account is None or destination_account is None:
                raise AdministrationNotFoundError("source or destination Anki account was not found")
            _assert_registered_account(source_account, source_user.id, request.expected_source_profile_name)
            _assert_registered_account(
                destination_account,
                destination_user.id,
                request.expected_destination_profile_name,
                allow_maintenance=allow_existing_clone_target,
            )
            if (
                destination_account.registration_status == "maintenance"
                and destination_account.sync_status
                != _clone_maintenance_owner(request)
            ):
                raise AdministrationConflictError(
                    "destination maintenance is owned by another operation"
                )
            source_target = users.targets.target_by_id(request.expected_source_target_id)
            current_target = users.targets.selected_target(destination_user.id)
            clone_target = users.targets.target_by_id(request.destination_target_id)
            if (
                not allow_existing_clone_target
                and users.sync_queue.has_active_lease(destination_user.id)
            ):
                raise AdministrationBusyError(
                    "destination account already has active synchronization work"
                )
        if source_target is None or source_target.app_user_id != source_user.id:
            raise AdministrationNotFoundError("owned source study target was not found")
        _assert_source_target(request, source_target, source_account)
        if current_target is None or current_target.target_id != request.expected_destination_current_target_id:
            raise AdministrationConflictError("destination selected study target does not match")
        if current_target.app_user_id != destination_user.id:
            raise AdministrationConflictError("destination selected target ownership does not match")
        if current_target.anki_account_id != destination_account.account_id:
            raise AdministrationConflictError("destination selected target account does not match")
        if clone_target is not None:
            if not allow_existing_clone_target:
                raise AdministrationConflictError("destination clone target already exists")
            _assert_clone_target(request, clone_target, destination_user.id, destination_account.account_id)
        return _ResolvedClone(
            source=_ResolvedParty(
                request.source_discord_user_id, source_user.id, source_account, source_target
            ),
            destination=_ResolvedParty(
                request.destination_discord_user_id,
                destination_user.id,
                destination_account,
                current_target,
            ),
        )

    def _resolve_existing_operation(
        self,
        request: StudyTargetCloneRequest,
        journal: Mapping[str, object],
    ) -> _ResolvedExistingOperation:
        """Resolve a journaled destination without requiring a live source target."""

        identity = _mapping_dict(journal.get("identity"), "identity")
        with self.unit_of_work.open() as users:
            source_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(request.source_discord_user_id),
            )
            destination_user = users.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(request.destination_discord_user_id),
            )
            if source_user is None or destination_user is None:
                raise AdministrationNotFoundError(
                    "clone journal Discord identity is no longer registered"
                )
            source_account = users.accounts.account_for_user(source_user.id)
            source_target = users.targets.target_by_id(
                request.expected_source_target_id
            )
            destination_account = users.accounts.account_for_user(
                destination_user.id
            )
            current_target = users.targets.selected_target(destination_user.id)
            clone_target = users.targets.target_by_id(request.destination_target_id)

        expected_identity = {
            "source_discord_user_id": request.source_discord_user_id,
            "source_app_user_id": source_user.id,
            "source_profile_name": request.expected_source_profile_name,
            "source_target_id": request.expected_source_target_id,
            "source_deck_name": request.expected_source_deck_name,
            "source_model_name": request.expected_source_model_name,
            "destination_discord_user_id": request.destination_discord_user_id,
            "destination_app_user_id": destination_user.id,
            "destination_profile_name": request.expected_destination_profile_name,
            "destination_current_target_id": (
                request.expected_destination_current_target_id
            ),
            "destination_target_id": request.destination_target_id,
            "destination_deck_name": request.destination_deck_name,
            "destination_model_name": request.expected_destination_model_name,
        }
        if any(identity.get(key) != value for key, value in expected_identity.items()):
            raise AdministrationConflictError(
                "clone journal immutable identity envelope does not match"
            )
        if source_account is not None and (
            source_account.app_user_id != source_user.id
            or source_account.account_id != identity.get("source_account_id")
            or source_account.anki_runtime_id != identity.get("source_runtime_id")
            or source_account.anki_profile_name != identity.get("source_profile_name")
        ):
            raise AdministrationConflictError(
                "surviving source account no longer matches the clone journal"
            )
        if source_target is not None and (
            source_target.app_user_id != source_user.id
            or source_target.anki_account_id != identity.get("source_account_id")
            or source_target.deck_name != identity.get("source_deck_name")
            or source_target.model_name != identity.get("source_model_name")
        ):
            raise AdministrationConflictError(
                "surviving source target no longer matches the clone journal"
            )
        if destination_account is None:
            raise AdministrationNotFoundError(
                "destination Anki account was not found"
            )
        _assert_registered_account(
            destination_account,
            destination_user.id,
            request.expected_destination_profile_name,
            allow_maintenance=True,
        )
        if (
            destination_account.registration_status == "maintenance"
            and destination_account.sync_status
            != _clone_maintenance_owner(request)
        ):
            raise AdministrationConflictError(
                "destination maintenance is owned by another operation"
            )
        if (
            destination_account.account_id
            != identity.get("destination_account_id")
            or destination_account.anki_runtime_id
            != identity.get("destination_runtime_id")
        ):
            raise AdministrationConflictError(
                "destination account no longer matches the clone journal"
            )
        if (
            current_target is None
            or current_target.target_id
            != request.expected_destination_current_target_id
            or current_target.app_user_id != destination_user.id
            or current_target.anki_account_id != destination_account.account_id
        ):
            raise AdministrationConflictError(
                "destination selected target no longer matches the clone journal"
            )
        if clone_target is not None:
            _assert_clone_target(
                request,
                clone_target,
                destination_user.id,
                destination_account.account_id,
            )
        return _ResolvedExistingOperation(
            destination=_ResolvedParty(
                request.destination_discord_user_id,
                destination_user.id,
                destination_account,
                current_target,
            )
        )

    def _inspect(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        *,
        allow_destination_clone: bool = False,
    ) -> _Inspection:
        with self.gateway.open_session(self._source_context(request, resolved)) as source:
            source_snapshot, source_fields = self._source_snapshot(
                request,
                resolved,
                source,
            )
        prepared = prepare_clone(
            source_snapshot,
            destination_target_id=request.destination_target_id,
            destination_deck_root=request.destination_deck_name,
        )
        with self.gateway.open_session(
            self._destination_read_context(request, resolved, "preflight")
        ) as destination:
            destination_models = _string_tuple(destination.invoke("modelNames"), "modelNames")
            if request.expected_destination_model_name not in destination_models:
                raise AdministrationConflictError("destination note model is missing")
            destination_fields = _string_tuple(
                destination.invoke(
                    "modelFieldNames",
                    {"modelName": request.expected_destination_model_name},
                ),
                "modelFieldNames",
            )
            if source_fields != destination_fields:
                raise AdministrationConflictError("source and destination model fields differ")
            decks = _string_tuple(destination.invoke("deckNames"), "deckNames")
            clone_decks = [
                name
                for name in decks
                if _is_deck_within(name, request.destination_deck_name)
            ]
            if clone_decks and not allow_destination_clone:
                raise AdministrationConflictError("destination clone deck already exists")
        return _Inspection(resolved, source_snapshot, prepared, source_fields)

    def _source_snapshot(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        client: AnkiClientProtocol,
    ) -> tuple[StudyTargetCloneSnapshot, tuple[str, ...]]:
        self._assert_source_snapshot_fence(request, resolved)
        models = _string_tuple(client.invoke("modelNames"), "modelNames")
        if request.expected_source_model_name not in models:
            raise AdministrationConflictError("source note model is missing")
        fields = _string_tuple(
            client.invoke(
                "modelFieldNames", {"modelName": request.expected_source_model_name}
            ),
            "modelFieldNames",
        )
        query = (
            f'deck:"{_query_text(request.expected_source_deck_name)}" '
            f'note:"{_query_text(request.expected_source_model_name)}"'
        )
        note_ids = _id_list(client.invoke("findNotes", {"query": query}), "findNotes")
        if len(note_ids) != request.expected_source_note_count:
            raise AdministrationConflictError("source note count does not match")
        note_rows = client.notes_info(note_ids)
        card_ids: list[int] = []
        for row in note_rows:
            card_ids.extend(_id_list(row.get("cards"), "notesInfo cards"))
        if len(card_ids) != request.expected_source_card_count:
            raise AdministrationConflictError("source card count does not match")
        card_rows = client.cards_info(card_ids)
        snapshot = build_clone_snapshot(
            note_rows,
            card_rows,
            source_deck_root=request.expected_source_deck_name,
            note_key_field=_NOTE_KEY_FIELD,
        )
        if snapshot.model_name != request.expected_source_model_name:
            raise AdministrationConflictError("source snapshot model does not match")
        if request.expected_source_media_count is not None and len(snapshot.media_filenames) != request.expected_source_media_count:
            raise AdministrationConflictError("source referenced-media count does not match")
        if request.expected_content_fingerprint and snapshot.content_fingerprint != request.expected_content_fingerprint:
            raise AdministrationConflictError("source content fingerprint does not match")
        return snapshot, fields

    def _preflight_result(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
    ) -> StudyTargetClonePreflight:
        snapshot = inspection.source_snapshot
        return StudyTargetClonePreflight(
            operation="preflight",
            source_app_user_id=inspection.resolved.source.app_user_id,
            destination_app_user_id=inspection.resolved.destination.app_user_id,
            source_account_id=inspection.resolved.source.account.account_id,
            destination_account_id=inspection.resolved.destination.account.account_id,
            source_profile_name=inspection.resolved.source.account.anki_profile_name,
            destination_profile_name=inspection.resolved.destination.account.anki_profile_name,
            source_target_id=request.expected_source_target_id,
            destination_current_target_id=request.expected_destination_current_target_id,
            destination_target_id=request.destination_target_id,
            source_note_count=len(snapshot.notes),
            source_card_count=sum(len(note.cards) for note in snapshot.notes),
            source_media_count=len(snapshot.media_filenames),
            clone_note_count=len(inspection.prepared.notes),
            clone_card_count=sum(len(note.cards) for note in snapshot.notes),
            content_fingerprint=snapshot.content_fingerprint,
            clone_fingerprint=inspection.prepared.content_fingerprint,
            required_confirmation=request.required_apply_confirmation,
        )

    def _pre_sync_destination(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
    ) -> None:
        self._enter_destination_maintenance(
            request,
            resolved,
            allow_registered=True,
        )
        with self.gateway.open_session(
            self._destination_context(request, resolved, "pre_sync")
        ) as client:
            self._assert_destination_maintenance_fence(request, resolved)
            client.sync_collection(
                include_media=False,
                timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
            )

    def _assert_source_snapshot_fence(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
    ) -> None:
        """Revalidate the source envelope after acquiring its runtime lane."""

        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(resolved.source.app_user_id)
            expected_account = resolved.source.account
            if (
                account is None
                or account.account_id != expected_account.account_id
                or account.app_user_id != resolved.source.app_user_id
                or account.anki_runtime_id != expected_account.anki_runtime_id
                or account.anki_profile_name != expected_account.anki_profile_name
                or account.registration_payload_json
                != expected_account.registration_payload_json
                or account.registration_status != "registered"
            ):
                raise AdministrationConflictError(
                    "source Anki account changed before collection inspection"
                )
            target = users.targets.target_by_id(
                request.expected_source_target_id
            )
            if target != resolved.source.target:
                raise AdministrationConflictError(
                    "source study target changed before collection inspection"
                )
            self._assert_user_mutation_fence(
                users,
                resolved.source.app_user_id,
                subject="source",
            )

    @staticmethod
    def _assert_user_mutation_fence(
        users: CanonicalUnitOfWork,
        app_user_id: int,
        *,
        subject: str,
    ) -> None:
        """Reject work that could replay or obscure physical Anki mutations."""

        if users.sync_queue.has_active_lease(app_user_id):
            raise AdministrationBusyError(
                f"{subject} synchronization is active"
            )
        if users.mutation_outcomes.has_unresolved_for_user(app_user_id):
            raise AdministrationBusyError(
                f"{subject} has an unresolved Anki mutation"
            )
        if users.sync_queue.has_unfinished_mutation_recovery(app_user_id):
            raise AdministrationBusyError(
                f"{subject} Anki mutation recovery is unfinished"
            )

    @staticmethod
    def _assert_destination_account_envelope(
        account: AnkiAccount | None,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        *,
        allowed_statuses: frozenset[str],
    ) -> AnkiAccount:
        expected = resolved.destination.account
        if account is None:
            raise AdministrationNotFoundError(
                "destination Anki account disappeared during clone"
            )
        if (
            account.account_id != expected.account_id
            or account.app_user_id != resolved.destination.app_user_id
            or account.anki_runtime_id != expected.anki_runtime_id
            or account.anki_profile_name != expected.anki_profile_name
            or account.registration_payload_json
            != expected.registration_payload_json
        ):
            raise AdministrationConflictError(
                "destination Anki account changed during clone"
            )
        if account.registration_status not in allowed_statuses:
            raise AdministrationConflictError(
                "destination account maintenance fence was lost"
            )
        if (
            account.registration_status == "maintenance"
            and account.sync_status != _clone_maintenance_owner(request)
        ):
            raise AdministrationConflictError(
                "destination maintenance is owned by another operation"
            )
        return account

    @staticmethod
    def _assert_destination_selection(
        users: CanonicalUnitOfWork,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
    ) -> None:
        selected = users.targets.selected_target(
            resolved.destination.app_user_id
        )
        if (
            selected is None
            or selected.target_id
            != request.expected_destination_current_target_id
            or selected.app_user_id != resolved.destination.app_user_id
            or selected.anki_account_id
            != resolved.destination.account.account_id
        ):
            raise AdministrationConflictError(
                "destination target selection changed during clone"
            )

    def _assert_destination_maintenance_fence(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
    ) -> None:
        """Require the exact maintenance envelope while its lane is held."""

        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset({"maintenance"}),
            )
            self._assert_destination_selection(users, request, resolved)
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )

    def _enter_destination_maintenance(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        *,
        allow_registered: bool,
    ) -> None:
        """Acquire this clone's canonical fence before opening its runtime lane."""

        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            allowed_statuses = {"maintenance"}
            if allow_registered:
                allowed_statuses.add("registered")
            account = self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset(allowed_statuses),
            )
            self._assert_destination_selection(users, request, resolved)
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )
            if account.registration_status != "maintenance":
                users.accounts.upsert_account(
                    replace(
                        account,
                        registration_status="maintenance",
                        sync_status=_clone_maintenance_owner(request),
                        last_sync_error="",
                    )
                )

    def _stage_source_media(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
        journal: dict[str, Any],
    ) -> None:
        staged = _mapping_dict(journal.get("staged_media"), "staged_media")
        staged_bytes = _staged_media_bytes(staged)
        if staged_bytes > self.max_staged_media_bytes:
            raise AdministrationConflictError(
                "staged media exceeds the configured byte limit"
            )
        mappings = {
            item.source_filename: item.destination_filename
            for item in inspection.prepared.media_name_map
        }
        media_dir = self._operation_directory(request) / "media"
        media_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _secure_directory(media_dir)
        filenames = inspection.source_snapshot.media_filenames
        with self.gateway.open_session(
            self._source_context(request, inspection.resolved)
        ) as client:
            current_before, fields_before = self._source_snapshot(
                request,
                inspection.resolved,
                client,
            )
        if (
            current_before.content_fingerprint
            != inspection.source_snapshot.content_fingerprint
            or fields_before != inspection.source_model_fields
        ):
            raise AdministrationConflictError(
                "source collection changed before media staging"
            )
        for session_start in range(0, len(filenames), self.session_batch_size):
            session_filenames = filenames[
                session_start : session_start + self.session_batch_size
            ]
            with self.gateway.open_session(
                self._source_context(request, inspection.resolved)
            ) as client:
                for batch_start in range(0, len(session_filenames), 25):
                    batch_filenames = session_filenames[batch_start : batch_start + 25]
                    missing_or_invalid = tuple(
                        source_filename
                        for source_filename in batch_filenames
                        if not (
                            isinstance(staged.get(source_filename), dict)
                            and self._staged_file_valid(
                                media_dir,
                                staged[source_filename],
                                mappings[source_filename],
                            )
                        )
                    )
                    batch_content = _retrieve_media_batch(client, missing_or_invalid)
                    for source_filename in batch_filenames:
                        if source_filename not in batch_content:
                            continue
                        destination_filename = mappings[source_filename]
                        existing = staged.get(source_filename)
                        content = batch_content[source_filename]
                        content_sha256 = hashlib.sha256(content).hexdigest()
                        if isinstance(existing, dict) and (
                            existing.get("sha256") != content_sha256
                            or existing.get("size") != len(content)
                            or existing.get("destination_filename")
                            != destination_filename
                        ):
                            raise AdministrationConflictError(
                                "source media changed since it was staged"
                            )
                        existing_size = (
                            existing.get("size", 0)
                            if isinstance(existing, dict)
                            else 0
                        )
                        if not isinstance(existing_size, int) or isinstance(
                            existing_size, bool
                        ):
                            existing_size = 0
                        projected_bytes = (
                            staged_bytes - existing_size + len(content)
                        )
                        self._assert_staging_write_capacity(
                            media_dir,
                            projected_total=projected_bytes,
                            next_write_bytes=len(content),
                        )
                        path = media_dir / destination_filename
                        _write_bytes_durable(path, content)
                        staged[source_filename] = {
                            "destination_filename": destination_filename,
                            "sha256": content_sha256,
                            "size": len(content),
                        }
                        staged_bytes = projected_bytes
            journal["staged_media"] = staged
            journal["staged_media_bytes"] = staged_bytes
            journal["phase"] = "staging_media"
            self._write_journal(request, journal)
            self._report_progress(
                "source_media",
                min(session_start + len(session_filenames), len(filenames)),
                len(filenames),
            )
        with self.gateway.open_session(
            self._source_context(request, inspection.resolved)
        ) as client:
            current_after, fields_after = self._source_snapshot(
                request,
                inspection.resolved,
                client,
            )
        if (
            current_after.content_fingerprint
            != inspection.source_snapshot.content_fingerprint
            or fields_after != inspection.source_model_fields
        ):
            raise AdministrationConflictError(
                "source collection changed during media staging"
            )
        journal["phase"] = "media_staged"
        journal["planned_media_bytes"] = staged_bytes
        self._write_journal(request, journal)
        self._report_progress("source_media", len(filenames), len(filenames))

    @staticmethod
    def _staged_file_valid(
        media_dir: Path,
        record: Mapping[str, object],
        destination_filename: str,
    ) -> bool:
        if record.get("destination_filename") != destination_filename:
            return False
        sha256 = record.get("sha256")
        size = record.get("size")
        if not isinstance(sha256, str) or not _HEX_SHA256_RE.fullmatch(sha256):
            return False
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            return False
        path = media_dir / destination_filename
        if not path.is_file() or path.stat().st_size != size:
            return False
        return _sha256_file(path) == sha256

    def _assert_staging_write_capacity(
        self,
        path: Path,
        *,
        projected_total: int,
        next_write_bytes: int,
    ) -> None:
        if projected_total > self.max_staged_media_bytes:
            raise AdministrationConflictError(
                "staged media exceeds the configured byte limit"
            )
        free_bytes = _disk_free_bytes(self.disk_usage(path))
        if free_bytes - next_write_bytes < self.min_staging_free_bytes:
            raise AdministrationConflictError(
                "staging media would violate the configured filesystem reserve"
            )

    def _assert_destination_media_capacity(
        self,
        request: StudyTargetCloneRequest,
        journal: dict[str, Any],
    ) -> None:
        planned_bytes = _nonnegative_int(
            journal.get("planned_media_bytes"),
            "planned_media_bytes",
        )
        free_bytes = _disk_free_bytes(
            self.disk_usage(self._operation_directory(request))
        )
        if free_bytes - planned_bytes < self.min_staging_free_bytes:
            raise AdministrationConflictError(
                "destination media copy would violate the configured filesystem reserve"
            )
        journal["staging_capacity_checked"] = True
        journal["staging_free_bytes_at_check"] = free_bytes
        journal["staging_required_reserve_bytes"] = self.min_staging_free_bytes
        journal["staging_max_media_bytes"] = self.max_staged_media_bytes
        self._write_journal(request, journal)

    def _ensure_disabled_target(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        journal: dict[str, Any],
    ) -> None:
        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset({"maintenance"}),
            )
            self._assert_destination_selection(users, request, resolved)
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )
            existing = users.targets.target_by_id(request.destination_target_id)
            if existing is None:
                users.targets.upsert_target(
                    _clone_target(
                        request,
                        source=resolved.source.target,
                        destination_app_user_id=resolved.destination.app_user_id,
                        destination_account_id=resolved.destination.account.account_id,
                        enabled=False,
                    )
                )
            else:
                _assert_clone_target(
                    request,
                    existing,
                    resolved.destination.app_user_id,
                    resolved.destination.account.account_id,
                )
                if existing.enabled and not bool(journal.get("completed")):
                    raise AdministrationConflictError("incomplete clone target is unexpectedly enabled")
        journal["target_created"] = True
        journal["phase"] = "target_created_disabled"
        self._write_journal(request, journal)

    def _copy_destination(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
        journal: dict[str, Any],
    ) -> None:
        staged = _mapping_dict(journal.get("staged_media"), "staged_media")
        stored = set(_string_list(journal.get("stored_media"), "stored_media"))
        cloned = _mapping_dict(journal.get("cloned_note_ids"), "cloned_note_ids")
        media_dir = self._operation_directory(request) / "media"
        with self.gateway.open_session(
            self._destination_context(request, inspection.resolved, "create_decks")
        ) as client:
            self._assert_destination_maintenance_fence(
                request,
                inspection.resolved,
            )
            destination_decks = sorted(
                {note.destination_deck_name for note in inspection.prepared.notes},
                key=lambda value: (value.count("::"), value),
            )
            for deck_name in destination_decks:
                created = client.invoke("createDeck", {"deck": deck_name})
                if not isinstance(created, int) or isinstance(created, bool):
                    raise AdministrationConflictError(
                        "Anki returned an invalid createDeck result"
                    )

        media_mappings = inspection.prepared.media_name_map
        planned_media_names = {
            mapping.destination_filename for mapping in media_mappings
        }
        media_prefix = f"{media_prefix_for_target(request.destination_target_id)}_"
        for session_start in range(
            0,
            len(media_mappings),
            self.session_batch_size,
        ):
            session_mappings = media_mappings[
                session_start : session_start + self.session_batch_size
            ]
            with self.gateway.open_session(
                self._destination_context(request, inspection.resolved, "copy_media")
            ) as client:
                self._assert_destination_maintenance_fence(
                    request,
                    inspection.resolved,
                )
                existing_names = set(
                    _string_tuple(
                        client.invoke(
                            "getMediaFilesNames",
                            {"pattern": f"{media_prefix}*"},
                        ),
                        "getMediaFilesNames",
                    )
                )
                if not existing_names.issubset(planned_media_names):
                    raise AdministrationConflictError(
                        "destination contains unexpected clone-prefixed media"
                    )
                existing_mappings = [
                    mapping
                    for mapping in session_mappings
                    if mapping.destination_filename in existing_names
                ]
                for batch_start in range(0, len(existing_mappings), 25):
                    existing_batch = existing_mappings[
                        batch_start : batch_start + 25
                    ]
                    content_by_name = _retrieve_media_batch(
                        client,
                        tuple(
                            mapping.destination_filename
                            for mapping in existing_batch
                        ),
                    )
                    for mapping in existing_batch:
                        record = staged.get(mapping.source_filename)
                        content = content_by_name[mapping.destination_filename]
                        if (
                            not isinstance(record, dict)
                            or hashlib.sha256(content).hexdigest()
                            != record.get("sha256")
                            or len(content) != record.get("size")
                        ):
                            raise AdministrationConflictError(
                                "destination clone media exists with different content"
                            )
                missing_entries: list[tuple[str, Path, Mapping[str, object]]] = []
                for mapping in session_mappings:
                    record = staged.get(mapping.source_filename)
                    if not isinstance(record, dict) or not self._staged_file_valid(
                        media_dir,
                        record,
                        mapping.destination_filename,
                    ):
                        raise AdministrationConflictError(
                            "staged media integrity check failed"
                        )
                    if mapping.destination_filename not in existing_names:
                        missing_entries.append(
                            (
                                mapping.destination_filename,
                                media_dir / mapping.destination_filename,
                                record,
                            )
                        )
                _store_media_batches(client, missing_entries)
                for mapping in session_mappings:
                    stored.add(mapping.destination_filename)
            journal["stored_media"] = sorted(stored)
            journal["phase"] = "copying_media"
            self._write_journal(request, journal)
            self._report_progress(
                "destination_media",
                min(session_start + len(session_mappings), len(media_mappings)),
                len(media_mappings),
            )

        notes = inspection.prepared.notes
        for session_start in range(0, len(notes), self.session_batch_size):
            session_notes = notes[
                session_start : session_start + self.session_batch_size
            ]
            with self.gateway.open_session(
                self._destination_context(request, inspection.resolved, "copy_notes")
            ) as client:
                self._assert_destination_maintenance_fence(
                    request,
                    inspection.resolved,
                )
                destination_index = self._destination_note_index(
                    request,
                    client,
                    expected_notes=notes,
                )
                for batch_start in range(0, len(session_notes), self.batch_size):
                    batch = session_notes[
                        batch_start : batch_start + self.batch_size
                    ]
                    missing: list[PreparedCloneNote] = []
                    for note in batch:
                        existing = destination_index.get(note.note_key)
                        journal_id = cloned.get(str(note.source_note_id))
                        if journal_id is not None:
                            if existing != journal_id:
                                raise AdministrationConflictError(
                                    "journaled clone note no longer matches destination NoteKey"
                                )
                        elif existing is not None:
                            cloned[str(note.source_note_id)] = existing
                        else:
                            missing.append(note)
                    if missing:
                        result = client.add_notes(
                            [note.add_note_payload() for note in missing]
                        )
                        if len(result) != len(missing) or any(
                            note_id is None for note_id in result
                        ):
                            raise AdministrationConflictError(
                                "Anki rejected one or more clone notes"
                            )
                        for note, destination_id in zip(
                            missing,
                            result,
                            strict=True,
                        ):
                            assert destination_id is not None
                            destination_index[note.note_key] = destination_id
                            cloned[str(note.source_note_id)] = destination_id
            journal["cloned_note_ids"] = cloned
            journal["phase"] = "copying_notes"
            self._write_journal(request, journal)
            self._report_progress(
                "destination_notes",
                min(session_start + len(session_notes), len(notes)),
                len(notes),
            )

    def _destination_note_index(
        self,
        request: StudyTargetCloneRequest,
        client: AnkiClientProtocol,
        *,
        expected_notes: tuple[PreparedCloneNote, ...],
    ) -> dict[str, int]:
        query = (
            f'deck:"{_query_text(request.destination_deck_name)}"'
        )
        note_ids = _id_list(client.invoke("findNotes", {"query": query}), "findNotes")
        rows = client.notes_info(note_ids)
        expected = {note.note_key: note for note in expected_notes}
        result: dict[str, int] = {}
        for row in rows:
            note_id = _positive_int(row.get("noteId"), "notesInfo noteId")
            if row.get("modelName") != request.expected_destination_model_name:
                raise AdministrationConflictError(
                    "destination clone note model does not match"
                )
            fields = row.get("fields")
            if not isinstance(fields, Mapping):
                raise AdministrationConflictError("destination note fields are invalid")
            raw_key = fields.get(_NOTE_KEY_FIELD)
            if not isinstance(raw_key, Mapping) or not isinstance(raw_key.get("value"), str):
                raise AdministrationConflictError("destination clone note is missing NoteKey")
            note_key = str(raw_key["value"])
            if not note_key:
                raise AdministrationConflictError("destination clone NoteKey is blank")
            if note_key in result:
                raise AdministrationConflictError("destination clone contains duplicate NoteKeys")
            planned = expected.get(note_key)
            if planned is None:
                raise AdministrationConflictError(
                    "destination clone contains an unexpected NoteKey"
                )
            actual_fields: dict[str, str] = {}
            for name, raw_field in fields.items():
                if (
                    not isinstance(name, str)
                    or not isinstance(raw_field, Mapping)
                    or not isinstance(raw_field.get("value"), str)
                ):
                    raise AdministrationConflictError(
                        "destination clone note fields are invalid"
                    )
                actual_fields[name] = str(raw_field["value"])
            planned_fields = dict(planned.fields)
            raw_tags = row.get("tags")
            if not isinstance(raw_tags, list) or any(
                not isinstance(tag, str) for tag in raw_tags
            ):
                raise AdministrationConflictError(
                    "destination clone note tags are invalid"
                )
            if actual_fields != planned_fields or set(raw_tags) != set(planned.tags):
                raise AdministrationConflictError(
                    "destination NoteKey exists with different clone content"
                )
            result[note_key] = note_id
        return result

    def _verify_destination(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
        journal: dict[str, Any],
        client: AnkiClientProtocol | None = None,
    ) -> int:
        session = (
            nullcontext(client)
            if client is not None
            else self.gateway.open_session(
                self._destination_context(request, inspection.resolved, "verify")
            )
        )
        with session as client:
            index = self._destination_note_index(
                request,
                client,
                expected_notes=inspection.prepared.notes,
            )
            expected_keys = {note.note_key for note in inspection.prepared.notes}
            if set(index) != expected_keys:
                raise AdministrationConflictError("destination clone NoteKey set does not match source")
            cloned = _mapping_dict(journal.get("cloned_note_ids"), "cloned_note_ids")
            expected_mapping = {
                str(note.source_note_id): index[note.note_key]
                for note in inspection.prepared.notes
            }
            if cloned != expected_mapping:
                journal["cloned_note_ids"] = expected_mapping
                self._write_journal(request, journal)
            rows = client.notes_info(list(index.values()))
            card_ids = [card_id for row in rows for card_id in _id_list(row.get("cards"), "notesInfo cards")]
            expected_cards = request.expected_clone_card_count
            if expected_cards is None:
                expected_cards = sum(len(note.cards) for note in inspection.source_snapshot.notes)
            if len(card_ids) != expected_cards:
                raise AdministrationConflictError("destination clone card count does not match")
            cards = client.cards_info(card_ids)
            expected_note_ids = set(index.values())
            source_card_counts = {
                note.source_note_id: len(note.cards)
                for note in inspection.source_snapshot.notes
            }
            expected_cards_by_note = {
                index[note.note_key]: (
                    note.destination_deck_name,
                    source_card_counts[note.source_note_id],
                )
                for note in inspection.prepared.notes
            }
            observed_card_ids: set[int] = set()
            observed_counts_by_note: dict[int, int] = {}
            for row in cards:
                card_id = _positive_int(row.get("cardId"), "cardsInfo cardId")
                note_values = [row[key] for key in ("note", "noteId") if key in row]
                normalized_note_ids = {
                    _positive_int(value, "cardsInfo note id") for value in note_values
                }
                if len(normalized_note_ids) != 1:
                    raise AdministrationConflictError(
                        "destination cardsInfo note ownership is invalid"
                    )
                note_id = next(iter(normalized_note_ids))
                deck_name = row.get("deckName")
                model_name = row.get("modelName")
                expected_deck, _ = expected_cards_by_note.get(note_id, (None, 0))
                if (
                    note_id not in expected_note_ids
                    or deck_name != expected_deck
                    or model_name != request.expected_destination_model_name
                ):
                    raise AdministrationConflictError(
                        "destination card escaped the expected clone model or deck root"
                    )
                observed_card_ids.add(card_id)
                observed_counts_by_note[note_id] = (
                    observed_counts_by_note.get(note_id, 0) + 1
                )
            if observed_card_ids != set(card_ids):
                raise AdministrationConflictError(
                    "destination cardsInfo did not match the clone card ids"
                )
            if any(
                observed_counts_by_note.get(note_id, 0) != expected_count
                for note_id, (_, expected_count) in expected_cards_by_note.items()
            ):
                raise AdministrationConflictError(
                    "destination per-note card count does not match the clone plan"
                )
            return len(card_ids)

    def _verify_source_unchanged(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
        journal: dict[str, Any],
    ) -> None:
        with self.gateway.open_session(self._source_context(request, inspection.resolved)) as source:
            current, fields = self._source_snapshot(
                request,
                inspection.resolved,
                source,
            )
        if fields != inspection.source_model_fields or current.content_fingerprint != inspection.source_snapshot.content_fingerprint:
            raise AdministrationConflictError("source collection changed during clone operation")
        journal["source_verified_unchanged"] = True
        journal["phase"] = "source_verified_unchanged"
        self._write_journal(request, journal)
        self._report_progress("source_verify", len(current.notes), len(current.notes))

    def _sync_destination_after_clone(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
    ) -> object:
        with self.gateway.open_session(
            self._destination_context(request, resolved, "post_sync")
        ) as client:
            self._assert_destination_maintenance_fence(request, resolved)
            client.sync_collection(
                include_media=False,
                timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
            )
            return client.invoke("ankiBuilderExportSyncState")

    def _publish_target_and_media_sync(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        *,
        exported_state: object,
    ) -> None:
        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            account = self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset({"maintenance"}),
            )
            self._assert_destination_selection(users, request, resolved)
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )
            users.targets.upsert_target(
                _clone_target(
                    request,
                    source=resolved.source.target,
                    destination_app_user_id=resolved.destination.app_user_id,
                    destination_account_id=resolved.destination.account.account_id,
                    enabled=True,
                )
            )
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="registered",
                    sync_status="media_pending",
                    last_sync_error="",
                    registration_payload_json=_json_text(exported_state),
                )
            )
            users.sync_queue.enqueue(
                app_user_id=resolved.destination.app_user_id,
                profile_count=1,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )

    def _delete_destination_clone(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        journal: dict[str, Any],
    ) -> tuple[int, int, int]:
        prefix = f"{media_prefix_for_target(request.destination_target_id)}_"
        self._enter_cleanup_maintenance(request, resolved)
        journal["destination_maintenance"] = True
        journal["phase"] = "cleanup_maintenance"
        self._write_journal(request, journal)
        with self.gateway.open_session(
            self._destination_context(request, resolved, "cleanup")
        ) as client:
            self._assert_destination_maintenance_fence(request, resolved)
            note_ids = _id_list(
                client.invoke(
                    "findNotes",
                    {"query": f'deck:"{_query_text(request.destination_deck_name)}"'},
                ),
                "findNotes",
            )
            initial_note_ids_raw = journal.get("cleanup_initial_note_ids")
            if initial_note_ids_raw is None:
                if len(note_ids) != request.expected_clone_note_count:
                    raise AdministrationConflictError(
                        "destination cleanup note count does not match the assertion"
                    )
                card_count = _validated_deck_scope_card_count(
                    client,
                    note_ids,
                    deck_root=request.destination_deck_name,
                    model_name=request.expected_destination_model_name,
                )
                if card_count != request.expected_clone_card_count:
                    raise AdministrationConflictError(
                        "destination cleanup card count does not match the assertion"
                    )
                initial_note_ids = list(note_ids)
                journal["cleanup_initial_note_ids"] = initial_note_ids
                journal["cleanup_initial_card_count"] = card_count
                journal["cleanup_deleted_note_ids"] = []
                self._write_journal(request, journal)
            else:
                initial_note_ids = _id_list(
                    initial_note_ids_raw,
                    "cleanup journal",
                )
                if (
                    len(initial_note_ids) != request.expected_clone_note_count
                    or _nonnegative_int(
                        journal.get("cleanup_initial_card_count"),
                        "cleanup_initial_card_count",
                    )
                    != request.expected_clone_card_count
                    or not set(note_ids).issubset(initial_note_ids)
                ):
                    raise AdministrationConflictError(
                        "destination cleanup scope changed after deletion began"
                    )
                _validated_deck_scope_card_count(
                    client,
                    note_ids,
                    deck_root=request.destination_deck_name,
                    model_name=request.expected_destination_model_name,
                )
            original_note_ids = [
                _positive_int(value, "journaled destination note id")
                for value in _mapping_dict(
                    journal.get("cloned_note_ids"),
                    "cloned_note_ids",
                ).values()
            ]
            surviving_original_rows = client.notes_info(original_note_ids)
            surviving_original_ids = [
                _positive_int(row.get("noteId"), "notesInfo noteId")
                for row in surviving_original_rows
            ]
            if not set(surviving_original_ids).issubset(note_ids):
                raise AdministrationConflictError(
                    "an original clone note escaped the canary deck scope"
                )
            _validated_deck_scope_card_count(
                client,
                surviving_original_ids,
                deck_root=request.destination_deck_name,
                model_name=request.expected_destination_model_name,
            )
            planned_media_names = tuple(
                _string_list(
                    journal.get("planned_destination_media_names"),
                    "planned_destination_media_names",
                )
            )
            current_media_before_delete = _string_tuple(
                client.invoke("getMediaFilesNames", {"pattern": f"{prefix}*"}),
                "getMediaFilesNames",
            )
            if not set(current_media_before_delete).issubset(planned_media_names):
                raise AdministrationConflictError(
                    "destination contains unexpected clone-prefixed media"
                )
            outside_references = _referenced_media_outside_scope(client, note_ids)
            shared_media = set(current_media_before_delete) & outside_references
            if shared_media:
                raise AdministrationConflictError(
                    "clone media is referenced outside the canary deck scope"
                )
            for start in range(0, len(note_ids), self.batch_size):
                batch = note_ids[start : start + self.batch_size]
                client.delete_notes(batch)
                deleted_note_ids = set(
                    _id_list(
                        journal.get("cleanup_deleted_note_ids"),
                        "cleanup deleted notes",
                    )
                )
                deleted_note_ids.update(batch)
                journal["cleanup_deleted_note_ids"] = sorted(deleted_note_ids)
                self._write_journal(request, journal)
                self._report_progress(
                    "cleanup_notes",
                    min(start + len(batch), len(note_ids)),
                    len(note_ids),
                )
            current_media_names = _string_tuple(
                client.invoke("getMediaFilesNames", {"pattern": f"{prefix}*"}),
                "getMediaFilesNames",
            )
            initial_media_names_raw = journal.get("cleanup_initial_media_names")
            if initial_media_names_raw is None:
                if not set(current_media_names).issubset(planned_media_names):
                    raise AdministrationConflictError(
                        "destination clone media set exceeds the journal manifest"
                    )
                initial_media_names = current_media_names
                journal["cleanup_initial_media_names"] = list(initial_media_names)
                journal["cleanup_deleted_media_names"] = []
                self._write_journal(request, journal)
            else:
                initial_media_names = tuple(
                    _string_list(
                        initial_media_names_raw,
                        "cleanup_initial_media_names",
                    )
                )
                if not set(current_media_names).issubset(initial_media_names):
                    raise AdministrationConflictError(
                        "destination clone media changed after cleanup began"
                    )
            deleted_media_names = set(
                _string_list(
                    journal.get("cleanup_deleted_media_names"),
                    "cleanup_deleted_media_names",
                )
            )
            pending_media_deletes = 0
            for filename in current_media_names:
                if not filename.startswith(prefix):
                    raise AdministrationConflictError("Anki returned media outside the clone prefix")
                client.invoke("deleteMediaFile", {"filename": filename})
                deleted_media_names.add(filename)
                pending_media_deletes += 1
                if pending_media_deletes >= self.batch_size:
                    journal["cleanup_deleted_media_names"] = sorted(
                        deleted_media_names
                    )
                    self._write_journal(request, journal)
                    self._report_progress(
                        "cleanup_media",
                        len(deleted_media_names),
                        len(initial_media_names),
                    )
                    pending_media_deletes = 0
            journal["cleanup_deleted_media_names"] = sorted(deleted_media_names)
            self._write_journal(request, journal)
            self._report_progress(
                "cleanup_media",
                len(deleted_media_names),
                len(initial_media_names),
            )
            deck_names = sorted(
                (
                    name
                    for name in _string_tuple(client.invoke("deckNames"), "deckNames")
                    if _is_deck_within(name, request.destination_deck_name)
                ),
                key=lambda value: (-value.count("::"), value),
            )
            if journal.get("cleanup_initial_deck_names") is None:
                journal["cleanup_initial_deck_names"] = list(deck_names)
                self._write_journal(request, journal)
            if deck_names:
                client.invoke("deleteDecks", {"decks": deck_names, "cardsToo": False})
            remaining = _id_list(
                client.invoke(
                    "findNotes",
                    {"query": f'deck:"{_query_text(request.destination_deck_name)}"'},
                ),
                "findNotes",
            )
            if remaining:
                raise AdministrationConflictError("clone notes remain after cleanup")
            self._report_progress("cleanup_sync", 0, 1)
            client.sync_collection(
                include_media=False,
                timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
            )
            exported_state = client.invoke("ankiBuilderExportSyncState")
            journal["cleanup_collection_synced"] = True
            journal["phase"] = "cleanup_collection_synced"
            self._write_journal(request, journal)
            self._report_progress("cleanup_sync", 1, 1)
            self._delete_target_and_enqueue_media(
                request,
                resolved,
                exported_state=exported_state,
            )
        return (
            len(initial_note_ids),
            len(initial_media_names),
            len(deck_names),
        )

    def _enter_cleanup_maintenance(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
    ) -> None:
        """Fence operations and disable selection before physical deletion."""

        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            account = self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset({"registered", "maintenance"}),
            )
            self._assert_destination_selection(users, request, resolved)
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )
            clone_target = users.targets.target_by_id(request.destination_target_id)
            if clone_target is not None:
                _assert_clone_target(
                    request,
                    clone_target,
                    resolved.destination.app_user_id,
                    resolved.destination.account.account_id,
                )
                users.targets.upsert_target(replace(clone_target, enabled=False))
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="maintenance",
                    sync_status=_clone_maintenance_owner(request),
                    last_sync_error="",
                )
            )

    def _abort_unmutated_clone(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        journal: Mapping[str, object],
    ) -> bool:
        """Release maintenance without sync when pre-sync failed before writes."""

        if (
            bool(journal.get("target_created"))
            or _string_list(journal.get("stored_media"), "stored_media")
            or _mapping_dict(journal.get("cloned_note_ids"), "cloned_note_ids")
            or request.expected_clone_note_count != 0
            or request.expected_clone_card_count != 0
        ):
            return False
        prefix = f"{media_prefix_for_target(request.destination_target_id)}_"
        self._enter_cleanup_maintenance(request, resolved)
        with self.gateway.open_session(
            self._destination_context(request, resolved, "abort_unmutated")
        ) as client:
            self._assert_destination_maintenance_fence(request, resolved)
            note_ids = _id_list(
                client.invoke(
                    "findNotes",
                    {
                        "query": (
                            f'deck:"{_query_text(request.destination_deck_name)}"'
                        )
                    },
                ),
                "findNotes",
            )
            media_names = _string_tuple(
                client.invoke("getMediaFilesNames", {"pattern": f"{prefix}*"}),
                "getMediaFilesNames",
            )
            deck_names = [
                name
                for name in _string_tuple(client.invoke("deckNames"), "deckNames")
                if _is_deck_within(name, request.destination_deck_name)
            ]
            if note_ids or media_names or deck_names:
                return False
            with self.unit_of_work.open() as users:
                account = users.accounts.account_for_user(
                    resolved.destination.app_user_id
                )
                account = self._assert_destination_account_envelope(
                    account,
                    request,
                    resolved,
                    allowed_statuses=frozenset({"maintenance"}),
                )
                self._assert_destination_selection(users, request, resolved)
                self._assert_user_mutation_fence(
                    users,
                    resolved.destination.app_user_id,
                    subject="destination",
                )
                users.targets.delete_targets((request.destination_target_id,))
                users.accounts.upsert_account(
                    replace(
                        account,
                        registration_status="registered",
                        sync_status=str(
                            journal.get("destination_prior_sync_status")
                            or "succeeded"
                        ),
                        last_sync_error=str(
                            journal.get("destination_prior_sync_error") or ""
                        ),
                    )
                )
        return True

    def _delete_target_and_enqueue_media(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        *,
        exported_state: object,
    ) -> None:
        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            account = self._assert_destination_account_envelope(
                account,
                request,
                resolved,
                allowed_statuses=frozenset({"maintenance"}),
            )
            self._assert_user_mutation_fence(
                users,
                resolved.destination.app_user_id,
                subject="destination",
            )
            self._assert_destination_selection(users, request, resolved)
            users.targets.delete_targets((request.destination_target_id,))
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="registered",
                    sync_status="media_pending",
                    last_sync_error="",
                    registration_payload_json=_json_text(exported_state),
                )
            )
            users.sync_queue.enqueue(
                app_user_id=resolved.destination.app_user_id,
                profile_count=0,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )

    def _selected_target(self, app_user_id: int) -> StudyTarget | None:
        with self.unit_of_work.open() as users:
            return users.targets.selected_target(app_user_id)

    def _destination_scope_counts(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
    ) -> tuple[int, int]:
        with self.gateway.open_session(
            self._destination_read_context(request, resolved, "status")
        ) as client:
            note_ids = _id_list(
                client.invoke(
                    "findNotes",
                    {
                        "query": (
                            f'deck:"{_query_text(request.destination_deck_name)}"'
                        )
                    },
                ),
                "findNotes",
            )
            card_count = _validated_deck_scope_card_count(
                client,
                note_ids,
                deck_root=request.destination_deck_name,
                model_name=request.expected_destination_model_name,
            )
        return len(note_ids), card_count

    def _finish_committed_publication(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
        journal: dict[str, Any],
    ) -> bool:
        """Recover a crash after the atomic publication but before journal fsync."""

        with self.unit_of_work.open() as users:
            target = users.targets.target_by_id(request.destination_target_id)
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            has_media_job = users.sync_queue.has_media_job_for_reconciliation(
                resolved.destination.app_user_id
            )
        if target is None or not target.enabled:
            return False
        _assert_clone_target(
            request,
            target,
            resolved.destination.app_user_id,
            resolved.destination.account.account_id,
        )
        if not (
            bool(journal.get("destination_collection_synced"))
            and bool(journal.get("source_verified_unchanged"))
        ):
            raise AdministrationConflictError(
                "clone target was enabled before destination verification completed"
            )
        if (
            account is None
            or account.registration_status != "registered"
            or account.sync_status
            not in {"media_pending", "succeeded", "media_failed"}
            or not has_media_job
        ):
            raise AdministrationConflictError(
                "enabled clone target is missing its atomic media publication state"
            )
        journal["target_enabled"] = True
        journal["media_sync_enqueued"] = True
        journal["destination_maintenance"] = False
        journal["completed"] = True
        journal["phase"] = "completed"
        journal["staged_media"] = {}
        journal["staged_media_bytes"] = 0
        journal["stored_media"] = []
        self._write_journal(request, journal)
        return True

    def _finish_committed_cleanup(
        self,
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        journal: dict[str, Any],
    ) -> StudyTargetCloneCleanupResult | None:
        """Reconcile a cleanup DB commit that preceded its journal checkpoint."""

        if not bool(journal.get("cleanup_collection_synced")):
            return None
        with self.unit_of_work.open() as users:
            target = users.targets.target_by_id(request.destination_target_id)
            account = users.accounts.account_for_user(
                resolved.destination.app_user_id
            )
            has_media_job = users.sync_queue.has_media_job_for_reconciliation(
                resolved.destination.app_user_id
            )
        if target is not None:
            return None
        if (
            account is None
            or account.registration_status != "registered"
            or account.sync_status
            not in {"media_pending", "succeeded", "media_failed"}
            or not has_media_job
        ):
            return None
        prefix = f"{media_prefix_for_target(request.destination_target_id)}_"
        with self.gateway.open_session(
            self._destination_read_context(request, resolved, "cleanup_reconcile")
        ) as client:
            note_ids = _id_list(
                client.invoke(
                    "findNotes",
                    {
                        "query": (
                            f'deck:"{_query_text(request.destination_deck_name)}"'
                        )
                    },
                ),
                "findNotes",
            )
            media_names = _string_tuple(
                client.invoke("getMediaFilesNames", {"pattern": f"{prefix}*"}),
                "getMediaFilesNames",
            )
            deck_names = [
                name
                for name in _string_tuple(client.invoke("deckNames"), "deckNames")
                if _is_deck_within(name, request.destination_deck_name)
            ]
        if note_ids or media_names or deck_names:
            raise AdministrationConflictError(
                "committed cleanup state does not match the physical clone scope"
            )
        deleted_notes = len(
            _id_list(
                journal.get("cleanup_initial_note_ids"),
                "cleanup initial notes",
            )
        )
        deleted_media = len(
            _string_list(
                journal.get("cleanup_initial_media_names"),
                "cleanup initial media",
            )
        )
        deleted_decks = len(
            _string_list(
                journal.get("cleanup_initial_deck_names"),
                "cleanup initial decks",
            )
        )
        journal["cleanup_completed"] = True
        journal["completed"] = False
        journal["target_created"] = False
        journal["target_enabled"] = False
        journal["destination_maintenance"] = False
        journal["cloned_note_ids"] = {}
        journal["cloned_card_count"] = 0
        journal["stored_media"] = []
        journal["staged_media"] = {}
        journal["staged_media_bytes"] = 0
        journal["media_sync_enqueued"] = True
        journal["phase"] = "cleanup_completed"
        journal["deleted_note_count"] = deleted_notes
        journal["deleted_media_count"] = deleted_media
        journal["deleted_deck_count"] = deleted_decks
        self._write_journal(request, journal)
        self._discard_staged_media(request)
        return StudyTargetCloneCleanupResult(
            operation="cleanup",
            destination_target_id=request.destination_target_id,
            deleted_note_count=deleted_notes,
            deleted_media_count=deleted_media,
            deleted_deck_count=deleted_decks,
            destination_collection_synced=True,
            media_sync_enqueued=True,
            source_verified_unchanged=bool(
                journal.get("source_verified_unchanged")
            ),
            cleanup_completed=True,
        )

    @staticmethod
    def _source_context(
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone,
    ) -> AnkiOperationContext:
        source = resolved.source
        return AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name="study_target_clone_source_read",
            runtime_id=source.account.anki_runtime_id,
            profile_name=source.account.anki_profile_name,
            account_id=source.account.account_id,
            app_user_id=source.app_user_id,
            actor_user_id=None,
            profile_id=request.expected_source_target_id,
            priority=AnkiOperationPriority.BACKGROUND,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            access_mode=AnkiOperationAccessMode.READ_ONLY,
            profile_sync_state=None,
        )

    @staticmethod
    def _destination_context(
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        suffix: str,
    ) -> AnkiOperationContext:
        destination = resolved.destination
        return AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name=f"study_target_clone_destination_{suffix}",
            runtime_id=destination.account.anki_runtime_id,
            profile_name=destination.account.anki_profile_name,
            account_id=destination.account.account_id,
            app_user_id=destination.app_user_id,
            actor_user_id=None,
            # The canary target does not exist during preflight or the first
            # destination sync. Bind the runtime session to the asserted,
            # currently selected target until publication is complete.
            profile_id=request.expected_destination_current_target_id,
            priority=AnkiOperationPriority.BACKGROUND,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner=_clone_maintenance_owner(request),
            profile_sync_state=destination.account.required_sync_state(),
        )

    @staticmethod
    def _destination_read_context(
        request: StudyTargetCloneRequest,
        resolved: _ResolvedClone | _ResolvedExistingOperation,
        suffix: str,
    ) -> AnkiOperationContext:
        destination = resolved.destination
        maintenance = (
            destination.account.registration_status == "maintenance"
        )
        return AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name=f"study_target_clone_destination_{suffix}",
            runtime_id=destination.account.anki_runtime_id,
            profile_name=destination.account.anki_profile_name,
            account_id=destination.account.account_id,
            app_user_id=destination.app_user_id,
            actor_user_id=None,
            profile_id=request.expected_destination_current_target_id,
            priority=AnkiOperationPriority.BACKGROUND,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            access_mode=(
                AnkiOperationAccessMode.MAINTENANCE
                if maintenance
                else AnkiOperationAccessMode.READ_ONLY
            ),
            maintenance_owner=(
                _clone_maintenance_owner(request) if maintenance else None
            ),
            profile_sync_state=(
                destination.account.required_sync_state()
                if maintenance
                else None
            ),
        )

    def _new_journal(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
    ) -> dict[str, Any]:
        snapshot = inspection.source_snapshot
        source_card_counts = {
            note.source_note_id: len(note.cards) for note in snapshot.notes
        }
        return {
            "version": _JOURNAL_VERSION,
            "identity": _identity_envelope(request, inspection.resolved),
            "request_fingerprint": _request_fingerprint(request),
            "maintenance_owner": _clone_maintenance_owner(request),
            "source_content_fingerprint": snapshot.content_fingerprint,
            "clone_content_fingerprint": inspection.prepared.content_fingerprint,
            "planned_destination_media_names": [
                mapping.destination_filename
                for mapping in inspection.prepared.media_name_map
            ],
            "planned_note_scopes": {
                str(note.source_note_id): {
                    "deck_name": note.destination_deck_name,
                    "card_count": source_card_counts[note.source_note_id],
                }
                for note in inspection.prepared.notes
            },
            "source_note_count": len(snapshot.notes),
            "source_card_count": sum(len(note.cards) for note in snapshot.notes),
            "source_media_count": len(snapshot.media_filenames),
            "destination_prior_sync_status": (
                inspection.resolved.destination.account.sync_status
            ),
            "destination_prior_sync_error": (
                inspection.resolved.destination.account.last_sync_error
            ),
            "phase": "created",
            "staged_media": {},
            "staged_media_bytes": 0,
            "planned_media_bytes": 0,
            "stored_media": [],
            "cloned_note_ids": {},
            "cloned_card_count": 0,
            "target_created": False,
            "target_enabled": False,
            "destination_pre_sync_completed": False,
            "destination_maintenance": False,
            "destination_collection_synced": False,
            "media_sync_enqueued": False,
            "source_verified_unchanged": False,
            "completed": False,
            "cleanup_completed": False,
        }

    def _assert_journal(
        self,
        request: StudyTargetCloneRequest,
        inspection: _Inspection,
        journal: Mapping[str, object],
    ) -> None:
        self._assert_journal_envelope(request, journal)
        if journal.get("identity") != _identity_envelope(request, inspection.resolved):
            raise AdministrationConflictError("clone journal identity no longer matches canonical state")
        if journal.get("source_content_fingerprint") != inspection.source_snapshot.content_fingerprint:
            raise AdministrationConflictError("source content changed since clone journal creation")
        if journal.get("clone_content_fingerprint") != inspection.prepared.content_fingerprint:
            raise AdministrationConflictError("clone plan changed since journal creation")

    @staticmethod
    def _assert_journal_envelope(
        request: StudyTargetCloneRequest,
        journal: Mapping[str, object],
    ) -> None:
        if journal.get("version") != _JOURNAL_VERSION:
            raise AdministrationConflictError("unsupported clone journal version")
        if journal.get("request_fingerprint") != _request_fingerprint(request):
            raise AdministrationConflictError("clone journal request fingerprint does not match")
        if journal.get("maintenance_owner") != _clone_maintenance_owner(request):
            raise AdministrationConflictError(
                "clone journal maintenance owner does not match"
            )
        if (
            request.expected_content_fingerprint
            and journal.get("source_content_fingerprint")
            != request.expected_content_fingerprint
        ):
            raise AdministrationConflictError(
                "clone journal content fingerprint does not match the assertion"
            )

    def _apply_result(
        self,
        request: StudyTargetCloneRequest,
        journal: Mapping[str, object],
    ) -> StudyTargetCloneResult:
        return StudyTargetCloneResult(
            operation="apply",
            destination_target_id=request.destination_target_id,
            source_note_count=_nonnegative_int(
                journal.get("source_note_count"), "source_note_count"
            ),
            source_card_count=_nonnegative_int(
                journal.get("source_card_count"), "source_card_count"
            ),
            source_media_count=_nonnegative_int(
                journal.get("source_media_count"), "source_media_count"
            ),
            cloned_note_count=len(_mapping_dict(journal.get("cloned_note_ids"), "cloned_note_ids")),
            cloned_card_count=_nonnegative_int(journal.get("cloned_card_count"), "cloned_card_count"),
            content_fingerprint=str(journal.get("source_content_fingerprint") or ""),
            clone_fingerprint=str(journal.get("clone_content_fingerprint") or ""),
            target_enabled=bool(journal.get("target_enabled")),
            destination_collection_synced=bool(journal.get("destination_collection_synced")),
            media_sync_enqueued=bool(journal.get("media_sync_enqueued")),
            source_verified_unchanged=bool(journal.get("source_verified_unchanged")),
        )

    @contextmanager
    def _operation_lock(
        self,
        request: StudyTargetCloneRequest,
        *,
        create_directory: bool,
    ) -> Iterator[None]:
        directory = self._operation_directory(request)
        if create_directory:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            _secure_directory(directory)
        elif not directory.exists():
            yield
            return
        lock_path = directory / "operation.lock"
        lock_fd = os.open(
            lock_path,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        os.fchmod(lock_fd, 0o600)
        with os.fdopen(lock_fd, "a+b") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AdministrationBusyError("study-target clone operation is already running") from exc
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _operation_directory(self, request: StudyTargetCloneRequest) -> Path:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.destination_target_id).strip("._-")
        if not slug:
            raise AdministrationValidationError("destination target id is invalid")
        digest = hashlib.sha256(request.destination_target_id.encode("utf-8")).hexdigest()[:12]
        return self.operation_root / f"{slug[:64]}-{digest}"

    def _read_journal(self, request: StudyTargetCloneRequest) -> dict[str, Any] | None:
        path = self._operation_directory(request) / "journal.json"
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AdministrationConflictError("clone journal is unreadable") from exc
        if not isinstance(value, dict):
            raise AdministrationConflictError("clone journal is invalid")
        return value

    def _write_journal(
        self,
        request: StudyTargetCloneRequest,
        journal: Mapping[str, object],
    ) -> None:
        directory = self._operation_directory(request)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _secure_directory(directory)
        _write_bytes_durable(
            directory / "journal.json",
            (json.dumps(journal, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"),
        )

    def _discard_staged_media(self, request: StudyTargetCloneRequest) -> None:
        media_dir = self._operation_directory(request) / "media"
        if not media_dir.exists():
            return
        for path in media_dir.iterdir():
            if not path.is_file():
                raise AdministrationConflictError(
                    "clone staging directory contains an unexpected entry"
                )
            path.unlink()
        media_dir.rmdir()
        directory_fd = os.open(
            media_dir.parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    def _audit(
        self,
        event_type: str,
        request: StudyTargetCloneRequest,
        *,
        details: Mapping[str, object],
    ) -> None:
        self.audit.record(
            event_type,
            context=AuditContext(
                operation_id=new_operation_id(),
                profile_id=request.destination_target_id,
                subject_user_id=request.destination_discord_user_id,
            ),
            details=details,
        )

    def _report_progress(self, phase: str, completed: int, total: int) -> None:
        if self.progress is not None:
            self.progress(phase, completed, total)

    def _audit_failure(
        self,
        operation: str,
        request: StudyTargetCloneRequest,
        exc: Exception,
    ) -> None:
        phase = "not_started"
        try:
            journal = self._read_journal(request)
            if journal is not None:
                phase = str(journal.get("phase") or "unknown")
        except Exception:
            phase = "journal_unreadable"
        self.audit.record(
            f"administration.study_target_clone.{operation}_failed",
            context=AuditContext(
                operation_id=new_operation_id(),
                profile_id=request.destination_target_id,
                subject_user_id=request.destination_discord_user_id,
            ),
            outcome="failed",
            details={
                "failure_type": type(exc).__name__,
                "phase": phase,
            },
        )


def _validate_request(request: StudyTargetCloneRequest) -> None:
    if request.source_discord_user_id <= 0 or request.destination_discord_user_id <= 0:
        raise AdministrationValidationError("Discord user ids must be positive")
    if request.source_discord_user_id == request.destination_discord_user_id:
        raise AdministrationValidationError("source and destination users must differ")
    for text_value, label in (
        (request.expected_source_profile_name, "source profile name"),
        (request.expected_source_target_id, "source target id"),
        (request.expected_source_deck_name, "source deck name"),
        (request.expected_source_model_name, "source model name"),
        (request.expected_destination_profile_name, "destination profile name"),
        (request.expected_destination_current_target_id, "destination current target id"),
        (request.destination_target_id, "destination target id"),
        (request.destination_display_name, "destination display name"),
        (request.destination_deck_name, "destination deck name"),
        (request.expected_destination_model_name, "destination model name"),
    ):
        if not text_value.strip():
            raise AdministrationValidationError(f"{label} is required")
    if request.expected_source_target_id == request.destination_target_id:
        raise AdministrationValidationError("source and destination target ids must differ")
    if request.expected_source_deck_name == request.destination_deck_name:
        raise AdministrationValidationError("source and destination deck names must differ")
    if request.expected_source_model_name != request.expected_destination_model_name:
        raise AdministrationValidationError(
            "source and destination model names must match for a fresh note clone"
        )
    for count_value, label in (
        (request.expected_source_note_count, "source note count"),
        (request.expected_source_card_count, "source card count"),
    ):
        if count_value < 1:
            raise AdministrationValidationError(f"{label} must be positive")
    for optional_count, label in (
        (request.expected_source_media_count, "source media count"),
        (request.expected_clone_note_count, "clone note count"),
        (request.expected_clone_card_count, "clone card count"),
    ):
        if optional_count is not None and optional_count < 0:
            raise AdministrationValidationError(f"{label} cannot be negative")
    if request.expected_content_fingerprint and not _HEX_SHA256_RE.fullmatch(request.expected_content_fingerprint):
        raise AdministrationValidationError("expected content fingerprint must be lowercase SHA-256")


def _assert_registered_account(
    account: AnkiAccount,
    app_user_id: int,
    profile_name: str,
    *,
    allow_maintenance: bool = False,
) -> None:
    if account.app_user_id != app_user_id:
        raise AdministrationConflictError("Anki account ownership does not match")
    allowed_statuses = (
        {"registered", "maintenance"} if allow_maintenance else {"registered"}
    )
    if account.registration_status not in allowed_statuses:
        raise AdministrationConflictError("Anki account is not registered")
    if account.anki_profile_name != profile_name:
        raise AdministrationConflictError("Anki profile name does not match")


def _assert_source_target(
    request: StudyTargetCloneRequest,
    target: StudyTarget,
    account: AnkiAccount,
) -> None:
    if target.anki_account_id != account.account_id:
        raise AdministrationConflictError("source target account does not match")
    if target.deck_name != request.expected_source_deck_name:
        raise AdministrationConflictError("source target deck does not match")
    if target.model_name != request.expected_source_model_name:
        raise AdministrationConflictError("source target model does not match")
    if not target.enabled:
        raise AdministrationConflictError("source target is disabled")


def _assert_clone_target(
    request: StudyTargetCloneRequest,
    target: StudyTarget,
    destination_app_user_id: int,
    destination_account_id: str,
) -> None:
    expected = (
        destination_app_user_id,
        destination_account_id,
        request.destination_display_name,
        request.destination_deck_name,
        request.destination_deck_name,
        request.expected_destination_model_name,
    )
    actual = (
        target.app_user_id,
        target.anki_account_id,
        target.display_name,
        target.deck_name,
        target.lookup_deck_name,
        target.model_name,
    )
    if actual != expected or target.default_for_language:
        raise AdministrationConflictError("existing clone target does not match the operation")


def _clone_target(
    request: StudyTargetCloneRequest,
    *,
    source: StudyTarget,
    destination_app_user_id: int,
    destination_account_id: str,
    enabled: bool,
) -> StudyTarget:
    return StudyTarget(
        target_id=request.destination_target_id,
        app_user_id=destination_app_user_id,
        anki_account_id=destination_account_id,
        display_name=request.destination_display_name,
        source_language=source.source_language,
        target_language=source.target_language,
        language_pack_id=source.language_pack_id,
        card_template_id=source.card_template_id,
        deck_name=request.destination_deck_name,
        lookup_deck_name=request.destination_deck_name,
        model_name=request.expected_destination_model_name,
        enabled=enabled,
        default_for_language=False,
        guild_id=None,
        channel_id=None,
        created_at="",
        updated_at="",
        example_difficulty=source.example_difficulty,
    )


def _identity_envelope(
    request: StudyTargetCloneRequest,
    resolved: _ResolvedClone,
) -> dict[str, object]:
    return {
        "source_discord_user_id": request.source_discord_user_id,
        "source_app_user_id": resolved.source.app_user_id,
        "source_account_id": resolved.source.account.account_id,
        "source_runtime_id": resolved.source.account.anki_runtime_id,
        "source_profile_name": resolved.source.account.anki_profile_name,
        "source_target_id": request.expected_source_target_id,
        "source_deck_name": request.expected_source_deck_name,
        "source_model_name": request.expected_source_model_name,
        "destination_discord_user_id": request.destination_discord_user_id,
        "destination_app_user_id": resolved.destination.app_user_id,
        "destination_account_id": resolved.destination.account.account_id,
        "destination_runtime_id": resolved.destination.account.anki_runtime_id,
        "destination_profile_name": resolved.destination.account.anki_profile_name,
        "destination_current_target_id": request.expected_destination_current_target_id,
        "destination_target_id": request.destination_target_id,
        "destination_deck_name": request.destination_deck_name,
        "destination_model_name": request.expected_destination_model_name,
    }


def _request_fingerprint(request: StudyTargetCloneRequest) -> str:
    # Optional verification assertions differ between preflight, status, and
    # cleanup. Bind the journal only to the immutable operation identity and
    # the required source inventory that authorizes creation.
    data = {
        "source_discord_user_id": request.source_discord_user_id,
        "destination_discord_user_id": request.destination_discord_user_id,
        "expected_source_profile_name": request.expected_source_profile_name,
        "expected_source_target_id": request.expected_source_target_id,
        "expected_source_deck_name": request.expected_source_deck_name,
        "expected_source_model_name": request.expected_source_model_name,
        "expected_source_note_count": request.expected_source_note_count,
        "expected_source_card_count": request.expected_source_card_count,
        "expected_destination_profile_name": request.expected_destination_profile_name,
        "expected_destination_current_target_id": (
            request.expected_destination_current_target_id
        ),
        "destination_target_id": request.destination_target_id,
        "destination_display_name": request.destination_display_name,
        "destination_deck_name": request.destination_deck_name,
        "expected_destination_model_name": request.expected_destination_model_name,
    }
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _clone_maintenance_owner(request: StudyTargetCloneRequest) -> str:
    """Return the stable canonical owner for this clone's maintenance fence."""

    return f"{_MAINTENANCE_OWNER_PREFIX}{_request_fingerprint(request)}"


def _status_from_journal(
    destination_target_id: str,
    journal: Mapping[str, object],
    *,
    destination_note_count: int,
    destination_card_count: int,
    source_matches_journal: bool,
    physical_verified: bool,
) -> StudyTargetCloneStatus:
    return StudyTargetCloneStatus(
        operation="status",
        destination_target_id=destination_target_id,
        phase=str(journal.get("phase") or "unknown"),
        source_note_count=_nonnegative_int(journal.get("source_note_count"), "source_note_count"),
        source_card_count=_nonnegative_int(journal.get("source_card_count"), "source_card_count"),
        source_media_count=_nonnegative_int(journal.get("source_media_count"), "source_media_count"),
        staged_media_count=len(_mapping_dict(journal.get("staged_media"), "staged_media")),
        cloned_note_count=len(_mapping_dict(journal.get("cloned_note_ids"), "cloned_note_ids")),
        destination_note_count=destination_note_count,
        destination_card_count=destination_card_count,
        target_enabled=bool(journal.get("target_enabled")),
        destination_collection_synced=bool(journal.get("destination_collection_synced")),
        media_sync_enqueued=bool(journal.get("media_sync_enqueued")),
        source_verified_unchanged=bool(journal.get("source_verified_unchanged")),
        source_matches_journal=source_matches_journal,
        physical_verified=physical_verified,
        destination_maintenance=bool(journal.get("destination_maintenance")),
        cleanup_completed=bool(journal.get("cleanup_completed")),
    )


def _validated_deck_scope_card_count(
    client: AnkiClientProtocol,
    note_ids: list[int],
    *,
    deck_root: str,
    model_name: str,
) -> int:
    """Validate a broad deck inventory without hiding notes of another model."""

    rows = client.notes_info(note_ids)
    expected_note_ids = set(note_ids)
    observed_note_ids: set[int] = set()
    card_ids: list[int] = []
    for row in rows:
        note_id = _positive_int(row.get("noteId"), "notesInfo noteId")
        if note_id not in expected_note_ids or note_id in observed_note_ids:
            raise AdministrationConflictError(
                "destination notesInfo did not match the clone deck scope"
            )
        if row.get("modelName") != model_name:
            raise AdministrationConflictError(
                "destination clone deck contains an unexpected note model"
            )
        observed_note_ids.add(note_id)
        card_ids.extend(_id_list(row.get("cards"), "notesInfo cards"))
    if observed_note_ids != expected_note_ids:
        raise AdministrationConflictError(
            "destination notesInfo did not match the clone deck scope"
        )

    cards = client.cards_info(card_ids)
    expected_card_ids = set(card_ids)
    observed_card_ids: set[int] = set()
    for row in cards:
        card_id = _positive_int(row.get("cardId"), "cardsInfo cardId")
        note_values = [row[key] for key in ("note", "noteId") if key in row]
        normalized_note_ids = {
            _positive_int(value, "cardsInfo note id") for value in note_values
        }
        if (
            card_id not in expected_card_ids
            or card_id in observed_card_ids
            or len(normalized_note_ids) != 1
            or next(iter(normalized_note_ids)) not in expected_note_ids
            or row.get("modelName") != model_name
            or not isinstance(row.get("deckName"), str)
            or not _is_deck_within(str(row["deckName"]), deck_root)
        ):
            raise AdministrationConflictError(
                "destination card escaped the asserted clone deck or model"
            )
        observed_card_ids.add(card_id)
    if observed_card_ids != expected_card_ids:
        raise AdministrationConflictError(
            "destination cardsInfo did not match the clone deck scope"
        )
    return len(card_ids)


def _referenced_media_outside_scope(
    client: AnkiClientProtocol,
    scope_note_ids: list[int],
) -> set[str]:
    all_note_ids = _id_list(
        client.invoke("findNotes", {"query": ""}),
        "findNotes",
    )
    outside_note_ids = sorted(set(all_note_ids) - set(scope_note_ids))
    references: set[str] = set()
    for start in range(0, len(outside_note_ids), 500):
        rows = client.notes_info(outside_note_ids[start : start + 500])
        for row in rows:
            raw_fields = row.get("fields")
            if not isinstance(raw_fields, Mapping):
                raise AdministrationConflictError(
                    "destination note fields are invalid during media ownership check"
                )
            fields: dict[str, str] = {}
            for name, raw_field in raw_fields.items():
                if (
                    not isinstance(name, str)
                    or not isinstance(raw_field, Mapping)
                    or not isinstance(raw_field.get("value"), str)
                ):
                    raise AdministrationConflictError(
                        "destination note fields are invalid during media ownership check"
                    )
                fields[name] = str(raw_field["value"])
            references.update(
                reference.filename
                for reference in extract_local_media_references(fields)
            )
    return references


def _retrieve_media_batch(
    client: AnkiClientProtocol,
    filenames: tuple[str, ...],
) -> dict[str, bytes]:
    if not filenames:
        return {}
    result = client.invoke(
        "multi",
        {
            "actions": [
                {
                    "action": "retrieveMediaFile",
                    "params": {"filename": filename},
                }
                for filename in filenames
            ]
        },
    )
    if not isinstance(result, list) or len(result) != len(filenames):
        raise AdministrationConflictError(
            "Anki returned an invalid batched media response"
        )
    decoded: dict[str, bytes] = {}
    for filename, encoded in zip(filenames, result, strict=True):
        if not isinstance(encoded, str):
            raise AdministrationConflictError(
                f"source referenced media is missing: {filename}"
            )
        try:
            decoded[filename] = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AdministrationConflictError(
                f"source referenced media is invalid: {filename}"
            ) from exc
    return decoded


def _store_media_batches(
    client: AnkiClientProtocol,
    entries: list[tuple[str, Path, Mapping[str, object]]],
    *,
    max_actions: int = 25,
    max_encoded_bytes: int = 8 * 1024 * 1024,
) -> None:
    pending: list[tuple[str, bytes]] = []
    pending_size = 0

    def flush() -> None:
        nonlocal pending_size
        if not pending:
            return
        receipts = client.store_media_batch(pending)
        expected = [filename for filename, _content in pending]
        if [receipt.filename for receipt in receipts] != expected:
            raise AdministrationConflictError(
                "Anki returned an invalid batched media-store response"
            )
        content_by_filename = dict(pending)
        if any(
            receipt.size != len(content_by_filename[receipt.filename])
            or receipt.sha256
            != hashlib.sha256(content_by_filename[receipt.filename]).hexdigest()
            for receipt in receipts
        ):
            raise AdministrationConflictError(
                "Anki returned an invalid batched media-store receipt"
            )
        pending.clear()
        pending_size = 0

    for filename, path, record in entries:
        content = path.read_bytes()
        if (
            hashlib.sha256(content).hexdigest() != record.get("sha256")
            or len(content) != record.get("size")
        ):
            raise AdministrationConflictError(
                "staged media changed before destination storage"
            )
        encoded_size = len(base64.b64encode(content))
        if pending and (
            len(pending) >= max_actions
            or pending_size + encoded_size > max_encoded_bytes
        ):
            flush()
        pending.append((filename, content))
        pending_size += encoded_size
    flush()


def _id_list(value: object, label: str) -> list[int]:
    if not isinstance(value, list) or any(
        not isinstance(item, int) or isinstance(item, bool) or item <= 0 for item in value
    ):
        raise AdministrationConflictError(f"Anki returned an invalid {label} identifier list")
    if len(set(value)) != len(value):
        raise AdministrationConflictError(f"Anki returned duplicate {label} identifiers")
    return list(value)


def _positive_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise AdministrationConflictError(f"Anki returned invalid {label}")
    return value


def _nonnegative_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise AdministrationConflictError(f"clone journal contains invalid {label}")
    return value


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise AdministrationConflictError(f"Anki returned an invalid {label} string list")
    if len(set(value)) != len(value):
        raise AdministrationConflictError(f"Anki returned duplicate {label} values")
    return tuple(value)


def _string_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise AdministrationConflictError(f"clone journal contains invalid {label}")
    return list(value)


def _mapping_dict(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise AdministrationConflictError(f"clone journal contains invalid {label}")
    return dict(value)


def _staged_media_bytes(staged: Mapping[str, object]) -> int:
    total = 0
    for record in staged.values():
        if not isinstance(record, Mapping):
            raise AdministrationConflictError(
                "clone journal contains invalid staged media metadata"
            )
        size = record.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise AdministrationConflictError(
                "clone journal contains invalid staged media size"
            )
        total += size
    return total


def _disk_free_bytes(usage: object) -> int:
    free = getattr(usage, "free", None)
    if not isinstance(free, int) or isinstance(free, bool) or free < 0:
        raise AdministrationConflictError(
            "filesystem capacity probe returned an invalid free-byte count"
        )
    return free


def _query_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _is_deck_within(name: str, root: str) -> bool:
    return name == root or name.startswith(f"{root}::")


def _json_text(value: object) -> str:
    if isinstance(value, str):
        text = value
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return text
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_bytes_durable(path: Path, content: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _secure_directory(path.parent)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary_fd = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(temporary_fd, "wb") as destination:
            destination.write(content)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _secure_directory(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        raise AdministrationConflictError(
            "clone operation path is not a secure directory"
        )
    path.chmod(0o700, follow_symlinks=False)

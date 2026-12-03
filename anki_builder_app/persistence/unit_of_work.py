"""Atomic canonical persistence across narrow repositories."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager, contextmanager
from collections.abc import Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol

from anki_builder_app.audio_refresh.ports import AudioRefreshRepository
from anki_builder_app.audio_refresh.repository import SqliteAudioRefreshRepository

from anki_builder_app.deck_content.auto_split_mutation_journal import (
    AutoSplitMutationJournal,
    SqliteAutoSplitMutationJournal,
)
from anki_builder_app.observability.audit import AuditEventSink
from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.persistence.registration import (
    SqliteRegistrationPublicationRepository,
)
from anki_builder_app.study_profiles.preferences import SqliteProfilePreferenceRepository
from anki_builder_app.users.voice_preferences import SqliteVoicePreferenceRepository
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.user_onboarding.ports import (
    OnboardingUnitOfWorkRepository,
)
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from anki_builder_app.user_sync.mutation_outcome_repository import (
    SqliteCommittedMutationOutcomeStore,
)
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.repository import (
    SqliteAnkiUserSyncQueueRepository,
)
from anki_builder_app.user_sync.server_download_recovery_repository import (
    ServerDownloadRecoveryStore,
    SqliteServerDownloadRecoveryStore,
)
from anki_builder_app.users.account_repository import (
    SqliteAnkiAccountRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import (
    SqliteUserIdentityRepository,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)


class CanonicalUnitOfWork(Protocol):
    """Repositories sharing one immediate SQLite transaction."""

    identities: UserIdentityRepository
    runtimes: AnkiRuntimeRepository
    accounts: AnkiAccountRepository
    profile_preferences: SqliteProfilePreferenceRepository
    voice_seeds: SqliteVoicePreferenceRepository
    targets: StudyTargetRepository
    sync_queue: AnkiUserSyncQueue
    mutation_outcomes: SqliteCommittedMutationOutcomeStore
    auto_split_mutations: AutoSplitMutationJournal
    server_download_recoveries: ServerDownloadRecoveryStore
    onboarding: OnboardingUnitOfWorkRepository
    audit: AuditEventSink
    registration: SqliteRegistrationPublicationRepository
    audio_refresh: AudioRefreshRepository


class CanonicalUnitOfWorkFactory(Protocol):
    """Open one atomic canonical persistence operation."""

    def open(self) -> AbstractContextManager[CanonicalUnitOfWork]:
        """Return a new unit of work."""


class SqliteCanonicalUnitOfWork:
    """SQLite implementation committing only on a clean context exit."""

    def __init__(self, database: RuntimeDatabase) -> None:
        self.database = database
        self._connection: sqlite3.Connection | None = None
        self.identities: UserIdentityRepository
        self.runtimes: AnkiRuntimeRepository
        self.accounts: AnkiAccountRepository
        self.targets: StudyTargetRepository
        self.sync_queue: AnkiUserSyncQueue
        self.mutation_outcomes: SqliteCommittedMutationOutcomeStore
        self.auto_split_mutations: AutoSplitMutationJournal
        self.server_download_recoveries: ServerDownloadRecoveryStore
        self.onboarding: OnboardingUnitOfWorkRepository
        self.audit: AuditEventSink
        self.registration: SqliteRegistrationPublicationRepository
        self.audio_refresh: AudioRefreshRepository

    def __enter__(self) -> SqliteCanonicalUnitOfWork:
        connection = self.database.connect(isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self.identities = SqliteUserIdentityRepository(self.database, connection)
            self.runtimes = SqliteAnkiRuntimeRepository(self.database, connection)
            self.accounts = SqliteAnkiAccountRepository(self.database, connection)
            self.targets = SqliteStudyTargetRepository(self.database, connection)
            self.profile_preferences = SqliteProfilePreferenceRepository(self.database, connection)
            self.voice_seeds = SqliteVoicePreferenceRepository(self.database, connection)
            self.audio_refresh = SqliteAudioRefreshRepository(self.database, connection)
            sync_queue = SqliteAnkiUserSyncQueueRepository(
                self.database,
                connection,
            )
            self.sync_queue = sync_queue
            self.mutation_outcomes = SqliteCommittedMutationOutcomeStore(
                self.database,
                connection,
            )
            self.auto_split_mutations = SqliteAutoSplitMutationJournal(
                self.database,
                connection,
            )
            self.server_download_recoveries = SqliteServerDownloadRecoveryStore(
                self.database,
                connection,
            )
            self.onboarding = OnboardingRepository(
                self.database,
                self.identities,
                self.accounts,
                sync_queue,
                connection,
            )
            self.audit = SqliteAuditEventStore(self.database, connection)
            self.registration = SqliteRegistrationPublicationRepository(connection)
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        connection = self._required_connection()
        try:
            if exc_type is None:
                connection.commit()
            else:
                connection.rollback()
        finally:
            connection.close()
            self._connection = None

    def _required_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("canonical unit of work is not active")
        return self._connection


class SqliteCanonicalUnitOfWorkFactory:
    """Create transaction-scoped canonical repositories."""

    def __init__(self, database: RuntimeDatabase) -> None:
        self.database = database

    def open(self) -> SqliteCanonicalUnitOfWork:
        return SqliteCanonicalUnitOfWork(self.database)


class ProfileSettingsReadScope(Protocol):
    """Only the repositories needed to resolve one consistent settings snapshot."""

    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    targets: StudyTargetRepository
    profile_preferences: SqliteProfilePreferenceRepository
    voice_seeds: SqliteVoicePreferenceRepository


class ProfileSettingsReader(Protocol):
    def open(self) -> AbstractContextManager[ProfileSettingsReadScope]:
        """Read settings without reserving the canonical writer."""


@dataclass
class _ReadScope:
    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    targets: StudyTargetRepository
    profile_preferences: SqliteProfilePreferenceRepository
    voice_seeds: SqliteVoicePreferenceRepository


@dataclass(frozen=True)
class SqliteProfileSettingsReader:
    database: RuntimeDatabase

    @contextmanager
    def open(self) -> Iterator[ProfileSettingsReadScope]:
        connection = self.database.connect(isolation_level=None)
        try:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            yield _ReadScope(
                SqliteUserIdentityRepository(self.database, connection),
                SqliteAnkiAccountRepository(self.database, connection),
                SqliteStudyTargetRepository(self.database, connection),
                SqliteProfilePreferenceRepository(self.database, connection),
                SqliteVoicePreferenceRepository(self.database, connection),
            )
        finally:
            connection.close()

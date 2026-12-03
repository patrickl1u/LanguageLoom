"""Explicit canonical-user adapter composition for tests."""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import closing
import json
import sqlite3

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository
from anki_builder_app.users.profile_names import anki_profile_name_for_discord_user
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.repository import (
    CanonicalStudyProfileRepository,
)
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
)
from anki_builder_app.users.account_repository import (
    SqliteAnkiAccountRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import (
    SqliteUserIdentityRepository,
)
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)


@dataclass(frozen=True, slots=True)
class CanonicalUserAdapters:
    """Concrete canonical adapters composed for one test database."""

    database: RuntimeDatabase
    identities: SqliteUserIdentityRepository
    runtimes: SqliteAnkiRuntimeRepository
    accounts: SqliteAnkiAccountRepository
    targets: SqliteStudyTargetRepository
    unit_of_work: SqliteCanonicalUnitOfWorkFactory

    def profile_repository(self) -> StudyProfileRepository:
        """Build profile reads from ports and writes from one unit of work."""

        return CanonicalStudyProfileRepository(
            self.identities,
            self.accounts,
            self.targets,
            self.unit_of_work,
        )


def canonical_user_adapters(
    path: Path,
) -> CanonicalUserAdapters:
    """Initialize and compose canonical SQLite adapters."""

    return canonical_user_adapters_for_database(RuntimeDatabase.initialize(path))


def canonical_user_adapters_for_database(
    database: RuntimeDatabase,
) -> CanonicalUserAdapters:
    """Compose canonical adapters for an already initialized database."""

    return CanonicalUserAdapters(
        database=database,
        identities=SqliteUserIdentityRepository(database),
        runtimes=SqliteAnkiRuntimeRepository(database),
        accounts=SqliteAnkiAccountRepository(database),
        targets=SqliteStudyTargetRepository(database),
        unit_of_work=SqliteCanonicalUnitOfWorkFactory(database),
    )


class CanonicalDatabaseTemplate:
    """Copy a class-owned empty migrated schema; never share mutable test data."""

    def __init__(self, owner: type[TestCase]) -> None:
        directory = TemporaryDirectory(prefix="canonical-test-schema-")
        owner.addClassCleanup(directory.cleanup)
        self.path = Path(directory.name) / "template.sqlite3"
        RuntimeDatabase.initialize(self.path)

    def copy(self, destination: Path) -> CanonicalUserAdapters:
        """Create a fresh database through backup, retaining normal validation."""

        if destination.exists():
            raise FileExistsError("test database destination already exists")
        with (
            closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(destination)) as target,
        ):
            source.backup(target)
        return canonical_user_adapters_for_database(RuntimeDatabase.open(destination))


def seed_registered_account(
    identities: UserIdentityRepository,
    accounts: AnkiAccountRepository,
    config: BotConfig,
    *,
    discord_user_id: int,
    display_label: str,
    registration_payload: object,
    status: str = "active",
) -> AnkiAccount:
    app_user = identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        display_label.strip() or f"Discord User {int(discord_user_id)}",
    )
    cleaned_label = display_label.strip()
    if cleaned_label and app_user.display_name in {
        f"Discord User {int(discord_user_id)}",
        f"Web User {int(discord_user_id)}",
    }:
        app_user = identities.update_user(app_user.id, cleaned_label)
    existing = accounts.account_for_user(app_user.id)
    return accounts.upsert_account(
        AnkiAccount(
            account_id=existing.account_id if existing else f"user-{app_user.id}",
            app_user_id=app_user.id,
            display_label=cleaned_label,
            anki_runtime_id=(
                existing.anki_runtime_id
                if existing is not None
                else config.anki_runtime_id
            ),
            anki_profile_name=(
                existing.anki_profile_name
                if existing is not None
                else anki_profile_name_for_discord_user(discord_user_id)
            ),
            registration_status=(
                "registered" if status.strip() == "active" else "disabled"
            ),
            sync_status=existing.sync_status if existing else "idle",
            last_sync_at=existing.last_sync_at if existing else "",
            last_sync_error=existing.last_sync_error if existing else "",
            registration_payload_json=json.dumps(
                registration_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            created_at=existing.created_at if existing else "",
            updated_at=existing.updated_at if existing else "",
        )
    )

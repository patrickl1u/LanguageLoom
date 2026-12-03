"""Narrow persistence contracts for canonical multi-user state."""

from __future__ import annotations

from typing import Protocol

from .models import AnkiAccount, AnkiRuntime, AppUser, ExternalIdentity


class UserIdentityRepository(Protocol):
    """Application-user and external-identity persistence."""

    def create_user(self, display_name: str, *, status: str = "active") -> AppUser: ...

    def user_by_id(self, app_user_id: int) -> AppUser | None: ...

    def list_users(self) -> list[AppUser]: ...

    def update_user(
        self,
        app_user_id: int,
        display_name: str,
        *,
        status: str = "active",
    ) -> AppUser: ...

    def delete_user(self, app_user_id: int) -> None: ...

    def user_for_identity(
        self,
        provider: str,
        provider_subject: str,
    ) -> AppUser | None: ...

    def add_identity(
        self,
        app_user_id: int,
        provider: str,
        provider_subject: str,
    ) -> ExternalIdentity: ...

    def ensure_user_for_identity(
        self,
        provider: str,
        provider_subject: str,
        display_name: str,
    ) -> AppUser: ...

    def identity_for_user(
        self,
        app_user_id: int,
        provider: str,
    ) -> ExternalIdentity | None: ...

    def replace_identity_subject(
        self,
        provider: str,
        old_provider_subject: str,
        new_provider_subject: str,
    ) -> ExternalIdentity:
        """Replace one external subject without changing application ownership."""


class AnkiRuntimeRepository(Protocol):
    """Configured Anki runtime persistence."""

    def upsert_runtime(self, runtime: AnkiRuntime) -> AnkiRuntime: ...

    def configure_runtime(self, runtime: AnkiRuntime) -> AnkiRuntime: ...

    def runtime_by_id(self, runtime_id: str) -> AnkiRuntime | None: ...

    def list_runtimes(
        self,
        *,
        include_disabled: bool = False,
    ) -> list[AnkiRuntime]: ...


class AnkiAccountRepository(Protocol):
    """Per-user Anki account persistence."""

    def upsert_account(self, account: AnkiAccount) -> AnkiAccount: ...

    def retain_replaced_account(
        self, account: AnkiAccount, *, replacement_profile_name: str
    ) -> None: ...

    def retained_profile_count(self, app_user_id: int) -> int: ...

    def account_for_user(self, app_user_id: int) -> AnkiAccount | None: ...

    def account_by_id(self, account_id: str) -> AnkiAccount | None: ...

    def list_accounts(
        self,
        *,
        registered_only: bool = True,
    ) -> list[AnkiAccount]: ...

    def delete_account_for_user(self, app_user_id: int) -> None: ...

    def update_registration_payload(
        self,
        app_user_id: int,
        registration_payload_json: str,
    ) -> AnkiAccount: ...

    def record_account_sync_result(
        self,
        app_user_id: int,
        status: str,
        error_text: str = "",
    ) -> None: ...

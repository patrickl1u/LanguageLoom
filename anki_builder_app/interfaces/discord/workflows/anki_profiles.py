"""Actor-scoped debug workflow for an assigned Anki Desktop profile."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount, AppUser
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository


@dataclass(frozen=True)
class RuntimeAnkiProfileStatus:
    """Presence of the requesting actor's assigned runtime profile."""

    runtime_id: str
    profile_name: str
    present: bool


@dataclass(frozen=True)
class RuntimeAnkiProfileSuggestion:
    """The requesting actor's assigned runtime profile suggestion."""

    label: str
    profile_name: str


@dataclass(frozen=True)
class AnkiRuntimeProfileWorkflow:
    """Inspect only the requesting actor's canonical Anki profile assignment."""

    gateway: AnkiGatewayClientFactory
    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    context: DiscordRequestContext

    def list_profiles(self) -> RuntimeAnkiProfileStatus:
        """Verify the actor's exact assigned profile without reading global inventory."""

        app_user, account = self._owned_account()
        with self.gateway.open_session(
            self._operation("profile_debug_list", app_user, account)
        ):
            pass
        return RuntimeAnkiProfileStatus(
            runtime_id=account.anki_runtime_id,
            profile_name=account.anki_profile_name,
            present=True,
        )

    def load_profile(self, profile_name: str) -> str:
        """Verify that the actor's exact assigned profile can be loaded."""

        app_user, account = self._owned_account()
        cleaned = profile_name.strip()
        if not cleaned:
            raise ValueError("profile_name is required.")
        if cleaned != account.anki_profile_name:
            raise PermissionError("You can only verify your assigned Anki profile.")
        with self.gateway.open_session(
            self._operation("profile_debug_verify", app_user, account)
        ):
            pass
        return account.anki_profile_name

    def format_profile_list(self) -> str:
        """Return the actor's assignment without exposing other runtime profiles."""

        status = self.list_profiles()
        return (
            "Your assigned Anki runtime profile:\n"
            f"Profile: `{status.profile_name}`\n"
            f"Runtime: `{status.runtime_id}`\n"
            "Status: present"
        )

    def format_load_result(self, profile_name: str) -> str:
        """Return a Discord-ready result after verifying the assigned profile."""

        loaded = self.load_profile(profile_name)
        return (
            "Verified your assigned Anki runtime profile:\n"
            f"Profile: `{loaded}`\n"
            "The runtime returned to its idle profile after verification."
        )

    def autocomplete_profiles(
        self,
        current: str = "",
        *,
        limit: int = 25,
    ) -> list[RuntimeAnkiProfileSuggestion]:
        """Suggest only the actor's exact canonical profile assignment."""

        _app_user, account = self._owned_account()
        query = current.casefold().strip()
        if query and query not in account.anki_profile_name.casefold():
            return []
        if limit < 1:
            return []
        return [
            RuntimeAnkiProfileSuggestion(
                label=account.anki_profile_name[:100],
                profile_name=account.anki_profile_name,
            )
        ]

    def _owned_account(self) -> tuple[AppUser, AnkiAccount]:
        actor_user_id = self.context.user_id
        if actor_user_id is None:
            raise PermissionError("A Discord user is required to inspect an Anki profile.")
        app_user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(actor_user_id)),
        )
        if app_user is None:
            raise LookupError("No Anki account is connected. Run `/setup` first.")
        if app_user.status != "active":
            raise PermissionError("Your Anki Builder account is not active.")
        account = self.accounts.account_for_user(app_user.id)
        if account is None:
            raise LookupError("No Anki account is connected. Run `/setup` first.")
        if account.app_user_id != app_user.id:
            raise PermissionError("The Anki account ownership record is inconsistent.")
        if account.registration_status != "registered":
            raise PermissionError("Your Anki account is not ready. Run `/setup` to continue.")
        return app_user, account

    def _operation(
        self,
        operation_name: str,
        app_user: AppUser,
        account: AnkiAccount,
    ) -> AnkiOperationContext:
        return AnkiOperationContext(
            operation_id=new_operation_id(),
            operation_name=operation_name,
            runtime_id=account.anki_runtime_id,
            profile_name=account.anki_profile_name,
            account_id=account.account_id,
            app_user_id=app_user.id,
            actor_user_id=self.context.user_id,
            profile_id=None,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
        )

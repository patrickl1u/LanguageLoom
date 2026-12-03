"""Discord request permission policies."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.anki_write_errors import AnkiConnectionNotReadyError
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository


@dataclass(frozen=True)
class AnkiAccessPolicy:
    """Authorize personal collection access before Anki workflows run."""

    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    required_user_ids: frozenset[int] = frozenset()

    def preview_binding(self, *, context: DiscordRequestContext, profile: StudyProfile) -> str:
        """Pin a draft to its account, credentials and concrete study target."""
        self.ensure_can_write(context=context, profile=profile)
        user = self.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, str(context.user_id))
        if user is None:
            raise PermissionError("The Anki account is no longer connected")
        account = self.accounts.account_for_user(user.id)
        if account is None:
            raise PermissionError("The Anki account is no longer connected")
        values = (
            account.account_id, account.anki_profile_name, account.anki_runtime_id,
            account.required_sync_state(), profile.profile_id, profile.anki_runtime_id,
            profile.deck_name, profile.resolved_lookup_deck_name, profile.model_name,
            profile.language_pack_id, profile.card_template_id,
        )
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()

    def ensure_can_access(
        self,
        *,
        context: DiscordRequestContext,
        profile: StudyProfile,
    ) -> None:
        """Require the active target to belong to the requesting user."""

        if context.user_id is None:
            raise ValueError("Anki collection access requires a Discord user id.")
        if profile.owner_user_id is None:
            raise PermissionError(
                "Select or register a personal study profile before accessing Anki."
            )
        if profile.owner_user_id != context.user_id:
            raise PermissionError(
                f"Study profile {profile.profile_id} belongs to another user."
            )
        if self.required_user_ids and context.user_id not in self.required_user_ids:
            raise PermissionError(
                f"Discord user {context.user_id} is not allowed to access Anki."
            )

    def ensure_can_write(
        self,
        *,
        context: DiscordRequestContext,
        profile: StudyProfile,
    ) -> None:
        """Authorize the request; mutation readiness is checked after admission.

        An active write projects ``blocked`` while its durable intent is armed.
        Rejecting that projection here bypasses the gateway's bounded wait.
        The mutation coordinator checks unresolved intents after the runtime
        lane is acquired, before synchronization and before any write.
        """

        self.ensure_can_access(context=context, profile=profile)
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER, str(context.user_id)
        )
        account = self.accounts.account_for_user(user.id) if user is not None else None
        if account is None or account.registration_status != "registered":
            raise AnkiConnectionNotReadyError(
                "Your Anki connection is not ready. Nothing was saved. "
                "Check /setup and wait for initial synchronization to finish."
            )

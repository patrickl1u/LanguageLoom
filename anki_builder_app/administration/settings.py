"""Validated export and import of app-owned user settings."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import cast

from anki_builder_app.users.profile_names import anki_profile_name_for_discord_user
from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.study_profiles.identifiers import (
    remap_imported_profile_id,
)
from anki_builder_app.study_profiles.models import ExampleDifficulty, StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
    AppUser,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationForbiddenError,
    AdministrationNotFoundError,
    AdministrationValidationError,
)

_ACCOUNT_UNCHANGED = object()


@dataclass(frozen=True, slots=True)
class ParsedSettingsImport:
    """A fully validated settings mutation ready for physical provisioning."""

    user: AppUser
    display_name: str
    expected_account: AnkiAccount | None
    account: AnkiAccount | None | object
    profiles: tuple[StudyProfile, ...]
    default_profile_ids: frozenset[str]
    explicit_difficulty_profile_ids: frozenset[str]
    selected_profile_id: str


@dataclass(frozen=True, slots=True)
class UserSettingsTransferService:
    """Export and atomically import canonical user settings."""

    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    runtimes: AnkiRuntimeRepository
    profiles: StudyProfileRepository
    unit_of_work: CanonicalUnitOfWorkFactory
    gateway: AnkiGatewayClientFactory
    provisioner: StudyTargetProvisioner
    bot_config: BotConfig
    target_defaults: StudyTargetDefaults
    audit: AuditEventSink

    def export(self, *, subject_discord_user_id: int) -> dict[str, object]:
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(subject_discord_user_id)),
        )
        owned_profiles = [
            profile
            for profile in self.profiles.list_profiles()
            if profile.owner_user_id == int(subject_discord_user_id)
        ]
        account = (
            self.accounts.account_for_user(user.id)
            if user is not None
            else None
        )
        if user is None and not owned_profiles and account is None:
            raise AdministrationNotFoundError(
                f"Unknown web user: {int(subject_discord_user_id)}"
            )
        selected = self.profiles.selected_profile_for_user(
            subject_discord_user_id
        )
        selected_profile = (
            {
                "profile_id": selected.profile_id,
                "language_pack_id": selected.language_pack_id,
            }
            if selected is not None
            else None
        )
        return {
            "kind": "anki-builder.user-settings",
            "schema_version": 2,
            "source_user_id": int(subject_discord_user_id),
            "user": {
                "display_name": (
                    user.display_name
                    if user is not None
                    else f"Web User {int(subject_discord_user_id)}"
                ),
                "status": user.status if user is not None else "active",
            },
            "selected_profile": selected_profile,
            "profiles": [
                _profile_settings(profile) for profile in owned_profiles
            ],
            "registered_account": (
                {
                    "display_label": account.display_label,
                    "status": account.registration_status,
                    "sync_state": account.registration_payload,
                }
                if account is not None
                else None
            ),
        }

    def import_settings(
        self,
        *,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        payload: object,
    ) -> int:
        operation_id = new_operation_id()
        try:
            parsed = self._parse(
                subject_discord_user_id=subject_discord_user_id,
                payload=payload,
            )
            account = self._provisioning_account(parsed)
            if parsed.profiles:
                self._provision_and_persist_profiles(
                    operation_id=operation_id,
                    actor=actor,
                    subject_discord_user_id=subject_discord_user_id,
                    account=account,
                    parsed=parsed,
                )
            else:
                self._persist_settings(
                    operation_id=operation_id,
                    actor=actor,
                    subject_discord_user_id=subject_discord_user_id,
                    parsed=parsed,
                )
            return len(parsed.profiles)
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.settings.import_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                error=exc,
            )
            raise

    def _persist_settings(
        self,
        *,
        operation_id: str,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        parsed: ParsedSettingsImport,
    ) -> None:
        """Commit canonical settings while any provisioning lane remains held."""

        with self.unit_of_work.open() as work:
            current_user = work.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(subject_discord_user_id)),
            )
            if current_user is None or current_user.id != parsed.user.id:
                raise AdministrationConflictError(
                    "User ownership changed while settings were being imported."
                )
            stored_account = work.accounts.account_for_user(current_user.id)
            self._assert_anki_metadata_write_ready(
                work=work,
                parsed=parsed,
                stored_account=stored_account,
            )
            work.identities.update_user(
                current_user.id,
                parsed.display_name,
                status="active",
            )
            if parsed.account is None:
                if work.targets.targets_for_user(current_user.id):
                    raise AdministrationConflictError(
                        "A registered account cannot be removed while study "
                        "targets still reference it."
                    )
                work.accounts.delete_account_for_user(current_user.id)
                stored_account = None
            elif parsed.account is not _ACCOUNT_UNCHANGED:
                stored_account = work.accounts.upsert_account(
                    _account_for_final_upsert(
                        cast(AnkiAccount, parsed.account),
                        current=stored_account,
                    )
                )
            if parsed.profiles and stored_account is None:
                raise AdministrationConflictError(
                    "Study profiles require an Anki account."
                )
            for profile in parsed.profiles:
                existing = work.targets.target_by_id(profile.profile_id)
                if existing is not None and existing.app_user_id != current_user.id:
                    raise AdministrationForbiddenError(
                        "Study target ownership cannot be changed: "
                        f"{profile.profile_id}"
                    )
                work.targets.upsert_target(
                    _target_from_profile(
                        profile,
                        app_user_id=current_user.id,
                        account_id=cast(AnkiAccount, stored_account).account_id,
                        default_for_language=(
                            profile.profile_id in parsed.default_profile_ids
                        ),
                        existing=existing,
                        difficulty_supplied=(
                            profile.profile_id in parsed.explicit_difficulty_profile_ids
                        ),
                    )
                )
            if parsed.selected_profile_id:
                work.targets.select_target(
                    current_user.id,
                    parsed.selected_profile_id,
                )
            work.audit.record(
                "administration.settings.imported",
                context=AuditContext(
                    operation_id=operation_id,
                    actor_user_id=actor.user_id,
                    subject_user_id=int(subject_discord_user_id),
                ),
                details=actor.audit_details({
                    "profile_ids": [
                        profile.profile_id for profile in parsed.profiles
                    ],
                    "selected_profile_id": parsed.selected_profile_id,
                    "account_action": _account_action(parsed.account),
                }),
            )

    def _parse(
        self,
        *,
        subject_discord_user_id: int,
        payload: object,
    ) -> ParsedSettingsImport:
        data = _object(payload, "settings bundle")
        if data.get("kind") != "anki-builder.user-settings":
            raise AdministrationValidationError(
                "Settings bundle has an unsupported kind."
            )
        if _integer(data.get("schema_version"), "schema version") != 2:
            raise AdministrationValidationError(
                "Settings bundle has an unsupported schema version."
            )
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(subject_discord_user_id)),
        )
        if user is None:
            raise AdministrationNotFoundError(
                f"Unknown web user: {int(subject_discord_user_id)}"
            )
        user_data = _optional_object(data.get("user"), "user")
        display_name = str(
            user_data.get("display_name")
            or f"Web User {int(subject_discord_user_id)}"
        ).strip()
        if not display_name:
            display_name = f"Web User {int(subject_discord_user_id)}"

        expected_account = self.accounts.account_for_user(user.id)
        account = self._parse_account(
            user=user,
            discord_user_id=subject_discord_user_id,
            payload=data,
            display_name=display_name,
            existing=expected_account,
        )
        active_account = (
            expected_account
            if account is _ACCOUNT_UNCHANGED
            else cast(AnkiAccount | None, account)
        )
        profile_items = data.get("profiles", [])
        if not isinstance(profile_items, list):
            raise AdministrationValidationError("Profiles must be a list.")
        source_user_id = _integer(
            data.get("source_user_id", subject_discord_user_id),
            "source user id",
        )
        parsed_profiles: list[StudyProfile] = []
        explicit_difficulties: set[str] = set()
        defaults: set[str] = set()
        remapped_profile_ids: dict[str, str] = {}
        seen_profile_ids: set[str] = set()
        default_languages: set[str] = set()
        for raw_item in profile_items:
            item = _object(raw_item, "profile entry")
            language_pack_id = str(item.get("language_pack_id") or "").strip()
            try:
                defaults_for_language = self.target_defaults.for_language(
                    language_pack_id
                )
            except ValueError as exc:
                raise AdministrationValidationError(str(exc)) from exc
            source_profile_id = str(item.get("profile_id") or "").strip()
            profile_id = _remap_profile_id(
                user_id=subject_discord_user_id,
                source_user_id=source_user_id,
                source_profile_id=source_profile_id,
                language_pack_id=defaults_for_language.language_pack_id,
            )
            if profile_id in seen_profile_ids:
                raise AdministrationValidationError(
                    f"Duplicate imported profile id: {profile_id}"
                )
            seen_profile_ids.add(profile_id)
            difficulty = item.get("example_difficulty", "advanced")
            if not isinstance(difficulty, str) or difficulty not in {"beginner", "advanced"}:
                raise AdministrationValidationError(
                    "Example difficulty must be beginner or advanced."
                )
            if defaults_for_language.language_pack_id != "chinese" and difficulty != "advanced":
                raise AdministrationValidationError(
                    "Beginner example difficulty is supported only for Chinese."
                )
            if "example_difficulty" in item:
                explicit_difficulties.add(profile_id)
            runtime_id = str(item.get("anki_runtime_id") or "").strip()
            runtime = self.runtimes.runtime_by_id(runtime_id)
            if runtime is None or not runtime.enabled:
                raise AdministrationValidationError(
                    f"Anki runtime is unavailable: {runtime_id}"
                )
            if (
                active_account is not None
                and runtime.runtime_id != active_account.anki_runtime_id
            ):
                raise AdministrationValidationError(
                    "Imported profiles must use the runtime assigned to the "
                    "user's Anki account."
                )
            profile = StudyProfile(
                profile_id=profile_id,
                display_name=(
                    str(
                        item.get("display_name")
                        or defaults_for_language.display_name
                    ).strip()
                    or defaults_for_language.display_name
                ),
                anki_runtime_id=runtime.runtime_id,
                deck_name=(
                    str(
                        item.get("deck_name")
                        or defaults_for_language.deck_name
                    ).strip()
                    or defaults_for_language.deck_name
                ),
                model_name=(
                    str(
                        item.get("model_name")
                        or defaults_for_language.model_name
                    ).strip()
                    or defaults_for_language.model_name
                ),
                lookup_deck_name=str(
                    item.get("lookup_deck_name") or ""
                ).strip(),
                source_language=str(
                    item.get("source_language")
                    or defaults_for_language.source_language
                ).strip(),
                target_language=str(
                    item.get("target_language")
                    or defaults_for_language.target_language
                ).strip(),
                language_pack_id=defaults_for_language.language_pack_id,
                card_template_id=str(
                    item.get("card_template_id")
                    or defaults_for_language.card_template_id
                ).strip(),
                owner_user_id=int(subject_discord_user_id),
                example_difficulty=cast(ExampleDifficulty, difficulty),
            )
            if source_profile_id:
                remapped_profile_ids[source_profile_id] = profile.profile_id
            if bool(item.get("default_for_language")):
                if profile.language_pack_id in default_languages:
                    raise AdministrationValidationError(
                        "Only one imported profile can be the default for "
                        f"{profile.language_pack_id}."
                    )
                default_languages.add(profile.language_pack_id)
                defaults.add(profile.profile_id)
            parsed_profiles.append(profile)

        if (
            parsed_profiles
            and expected_account is None
            and account is not None
            and account is not _ACCOUNT_UNCHANGED
        ):
            raise AdministrationValidationError(
                "A first-time Anki account settings import cannot also include "
                "study profiles. Import or register the account first, confirm "
                "that its existing physical Anki profile is available, then "
                "import the study profiles."
            )
        selected_profile_id = _selected_profile_id(
            payload=data.get("selected_profile"),
            subject_discord_user_id=subject_discord_user_id,
            source_user_id=source_user_id,
            remapped_profile_ids=remapped_profile_ids,
            profiles=parsed_profiles,
            default_profile_ids=defaults,
            repository=self.profiles,
        )
        if parsed_profiles and active_account is None:
            raise AdministrationValidationError(
                "Imported study profiles require an Anki account."
            )
        return ParsedSettingsImport(
            user=user,
            display_name=display_name,
            expected_account=expected_account,
            account=account,
            profiles=tuple(parsed_profiles),
            default_profile_ids=frozenset(defaults),
            explicit_difficulty_profile_ids=frozenset(explicit_difficulties),
            selected_profile_id=selected_profile_id,
        )

    def _parse_account(
        self,
        *,
        user: AppUser,
        discord_user_id: int,
        payload: dict[str, object],
        display_name: str,
        existing: AnkiAccount | None,
    ) -> AnkiAccount | None | object:
        if "registered_account" not in payload:
            return _ACCOUNT_UNCHANGED
        raw_account = payload.get("registered_account")
        if raw_account is None:
            return None
        account_data = _object(raw_account, "registered account")
        runtime_id = (
            existing.anki_runtime_id
            if existing is not None
            else self.bot_config.anki_runtime_id
        )
        runtime = self.runtimes.runtime_by_id(runtime_id)
        if runtime is None or not runtime.enabled:
            raise AdministrationValidationError(
                f"Anki runtime is unavailable: {runtime_id}"
            )
        status = str(account_data.get("status") or "active").strip()
        if status not in {"active", "registered", "disabled"}:
            raise AdministrationValidationError(
                f"Unsupported registered account status: {status}"
            )
        return AnkiAccount(
            account_id=existing.account_id if existing else f"user-{user.id}",
            app_user_id=user.id,
            display_label=str(
                account_data.get("display_label") or display_name
            ).strip(),
            anki_runtime_id=runtime.runtime_id,
            anki_profile_name=(
                existing.anki_profile_name
                if existing is not None
                else anki_profile_name_for_discord_user(discord_user_id)
            ),
            registration_status=(
                "disabled" if status == "disabled" else "registered"
            ),
            sync_status=existing.sync_status if existing else "idle",
            last_sync_at=existing.last_sync_at if existing else "",
            last_sync_error=existing.last_sync_error if existing else "",
            registration_payload_json=json.dumps(
                account_data.get("sync_state") or {},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            created_at=existing.created_at if existing else "",
            updated_at=existing.updated_at if existing else "",
        )

    def _provisioning_account(
        self,
        parsed: ParsedSettingsImport,
    ) -> AnkiAccount | None:
        if parsed.account is _ACCOUNT_UNCHANGED:
            return parsed.expected_account
        return cast(AnkiAccount | None, parsed.account)

    def _assert_anki_metadata_write_ready(
        self,
        *,
        work: CanonicalUnitOfWork,
        parsed: ParsedSettingsImport,
        stored_account: AnkiAccount | None,
    ) -> None:
        """Fence account and target writes against collection operations."""

        changes_anki_metadata = (
            parsed.account is not _ACCOUNT_UNCHANGED
            or bool(parsed.profiles)
            or bool(parsed.selected_profile_id)
        )
        if not changes_anki_metadata:
            return

        expected_account = parsed.expected_account
        if expected_account is None:
            if stored_account is not None:
                raise AdministrationConflictError(
                    "Anki account binding changed while settings were being imported."
                )
        else:
            if not _same_account_binding(stored_account, expected_account):
                raise AdministrationConflictError(
                    "Anki account binding changed while settings were being imported."
                )
            assert stored_account is not None
            if stored_account.registration_status != "registered":
                raise AdministrationConflictError(
                    "Anki account is not registered; settings import cannot change "
                    "its account or study-target metadata."
                )

        app_user_id = parsed.user.id
        if work.sync_queue.has_active_lease(app_user_id):
            raise AdministrationBusyError(
                "Anki synchronization is active; retry settings import after "
                "the active sync finishes."
            )
        if work.mutation_outcomes.has_unresolved_for_user(app_user_id):
            raise AdministrationBusyError(
                "An Anki mutation is unresolved; recover it before importing "
                "settings."
            )
        if work.sync_queue.has_unfinished_mutation_recovery(app_user_id):
            raise AdministrationBusyError(
                "Anki mutation synchronization is unfinished; wait for recovery "
                "before importing settings."
            )

    def _provision_and_persist_profiles(
        self,
        *,
        operation_id: str,
        actor: AdministrationActor,
        subject_discord_user_id: int,
        account: AnkiAccount | None,
        parsed: ParsedSettingsImport,
    ) -> None:
        if account is None:
            raise AdministrationValidationError(
                "Imported study profiles require an Anki account."
            )
        with self.gateway.open_session(
            AnkiOperationContext(
                operation_id=operation_id,
                operation_name="administration_settings_import",
                runtime_id=account.anki_runtime_id,
                profile_name=account.anki_profile_name,
                account_id=account.account_id,
                app_user_id=account.app_user_id,
                actor_user_id=actor.user_id,
                profile_id=None,
                profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
                profile_sync_state=account.required_sync_state(),
            )
        ) as client:
            for profile in parsed.profiles:
                self.provisioner.ensure_ready(client, profile)
            self._persist_settings(
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=subject_discord_user_id,
                parsed=parsed,
            )


def _profile_settings(profile: StudyProfile) -> dict[str, object]:
    return {
        "profile_id": profile.profile_id,
        "display_name": profile.display_name,
        "anki_runtime_id": profile.anki_runtime_id,
        "deck_name": profile.deck_name,
        "lookup_deck_name": profile.lookup_deck_name,
        "model_name": profile.model_name,
        "source_language": profile.source_language,
        "target_language": profile.target_language,
        "language_pack_id": profile.language_pack_id,
        "card_template_id": profile.card_template_id,
        "default_for_language": profile.is_default,
        "example_difficulty": profile.example_difficulty,
    }


def _target_from_profile(
    profile: StudyProfile,
    *,
    app_user_id: int,
    account_id: str,
    default_for_language: bool,
    existing: StudyTarget | None,
    difficulty_supplied: bool,
) -> StudyTarget:
    return StudyTarget(
        target_id=profile.profile_id,
        app_user_id=app_user_id,
        anki_account_id=account_id,
        display_name=profile.display_name,
        source_language=profile.source_language,
        target_language=profile.target_language,
        language_pack_id=profile.language_pack_id,
        card_template_id=profile.card_template_id,
        deck_name=profile.deck_name,
        lookup_deck_name=profile.lookup_deck_name,
        model_name=profile.model_name,
        enabled=True,
        default_for_language=default_for_language,
        guild_id=profile.guild_id,
        channel_id=profile.channel_id,
        created_at=existing.created_at if existing is not None else "",
        updated_at=existing.updated_at if existing is not None else "",
        example_difficulty=(
            existing.example_difficulty
            if existing is not None and not difficulty_supplied and profile.language_pack_id == "chinese"
            else profile.example_difficulty
        ),
    )


def _object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AdministrationValidationError(f"{label.title()} must be a JSON object.")
    return {str(key): item for key, item in value.items()}


def _optional_object(value: object, label: str) -> dict[str, object]:
    if value is None:
        return {}
    return _object(value, label)


def _integer(value: object, label: str) -> int:
    try:
        return int(cast(int | str, value))
    except (TypeError, ValueError) as exc:
        raise AdministrationValidationError(
            f"{label.title()} must be an integer."
        ) from exc


def _remap_profile_id(
    *,
    user_id: int,
    source_user_id: int,
    source_profile_id: str,
    language_pack_id: str,
) -> str:
    return remap_imported_profile_id(
        user_id=user_id,
        source_user_id=source_user_id,
        source_profile_id=source_profile_id,
        language_pack_id=language_pack_id,
    )


def _selected_profile_id(
    *,
    payload: object,
    subject_discord_user_id: int,
    source_user_id: int,
    remapped_profile_ids: dict[str, str],
    profiles: list[StudyProfile],
    default_profile_ids: set[str],
    repository: StudyProfileRepository,
) -> str:
    selected_data = _optional_object(payload, "selected profile")
    source_profile_id = str(selected_data.get("profile_id") or "").strip()
    selected_language = str(
        selected_data.get("language_pack_id") or ""
    ).strip()
    selected_profile_id = ""
    if source_profile_id:
        selected_profile_id = remapped_profile_ids.get(
            source_profile_id,
        ) or _remap_profile_id(
            user_id=subject_discord_user_id,
            source_user_id=source_user_id,
            source_profile_id=source_profile_id,
            language_pack_id=selected_language,
        )
    elif selected_language:
        selected_profile_id = next(
            (
                profile.profile_id
                for profile in profiles
                if profile.language_pack_id == selected_language
                and profile.profile_id in default_profile_ids
            ),
            "",
        )
        if not selected_profile_id:
            existing = repository.default_profile_for_user_language(
                subject_discord_user_id,
                selected_language,
            )
            selected_profile_id = (
                existing.profile_id if existing is not None else ""
            )
    if selected_profile_id:
        imported_ids = {profile.profile_id for profile in profiles}
        existing = repository.profile_by_id(selected_profile_id)
        if selected_profile_id not in imported_ids and (
            existing is None
            or existing.owner_user_id != int(subject_discord_user_id)
        ):
            raise AdministrationValidationError(
                f"Selected study profile is unavailable: {selected_profile_id}"
            )
    return selected_profile_id


def _account_action(account: AnkiAccount | None | object) -> str:
    if account is _ACCOUNT_UNCHANGED:
        return "unchanged"
    if account is None:
        return "deleted"
    return "upserted"


def _same_account_binding(
    current: AnkiAccount | None,
    expected: AnkiAccount,
) -> bool:
    """Return whether the physical-profile ownership envelope is unchanged."""

    return (
        current is not None
        and current.account_id == expected.account_id
        and current.app_user_id == expected.app_user_id
        and current.anki_runtime_id == expected.anki_runtime_id
        and current.anki_profile_name == expected.anki_profile_name
    )


def _account_for_final_upsert(
    imported: AnkiAccount,
    *,
    current: AnkiAccount | None,
) -> AnkiAccount:
    """Apply imported settings without regressing worker-owned sync projection."""

    if current is None:
        return imported
    return replace(
        current,
        display_label=imported.display_label,
        registration_status=imported.registration_status,
        registration_payload_json=imported.registration_payload_json,
    )

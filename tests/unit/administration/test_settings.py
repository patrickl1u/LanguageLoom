"""Tests for validated user-settings transfer."""

from __future__ import annotations

import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationNotFoundError,
    AdministrationValidationError,
    AdministrationForbiddenError,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.administration.settings import UserSettingsTransferService
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)
from anki_builder_app.users import AnkiAccount


def _service(
    target_defaults: StudyTargetDefaults | None = None,
) -> tuple[UserSettingsTransferService, dict[str, MagicMock]]:
    dependencies = {
        name: MagicMock()
        for name in (
            "identities",
            "accounts",
            "runtimes",
            "profiles",
            "unit_of_work",
            "gateway",
            "provisioner",
            "bot_config",
            "audit",
        )
    }
    service = UserSettingsTransferService(
        **dependencies,
        target_defaults=(
            target_defaults
            if target_defaults is not None
            else default_study_target_defaults()
        ),
    )
    return service, dependencies


def _registered_account(
    *,
    status: str = "registered",
    account_id: str = "account-7",
    runtime_id: str = "primary",
    profile_name: str = "AnkiBuilderUser-22",
) -> AnkiAccount:
    return AnkiAccount(
        account_id=account_id,
        app_user_id=7,
        display_label="Managed Anki",
        anki_runtime_id=runtime_id,
        anki_profile_name=profile_name,
        registration_status=status,
        sync_status="succeeded",
        last_sync_at="2026-08-22T10:00:00Z",
        last_sync_error="",
        registration_payload_json='{"syncKey":"test-sync-key"}',
        created_at="2026-08-01T10:00:00Z",
        updated_at="2026-08-22T10:00:00Z",
    )


def _configure_final_work(
    work: MagicMock,
    *,
    user: object,
    account: AnkiAccount | None,
) -> None:
    work.identities.user_for_identity.return_value = user
    work.accounts.account_for_user.return_value = account
    work.sync_queue.has_active_lease.return_value = False
    work.mutation_outcomes.has_unresolved_for_user.return_value = False
    work.sync_queue.has_unfinished_mutation_recovery.return_value = False


def _profile_import_payload() -> dict[str, object]:
    return {
        "kind": "anki-builder.user-settings",
        "schema_version": 2,
        "profiles": [
            {
                "language_pack_id": "chinese",
                "anki_runtime_id": "primary",
            }
        ],
    }


def _account_import_payload() -> dict[str, object]:
    return {
        "kind": "anki-builder.user-settings",
        "schema_version": 2,
        "profiles": [],
        "registered_account": {
            "display_label": "Imported Anki",
            "status": "registered",
            "sync_state": {"syncKey": "imported-sync-key"},
        },
    }


class UserSettingsTransferServiceTests(unittest.TestCase):
    def test_difficulty_round_trip_and_legacy_import(self) -> None:
        for difficulty, existing_difficulty, omitted, expected in (
            ("beginner", None, False, "beginner"),
            ("advanced", None, False, "advanced"),
            ("beginner", "advanced", False, "beginner"),
            ("advanced", "beginner", False, "advanced"),
            ("beginner", None, True, "advanced"),
            ("advanced", "beginner", True, "beginner"),
        ):
            with self.subTest(difficulty=difficulty, existing=existing_difficulty, omitted=omitted):
                service, dependencies, work, profile = _difficulty_transfer(difficulty)
                bundle = service.export(subject_discord_user_id=22)
                self.assertEqual(bundle["profiles"][0]["example_difficulty"], difficulty)
                if omitted:
                    del bundle["profiles"][0]["example_difficulty"]
                work.targets.target_by_id.return_value = (
                    SimpleNamespace(app_user_id=7, example_difficulty=existing_difficulty,
                                    created_at="created", updated_at="updated")
                    if existing_difficulty else None
                )
                service.import_settings(
                    actor=AdministrationActor.trusted_web_session("admin-session"),
                    subject_discord_user_id=22, payload=bundle,
                )
                stored = work.targets.upsert_target.call_args.args[0]
                self.assertEqual(stored.example_difficulty, expected)
                self.assertEqual(stored.target_id, profile.profile_id)
                self.assertEqual(stored.app_user_id, 7)

    def test_import_rejects_invalid_difficulty_before_provisioning(self) -> None:
        for language, value in (("chinese", "hard"), ("chinese", None),
                                ("chinese", True), ("japanese", "beginner")):
            with self.subTest(language=language, value=value):
                service, dependencies, work, _ = _difficulty_transfer("beginner")
                bundle = service.export(subject_discord_user_id=22)
                bundle["profiles"].append(dict(
                    bundle["profiles"][0], profile_id="invalid-profile",
                    language_pack_id=language, example_difficulty=value,
                ))
                with self.assertRaises(AdministrationValidationError):
                    service.import_settings(
                        actor=AdministrationActor.trusted_web_session("admin-session"),
                        subject_discord_user_id=22, payload=bundle,
                    )
                dependencies["provisioner"].ensure_ready.assert_not_called()
                dependencies["unit_of_work"].open.assert_not_called()
                work.targets.upsert_target.assert_not_called()

    def test_japanese_import_stays_advanced_even_when_replacing_chinese_target(self) -> None:
        for omitted in (True, False):
            with self.subTest(omitted=omitted):
                service, _, work, _ = _difficulty_transfer("beginner")
                bundle = service.export(subject_discord_user_id=22)
                bundle["profiles"][0].update(language_pack_id="japanese", example_difficulty="advanced")
                if omitted:
                    del bundle["profiles"][0]["example_difficulty"]
                work.targets.target_by_id.return_value = SimpleNamespace(
                    app_user_id=7, example_difficulty="beginner", created_at="", updated_at="",
                )
                service.import_settings(
                    actor=AdministrationActor.trusted_web_session("admin-session"),
                    subject_discord_user_id=22, payload=bundle,
                )
                self.assertEqual(work.targets.upsert_target.call_args.args[0].example_difficulty, "advanced")

    def test_explicit_difficulty_cannot_overwrite_another_users_target(self) -> None:
        service, _, work, _ = _difficulty_transfer("beginner")
        bundle = service.export(subject_discord_user_id=22)
        work.targets.target_by_id.return_value = SimpleNamespace(app_user_id=8)
        with self.assertRaises(AdministrationForbiddenError):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22, payload=bundle,
            )
        work.targets.upsert_target.assert_not_called()

    def test_export_serializes_only_owned_profiles_and_registered_account(
        self,
    ) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7, display_name="Managed", status="active")
        owned = SimpleNamespace(
            profile_id="owned",
            display_name="Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese",
            lookup_deck_name="",
            model_name="Japanese",
            source_language="en",
            target_language="ja",
            language_pack_id="japanese",
            card_template_id="japanese-vocab-v1",
            is_default=True,
            owner_user_id=22,
            example_difficulty="advanced",
        )
        other = SimpleNamespace(owner_user_id=33)
        account = SimpleNamespace(
            display_label="Managed Anki",
            registration_status="registered",
            registration_payload={"host_number": 1},
        )
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["profiles"].list_profiles.return_value = [owned, other]
        dependencies["profiles"].selected_profile_for_user.return_value = owned
        dependencies["accounts"].account_for_user.return_value = account

        exported = service.export(subject_discord_user_id=22)

        self.assertEqual(exported["schema_version"], 2)
        self.assertEqual(exported["profiles"][0]["profile_id"], "owned")
        self.assertEqual(exported["selected_profile"]["profile_id"], "owned")
        self.assertEqual(
            exported["registered_account"]["sync_state"],
            {"host_number": 1},
        )

    def test_export_rejects_unknown_user_without_owned_state(self) -> None:
        service, dependencies = _service()
        dependencies["identities"].user_for_identity.return_value = None
        dependencies["profiles"].list_profiles.return_value = []

        with self.assertRaises(AdministrationNotFoundError):
            service.export(subject_discord_user_id=22)

    def test_empty_import_updates_existing_user_and_audits_transaction(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = None
        dependencies["profiles"].selected_profile_for_user.return_value = None
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        work.identities.user_for_identity.return_value = user
        work.accounts.account_for_user.return_value = None

        imported = service.import_settings(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            payload={
                "kind": "anki-builder.user-settings",
                "schema_version": 2,
                "user": {"display_name": "Managed"},
                "profiles": [],
            },
        )

        self.assertEqual(imported, 0)
        work.identities.update_user.assert_called_once_with(
            7,
            "Managed",
            status="active",
        )
        self.assertEqual(
            work.audit.record.call_args.args,
            ("administration.settings.imported",),
        )

    def test_import_validates_bundle_shape(self) -> None:
        service, dependencies = _service()
        invalid_payloads = (
            [],
            {"kind": "wrong", "schema_version": 2},
            {"kind": "anki-builder.user-settings", "schema_version": 1},
        )
        expected_messages = ("JSON object", "unsupported kind", "schema version")
        for payload, message in zip(invalid_payloads, expected_messages, strict=True):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(AdministrationValidationError, message):
                    service.import_settings(
                        actor=AdministrationActor.trusted_web_session(
                            "admin-session"
                        ),
                        subject_discord_user_id=22,
                        payload=payload,
                    )

    def test_import_uses_the_injected_catalog_for_omitted_profile_fields(
        self,
    ) -> None:
        configured = LanguageProfileDefaults(
            language_pack_id="configured-japanese",
            card_template_id="configured-template",
            source_language="fr",
            target_language="ja",
            deck_name="Configured Deck",
            model_name="Configured Model",
            display_name="Configured Japanese",
        )
        service, dependencies = _service(
            StudyTargetDefaults({"configured-japanese": configured})
        )
        user = SimpleNamespace(id=7)
        account = SimpleNamespace(
            account_id="account-7",
            app_user_id=7,
            anki_runtime_id="primary",
            anki_profile_name="AnkiBuilderUser-22",
            registration_status="registered",
            required_sync_state=lambda: {},
        )
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=account)
        work.targets.target_by_id.return_value = None

        imported = service.import_settings(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            payload={
                "kind": "anki-builder.user-settings",
                "schema_version": 2,
                "profiles": [
                    {
                        "language_pack_id": "configured-japanese",
                        "anki_runtime_id": "primary",
                    }
                ],
            },
        )

        stored = work.targets.upsert_target.call_args.args[0]
        self.assertEqual(imported, 1)
        self.assertEqual(stored.display_name, "Configured Japanese")
        self.assertEqual(stored.deck_name, "Configured Deck")
        self.assertEqual(stored.model_name, "Configured Model")
        self.assertEqual(stored.source_language, "fr")
        self.assertEqual(stored.target_language, "ja")
        self.assertEqual(stored.card_template_id, "configured-template")

    def test_profile_import_does_not_overwrite_maintenance_acquired_after_provisioning(
        self,
    ) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(
            work,
            user=user,
            account=replace(account, registration_status="maintenance"),
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "not registered",
        ):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=_profile_import_payload(),
            )

        dependencies["provisioner"].ensure_ready.assert_called_once()
        work.accounts.upsert_account.assert_not_called()
        work.accounts.delete_account_for_user.assert_not_called()
        work.targets.upsert_target.assert_not_called()
        work.identities.update_user.assert_not_called()

    def test_profile_import_holds_gateway_lane_through_canonical_commit(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        _configure_final_work(work, user=user, account=account)
        work.targets.target_by_id.return_value = None
        client = MagicMock()
        events: list[str] = []
        lane_active = False

        gateway_context = MagicMock()

        def enter_gateway() -> MagicMock:
            nonlocal lane_active
            lane_active = True
            events.append("gateway-enter")
            return client

        def exit_gateway(*_args: object) -> None:
            nonlocal lane_active
            lane_active = False
            events.append("gateway-exit")

        gateway_context.__enter__.side_effect = enter_gateway
        gateway_context.__exit__.side_effect = exit_gateway
        dependencies["gateway"].open_session.return_value = gateway_context

        unit_of_work_context = MagicMock()

        def enter_unit_of_work() -> MagicMock:
            self.assertTrue(lane_active)
            events.append("uow-enter")
            return work

        def exit_unit_of_work(*_args: object) -> None:
            events.append("uow-exit")

        unit_of_work_context.__enter__.side_effect = enter_unit_of_work
        unit_of_work_context.__exit__.side_effect = exit_unit_of_work
        dependencies["unit_of_work"].open.return_value = unit_of_work_context
        dependencies["provisioner"].ensure_ready.side_effect = (
            lambda *_args: events.append("provision")
        )
        work.targets.upsert_target.side_effect = (
            lambda *_args: events.append("target-upsert")
        )

        service.import_settings(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            payload=_profile_import_payload(),
        )

        self.assertEqual(
            events,
            [
                "gateway-enter",
                "provision",
                "uow-enter",
                "target-upsert",
                "uow-exit",
                "gateway-exit",
            ],
        )

    def test_unchanged_account_profile_import_refuses_armed_mutation(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=account)
        work.mutation_outcomes.has_unresolved_for_user.return_value = True

        with self.assertRaisesRegex(AdministrationBusyError, "unresolved"):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=_profile_import_payload(),
            )

        dependencies["provisioner"].ensure_ready.assert_called_once()
        work.targets.upsert_target.assert_not_called()
        work.accounts.upsert_account.assert_not_called()

    def test_account_replacement_refuses_queued_mutation_recovery(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=account)
        work.sync_queue.has_unfinished_mutation_recovery.return_value = True

        with self.assertRaisesRegex(AdministrationBusyError, "unfinished"):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=_account_import_payload(),
            )

        work.accounts.upsert_account.assert_not_called()
        work.identities.update_user.assert_not_called()

    def test_account_replacement_refuses_active_sync_lease(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=account)
        work.sync_queue.has_active_lease.return_value = True

        with self.assertRaisesRegex(AdministrationBusyError, "active sync"):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=_account_import_payload(),
            )

        work.accounts.upsert_account.assert_not_called()
        work.identities.update_user.assert_not_called()

    def test_account_replacement_preserves_newer_worker_sync_projection(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        parsed_account = replace(
            _registered_account(),
            sync_status="pending",
            last_sync_at="2026-08-20T10:00:00Z",
            last_sync_error="old failure",
        )
        current_account = replace(
            parsed_account,
            sync_status="succeeded",
            last_sync_at="2026-08-22T11:00:00Z",
            last_sync_error="",
            registration_payload_json='{"syncKey":"fresh-worker-key"}',
            updated_at="2026-08-22T11:00:00Z",
        )
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = parsed_account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=current_account)

        service.import_settings(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            payload=_account_import_payload(),
        )

        stored = work.accounts.upsert_account.call_args.args[0]
        self.assertEqual(stored.display_label, "Imported Anki")
        self.assertEqual(
            stored.registration_payload_json,
            '{"syncKey":"imported-sync-key"}',
        )
        self.assertEqual(stored.sync_status, "succeeded")
        self.assertEqual(stored.last_sync_at, "2026-08-22T11:00:00Z")
        self.assertEqual(stored.last_sync_error, "")
        self.assertEqual(stored.updated_at, "2026-08-22T11:00:00Z")

    def test_account_removal_refuses_changed_existing_binding(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        account = _registered_account()
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = account
        dependencies["profiles"].selected_profile_for_user.return_value = None
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(
            work,
            user=user,
            account=replace(account, anki_profile_name="replacement-profile"),
        )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "binding changed",
        ):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload={
                    "kind": "anki-builder.user-settings",
                    "schema_version": 2,
                    "profiles": [],
                    "registered_account": None,
                },
            )

        work.accounts.delete_account_for_user.assert_not_called()
        work.identities.update_user.assert_not_called()

    def test_clean_first_account_import_is_allowed(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = None
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["bot_config"].anki_runtime_id = "primary"
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=None)

        imported = service.import_settings(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            payload=_account_import_payload(),
        )

        stored = work.accounts.upsert_account.call_args.args[0]
        self.assertEqual(imported, 0)
        self.assertEqual(stored.account_id, "user-7")
        self.assertEqual(stored.anki_profile_name, "AnkiBuilderUser-22")
        work.sync_queue.has_active_lease.assert_called_once_with(7)
        work.mutation_outcomes.has_unresolved_for_user.assert_called_once_with(7)
        work.sync_queue.has_unfinished_mutation_recovery.assert_called_once_with(7)

    def test_first_account_import_with_profiles_requires_explicit_two_step_setup(
        self,
    ) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = None
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["bot_config"].anki_runtime_id = "primary"
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        payload = _account_import_payload()
        payload["profiles"] = _profile_import_payload()["profiles"]

        with self.assertRaisesRegex(
            AdministrationValidationError,
            "first-time Anki account.*cannot also include study profiles",
        ):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=payload,
            )

        dependencies["gateway"].open_session.assert_not_called()
        dependencies["provisioner"].ensure_ready.assert_not_called()
        dependencies["unit_of_work"].open.assert_not_called()

    def test_first_account_import_refuses_orphaned_armed_mutation(self) -> None:
        service, dependencies = _service()
        user = SimpleNamespace(id=7)
        dependencies["identities"].user_for_identity.return_value = user
        dependencies["accounts"].account_for_user.return_value = None
        dependencies["profiles"].selected_profile_for_user.return_value = None
        dependencies["bot_config"].anki_runtime_id = "primary"
        dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(
            runtime_id="primary",
            enabled=True,
        )
        work = MagicMock()
        dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
        _configure_final_work(work, user=user, account=None)
        work.mutation_outcomes.has_unresolved_for_user.return_value = True

        with self.assertRaisesRegex(AdministrationBusyError, "unresolved"):
            service.import_settings(
                actor=AdministrationActor.trusted_web_session("admin-session"),
                subject_discord_user_id=22,
                payload=_account_import_payload(),
            )

        work.accounts.upsert_account.assert_not_called()
        work.identities.update_user.assert_not_called()


def _difficulty_transfer(difficulty):
    service, dependencies = _service()
    user = SimpleNamespace(id=7, display_name="Managed", status="active")
    account = _registered_account()
    profile = StudyProfile(
        profile_id="owned-chinese", display_name="Chinese", anki_runtime_id="primary",
        deck_name="Chinese", model_name="Chinese", owner_user_id=22,
        example_difficulty=difficulty,
    )
    dependencies["identities"].user_for_identity.return_value = user
    dependencies["accounts"].account_for_user.return_value = account
    dependencies["profiles"].list_profiles.return_value = [profile]
    dependencies["profiles"].selected_profile_for_user.return_value = profile
    dependencies["runtimes"].runtime_by_id.return_value = SimpleNamespace(runtime_id="primary", enabled=True)
    work = MagicMock()
    dependencies["unit_of_work"].open.return_value.__enter__.return_value = work
    _configure_final_work(work, user=user, account=account)
    work.targets.target_by_id.return_value = None
    return service, dependencies, work, profile


if __name__ == "__main__":
    unittest.main()

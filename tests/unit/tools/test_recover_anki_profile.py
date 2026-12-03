"""Tests for the dedicated-profile recovery operator CLI."""

from __future__ import annotations

from dataclasses import replace
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from anki_builder_app.administration.profile_recovery import (
    ProfileRecoveryInspection,
    ProfileRecoveryResult,
    ProfileRecoverySourceRevalidation,
)
from anki_builder_app.tools.recover_anki_profile import main
from anki_builder_app.user_sync.models import (
    ServerDownloadRecoveryPhase,
    ServerDownloadRecoveryRecord,
)


class RecoverAnkiProfileToolTests(unittest.TestCase):
    def test_discover_prints_sanitized_authorization_receipt(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.inspect.return_value = _inspection()
        container.get.return_value = service
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(_discover_arguments())

        self.assertEqual(result, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["inventory_sha256"], "d" * 64)
        self.assertEqual(payload["authorization_sha256"], "c" * 64)
        self.assertNotIn("note_ids", payload)
        service.inspect.assert_called_once()
        self.assertEqual(
            service.inspect.call_args.kwargs["snapshot_path"],
            Path("/snapshot/collection.anki2"),
        )
        container.close.assert_called_once_with()

    def test_discover_alone_accepts_an_unknown_local_note_count(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.inspect.return_value = _inspection()
        container.get.return_value = service
        arguments = _discover_arguments()
        count_index = arguments.index("--expected-local-note-count") + 1
        arguments[count_index] = ""
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(arguments)

        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["local_note_count"], 30)
        request = service.inspect.call_args.args[0]
        self.assertEqual(request.expected_local_note_count, -1)

        recovery = _source_inventory_arguments()
        recovery[recovery.index("--expected-local-note-count") + 1] = ""
        with patch(
            "anki_builder_app.tools.recover_anki_profile.create_app_container"
        ) as create_container:
            with self.assertRaisesRegex(SystemExit, "may only be empty for discover"):
                main(recovery)
        create_container.assert_not_called()

    def test_authorize_passes_exact_digest_floor_and_destination(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.authorize.return_value = _recovery_record()
        container.get.return_value = service
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(
                _authorized_arguments("authorize")
                + ["--confirmation", "DISCARD-AND-DOWNLOAD-123456789012345"]
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {"phase": "authorized", "recovery_job_id": "recovery-job-1"},
        )
        request = service.authorize.call_args.args[0]
        self.assertEqual(request.destination_runtime_id, "recovery-destination")
        self.assertEqual(request.destination_pvc_name, "destination-pvc")
        self.assertEqual(request.source_inventory_sha256, "d" * 64)
        self.assertEqual(request.authorization_sha256, "c" * 64)

    def test_revalidate_source_snapshot_uses_exact_durable_authority(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.revalidate_source_snapshot.return_value = _inspection()
        container.get.return_value = service
        arguments = _authorized_arguments("revalidate-source-snapshot") + [
            "--confirmation",
            "DISCARD-AND-DOWNLOAD-123456789012345",
            "--recovery-job-id",
            "recovery-job-1",
            "--source-collection-snapshot",
            "/snapshot/collection.anki2",
        ]
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(arguments)

        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue()), _inspection_payload())
        service.revalidate_source_snapshot.assert_called_once()
        call = service.revalidate_source_snapshot.call_args
        self.assertEqual(call.kwargs["recovery_job_id"], "recovery-job-1")
        self.assertEqual(
            call.kwargs["snapshot_path"],
            Path("/snapshot/collection.anki2"),
        )
        request = call.args[0]
        self.assertEqual(request.source_inventory_sha256, "d" * 64)
        self.assertEqual(request.authorization_sha256, "c" * 64)
        container.close.assert_called_once_with()

    def test_completed_revalidation_classifier_is_content_free(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.classify_source_snapshot_revalidation.return_value = replace(
            _recovery_record(),
            phase=ServerDownloadRecoveryPhase.COMPLETED,
        )
        container.get.return_value = service
        arguments = _authorized_arguments("classify-source-revalidation") + [
            "--confirmation",
            "DISCARD-AND-DOWNLOAD-123456789012345",
            "--recovery-job-id",
            "recovery-job-1",
        ]
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(arguments)

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {"phase": "completed", "recovery_job_id": "recovery-job-1"},
        )

    def test_authorize_source_inventory_prints_computed_durable_binding(
        self,
    ) -> None:
        container = MagicMock()
        service = MagicMock()
        service.authorize_source_inventory.return_value = _recovery_record()
        container.get.return_value = service
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(
                _source_inventory_arguments()
                + ["--confirmation", "DISCARD-AND-DOWNLOAD-123456789012345"]
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "authorization_sha256": "c" * 64,
                "phase": "authorized",
                "recovery_job_id": "recovery-job-1",
                "source_inventory_sha256": "d" * 64,
            },
        )
        request = service.authorize_source_inventory.call_args.args[0]
        source = service.authorize_source_inventory.call_args.kwargs["source"]
        self.assertEqual(request.authorization_sha256, "")
        self.assertEqual(source.discord_user_id, request.discord_user_id)
        self.assertEqual(source.app_user_id, 4)
        self.assertEqual(source.account_id, "owner-account")
        self.assertEqual(source.runtime_id, "primary")
        self.assertEqual(source.profile_name, "Owned Profile")
        self.assertEqual(source.target_id, "owned-target")
        self.assertEqual(source.deck_name, "Owned Deck")
        self.assertEqual(source.model_name, "Owned Model")

    def test_revalidate_source_inventory_reports_exact_orphaned_authority(
        self,
    ) -> None:
        container = MagicMock()
        service = MagicMock()
        service.revalidate_source_inventory.return_value = (
            ProfileRecoverySourceRevalidation(
                inspection=_inspection(),
                recovery_job_id="recovery-job-1",
                recovery_phase="authorized",
            )
        )
        container.get.return_value = service
        arguments = [
            "revalidate-source-inventory"
            if value == "authorize-source-inventory"
            else value
            for value in _source_inventory_arguments()
        ] + [
            "--confirmation",
            "DISCARD-AND-DOWNLOAD-123456789012345",
            "--source-collection-snapshot",
            "/snapshot/collection.anki2",
        ]
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.recover_anki_profile.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(arguments)

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue()),
            {
                "inspection": _inspection_payload(),
                "recovery_job_id": "recovery-job-1",
                "recovery_phase": "authorized",
            },
        )
        call = service.revalidate_source_inventory.call_args
        self.assertEqual(
            call.kwargs["snapshot_path"], Path("/snapshot/collection.anki2")
        )
        self.assertEqual(call.kwargs["source"].inventory_sha256, "d" * 64)

    def test_authorize_source_inventory_rejects_ambiguous_inputs_before_composition(
        self,
    ) -> None:
        for arguments, message in (
            (
                _arguments("authorize-source-inventory")
                + ["--source-inventory-sha256", "d" * 64],
                "expected-source-app-user-id",
            ),
            (
                _source_inventory_arguments() + ["--authorization-sha256", "c" * 64],
                "computes --authorization-sha256",
            ),
            (
                _discover_arguments()
                + ["--expected-source-account-id", "owner-account"],
                "only valid for source-inventory",
            ),
        ):
            with (
                self.subTest(message=message),
                patch(
                    "anki_builder_app.tools.recover_anki_profile.create_app_container"
                ) as create_container,
            ):
                with self.assertRaisesRegex(SystemExit, message):
                    main(arguments)
            create_container.assert_not_called()

    def test_discover_requires_snapshot_and_other_operations_reject_it(self) -> None:
        for arguments, message in (
            (_arguments("discover"), "source-collection-snapshot"),
            (
                _arguments("authorize")
                + [
                    "--source-collection-snapshot",
                    "/snapshot/collection.anki2",
                ],
                "only valid for discover",
            ),
        ):
            with (
                self.subTest(message=message),
                patch(
                    "anki_builder_app.tools.recover_anki_profile.create_app_container"
                ) as create_container,
            ):
                with self.assertRaisesRegex(SystemExit, message):
                    main(arguments)
            create_container.assert_not_called()

    def test_recover_writes_atomic_content_free_destination_marker(self) -> None:
        container = MagicMock()
        service = MagicMock()
        result_value = _result()
        service.recover.return_value = result_value
        container.get.return_value = service
        with TemporaryDirectory() as temp_dir:
            marker = Path(temp_dir) / ".anki-builder-recovery-receipt"
            with (
                patch(
                    "anki_builder_app.tools.recover_anki_profile.create_app_container",
                    return_value=container,
                ),
                patch(
                    "anki_builder_app.tools.recover_anki_profile.load_app_config",
                    return_value=object(),
                ),
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                result = main(
                    _authorized_arguments("recover")
                    + [
                        "--confirmation",
                        "DISCARD-AND-DOWNLOAD-123456789012345",
                        "--recovery-job-id",
                        "recovery-job-1",
                        "--recovery-receipt-marker",
                        str(marker),
                    ]
                )
            payload = json.loads(marker.read_text(encoding="utf-8"))

        self.assertEqual(result, 0)
        self.assertEqual(payload, result_value.marker_payload())
        self.assertEqual(payload["phase"], "completed")
        self.assertNotIn("syncKey", json.dumps(payload))
        self.assertNotIn("media_sync_job_id", payload)

    def test_recover_requires_exact_job_and_marker_before_composition(self) -> None:
        for extra, message in (
            (
                [
                    "--confirmation",
                    "DISCARD-AND-DOWNLOAD-123456789012345",
                    "--recovery-receipt-marker",
                    "/destination/.anki-builder-recovery-receipt",
                ],
                "recovery-job-id",
            ),
            (
                [
                    "--confirmation",
                    "DISCARD-AND-DOWNLOAD-123456789012345",
                    "--recovery-job-id",
                    "recovery-job-1",
                ],
                "recovery-receipt-marker",
            ),
        ):
            with (
                self.subTest(message=message),
                patch(
                    "anki_builder_app.tools.recover_anki_profile.create_app_container"
                ) as create_container,
            ):
                with self.assertRaisesRegex(SystemExit, message):
                    main(_authorized_arguments("recover") + extra)
            create_container.assert_not_called()

    def test_upload_operation_remains_absent(self) -> None:
        with (
            patch(
                "anki_builder_app.tools.recover_anki_profile.create_app_container"
            ) as create_container,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            with self.assertRaises(SystemExit) as raised:
                main(_arguments("upload"))

        self.assertEqual(raised.exception.code, 2)
        create_container.assert_not_called()


def _arguments(operation: str) -> list[str]:
    return [
        operation,
        "--discord-user-id",
        "123456789012345",
        "--expected-profile-name",
        "Owned Profile",
        "--expected-target-id",
        "owned-target",
        "--expected-deck-name",
        "Owned Deck",
        "--expected-local-note-count",
        "30",
        "--minimum-authoritative-card-count",
        "11000",
        "--destination-runtime-id",
        "recovery-destination",
        "--destination-pvc-name",
        "destination-pvc",
    ]


def _authorized_arguments(operation: str) -> list[str]:
    return _arguments(operation) + [
        "--source-inventory-sha256",
        "d" * 64,
        "--authorization-sha256",
        "c" * 64,
    ]


def _discover_arguments() -> list[str]:
    return _arguments("discover") + [
        "--source-collection-snapshot",
        "/snapshot/collection.anki2",
    ]


def _source_inventory_arguments() -> list[str]:
    return _arguments("authorize-source-inventory") + [
        "--source-inventory-sha256",
        "d" * 64,
        "--expected-source-app-user-id",
        "4",
        "--expected-source-account-id",
        "owner-account",
        "--expected-source-runtime-id",
        "primary",
        "--expected-source-model-name",
        "Owned Model",
    ]


def _inspection() -> ProfileRecoveryInspection:
    return ProfileRecoveryInspection(
        app_user_id=4,
        account_id="owner-account",
        runtime_id="primary",
        profile_name="Owned Profile",
        target_id="owned-target",
        deck_name="Owned Deck",
        model_name="Owned Model",
        local_note_count=30,
        local_card_count=30,
        target_card_count=12,
        target_deck_present=True,
        target_model_present=True,
        inventory_sha256="d" * 64,
        authorization_sha256="c" * 64,
        destination_runtime_id="recovery-destination",
        destination_pvc_name="destination-pvc",
    )


def _inspection_payload() -> dict[str, object]:
    inspection = _inspection()
    return {
        "account_id": inspection.account_id,
        "app_user_id": inspection.app_user_id,
        "authorization_sha256": inspection.authorization_sha256,
        "deck_name": inspection.deck_name,
        "destination_pvc_name": inspection.destination_pvc_name,
        "destination_runtime_id": inspection.destination_runtime_id,
        "inventory_sha256": inspection.inventory_sha256,
        "local_card_count": inspection.local_card_count,
        "local_note_count": inspection.local_note_count,
        "model_name": inspection.model_name,
        "profile_name": inspection.profile_name,
        "runtime_id": inspection.runtime_id,
        "target_card_count": inspection.target_card_count,
        "target_deck_present": inspection.target_deck_present,
        "target_id": inspection.target_id,
        "target_model_present": inspection.target_model_present,
    }


def _recovery_record() -> ServerDownloadRecoveryRecord:
    return ServerDownloadRecoveryRecord(
        sync_job_id="recovery-job-1",
        app_user_id=4,
        operation_id="operation-1",
        discord_user_id=123456789012345,
        maintenance_owner="maintenance:profile_recovery:operation-1",
        account_id="owner-account",
        source_runtime_id="primary",
        destination_runtime_id="recovery-destination",
        destination_pvc_name="destination-pvc",
        profile_name="Owned Profile",
        target_id="owned-target",
        deck_name="Owned Deck",
        model_name="Owned Model",
        source_inventory_sha256="d" * 64,
        registration_state_sha256="a" * 64,
        target_snapshot_sha256="b" * 64,
        authorization_sha256="c" * 64,
        expected_local_note_count=30,
        minimum_authoritative_card_count=11000,
        phase=ServerDownloadRecoveryPhase.AUTHORIZED,
    )


def _result() -> ProfileRecoveryResult:
    return ProfileRecoveryResult(
        inspection=replace_inspection_runtime(_inspection()),
        recovery_job_id="recovery-job-1",
        phase=ServerDownloadRecoveryPhase.COMPLETED,
        downloaded=True,
        media_complete=True,
        media_inventory_sha256="e" * 64,
        referenced_media_count=2,
        retrievable_media_count=2,
        discarded_mutation_count=1,
        discarded_mutation_ids_sha256="f" * 64,
        discarded_auto_split_mutation_count=1,
        discarded_auto_split_mutation_ids_sha256="1" * 64,
        superseded_sync_job_count=2,
    )


def replace_inspection_runtime(
    inspection: ProfileRecoveryInspection,
) -> ProfileRecoveryInspection:
    return ProfileRecoveryInspection(
        app_user_id=inspection.app_user_id,
        account_id=inspection.account_id,
        runtime_id="recovery-destination",
        profile_name=inspection.profile_name,
        target_id=inspection.target_id,
        deck_name=inspection.deck_name,
        model_name=inspection.model_name,
        local_note_count=inspection.local_note_count,
        local_card_count=inspection.local_card_count,
        target_card_count=inspection.target_card_count,
        target_deck_present=True,
        target_model_present=True,
        inventory_sha256=inspection.inventory_sha256,
        authorization_sha256=inspection.authorization_sha256,
        destination_runtime_id=inspection.destination_runtime_id,
        destination_pvc_name=inspection.destination_pvc_name,
    )


if __name__ == "__main__":
    unittest.main()

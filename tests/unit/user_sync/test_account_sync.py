"""Tests for physical Anki account synchronization."""

from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.models import AnkiSyncErrorCode, AnkiSyncMode
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.user_sync.account_sync import (
    AnkiAccountSyncService,
    AnkiFullDownloadRefusedError,
)
from anki_builder_app.users import AnkiAccount


class AnkiAccountSyncServiceTests(unittest.TestCase):
    def test_established_or_legacy_empty_collection_never_downloads_automatically(self):
        for account in (_account(), replace(_account(), registration_status="syncing")):
            with self.subTest(status=account.registration_status):
                client = _Client(exported_state=None, require_full_download=True, note_ids=[])
                with self.assertRaises(AnkiSyncError):
                    AnkiAccountSyncService(_Provisioner()).synchronize(
                        client, account, [], allow_full_download=True, renew_lease=lambda: None
                    )
                self.assertEqual(client.full_download_calls, [])
                self.assertNotIn(("findNotes", {"query": ""}), client.calls)

    def test_sync_provisions_every_profile_and_exports_stable_state(self) -> None:
        provisioner = _Provisioner()
        client = _Client(exported_state={"syncKey": "after", "hostNum": 2})
        renewals: list[None] = []
        service = AnkiAccountSyncService(provisioner)
        profiles = [_profile("chinese"), _profile("japanese")]

        result = service.synchronize(
            client,
            _account(),
            profiles,
            allow_full_download=True,
            renew_lease=lambda: renewals.append(None),
        )

        self.assertEqual(
            result.registration_payload_json,
            '{"hostNum": 2, "syncKey": "after"}',
        )
        self.assertFalse(result.media_pending)
        self.assertEqual(provisioner.profiles, profiles)
        self.assertEqual(
            [action for action, _params in client.calls],
            [
                "version",
                "ankiBuilderExportSyncState",
            ],
        )
        self.assertEqual(
            client.sync_calls,
            [(False, 600), (False, 600)],
        )
        self.assertEqual(client.media_calls, [60])
        self.assertEqual(len(renewals), 6)

    def test_required_full_sync_downloads_only_an_empty_collection(self) -> None:
        provisioner = _Provisioner()
        client = _Client(
            exported_state="opaque-state",
            require_full_download=True,
            note_ids=[],
        )
        service = AnkiAccountSyncService(provisioner)

        result = service.synchronize(
            client,
            _initial_account(),
            [_profile("chinese")],
            allow_full_download=True,
            renew_lease=lambda: None,
        )

        self.assertEqual(result.registration_payload_json, "opaque-state")
        self.assertIn(("findNotes", {"query": ""}), client.calls)
        self.assertEqual(client.full_download_calls, [600])

    def test_required_full_sync_refuses_to_replace_nonempty_collection(
        self,
    ) -> None:
        service = AnkiAccountSyncService(_Provisioner())
        client = _Client(
            exported_state=None,
            require_full_download=True,
            note_ids=[101],
        )

        with self.assertRaisesRegex(
            AnkiFullDownloadRefusedError,
            "refusing destructive Anki full download",
        ):
            service.synchronize(
                client,
                _initial_account(),
                [],
                allow_full_download=True,
                renew_lease=lambda: None,
            )

        self.assertEqual(client.full_download_calls, [])

    def test_mutation_recovery_never_full_downloads_an_empty_collection(
        self,
    ) -> None:
        service = AnkiAccountSyncService(_Provisioner())
        client = _Client(
            exported_state=None,
            require_full_download=True,
            note_ids=[],
        )

        with self.assertRaises(AnkiSyncError) as raised:
            service.synchronize(
                client,
                _account(),
                [],
                allow_full_download=False,
                renew_lease=lambda: None,
            )

        self.assertIs(
            raised.exception.code,
            AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
        )
        self.assertNotIn(("findNotes", {"query": ""}), client.calls)
        self.assertEqual(client.full_download_calls, [])

    def test_media_deadline_yields_a_resumable_slice(self) -> None:
        client = _Client(
            exported_state={"syncKey": "after"},
            defer_media=True,
        )

        result = AnkiAccountSyncService(_Provisioner()).continue_media(
            client,
            renew_lease=lambda: None,
        )

        self.assertTrue(result.media_pending)
        self.assertEqual(result.registration_payload_json, '{"syncKey": "after"}')
        self.assertEqual(client.sync_calls, [])
        self.assertEqual(client.media_calls, [60])

    def test_non_full_sync_failure_is_not_treated_as_a_download_request(self) -> None:
        client = _Client(
            exported_state=None,
            collection_error=_sync_error(AnkiSyncErrorCode.DEADLINE_EXCEEDED),
        )

        with self.assertRaises(AnkiSyncError) as raised:
            AnkiAccountSyncService(_Provisioner()).synchronize(
                client,
                _account(),
                [],
                allow_full_download=True,
                renew_lease=lambda: None,
            )

        self.assertIs(raised.exception.code, AnkiSyncErrorCode.DEADLINE_EXCEEDED)
        self.assertEqual(client.full_download_calls, [])

    def test_quarantined_media_deadline_is_not_rescheduled(self) -> None:
        client = _Client(
            exported_state=None,
            media_error=AnkiSyncError(
                job_id="job",
                mode=AnkiSyncMode.COLLECTION_AND_MEDIA,
                code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
                message="runtime remained busy",
                retryable=False,
                runtime_quarantined=True,
            ),
        )

        with self.assertRaises(AnkiSyncError) as raised:
            AnkiAccountSyncService(_Provisioner()).continue_media(
                client,
                renew_lease=lambda: None,
            )

        self.assertTrue(raised.exception.runtime_quarantined)

    def test_exported_json_text_is_canonicalized(self) -> None:
        result = AnkiAccountSyncService(_Provisioner()).continue_media(
            _Client(exported_state='{"syncKey":"after","hostNum":2}'),
            renew_lease=lambda: None,
        )

        self.assertEqual(
            result.registration_payload_json,
            '{"hostNum": 2, "syncKey": "after"}',
        )


class _Provisioner:
    def __init__(self) -> None:
        self.profiles: list[StudyProfile] = []

    def ensure_ready(self, client: object, profile: StudyProfile) -> None:
        if not isinstance(client, _Client):
            raise AssertionError(client)
        self.profiles.append(profile)


class _Client:
    def __init__(
        self,
        *,
        exported_state: object,
        require_full_download: bool = False,
        note_ids: list[int] | None = None,
        defer_media: bool = False,
        collection_error: AnkiSyncError | None = None,
        media_error: AnkiSyncError | None = None,
    ) -> None:
        self.exported_state = exported_state
        self.require_full_download = require_full_download
        self.note_ids = note_ids or []
        self.defer_media = defer_media
        self.collection_error = collection_error
        self.media_error = media_error
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.sync_calls: list[tuple[bool, float]] = []
        self.media_calls: list[float] = []
        self.full_download_calls: list[float] = []
        self._collection_calls = 0

    def invoke(
        self,
        action: str,
        params: dict[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> object:
        del timeout_seconds, deadline_monotonic
        payload = params or {}
        self.calls.append((action, payload))
        if action == "findNotes":
            return self.note_ids
        if action == "ankiBuilderExportSyncState":
            return self.exported_state
        return None

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        self.sync_calls.append((include_media, timeout_seconds))
        if not include_media:
            self._collection_calls += 1
            if self.collection_error is not None:
                raise self.collection_error
            if self.require_full_download and self._collection_calls == 1:
                raise _sync_error(AnkiSyncErrorCode.FULL_SYNC_REQUIRED)
        if include_media:
            raise AssertionError("media must not repeat collection sync")

    def sync_media(self, *, timeout_seconds: float) -> None:
        self.media_calls.append(timeout_seconds)
        if self.media_error is not None:
            raise self.media_error
        if self.defer_media:
            raise _sync_error(AnkiSyncErrorCode.DEADLINE_EXCEEDED)

    def download_full_sync(self, *, timeout_seconds: float) -> None:
        self.full_download_calls.append(timeout_seconds)

    def sync_full(self) -> None:
        self.sync_collection(include_media=False, timeout_seconds=600)


def _sync_error(code: AnkiSyncErrorCode) -> AnkiSyncError:
    return AnkiSyncError(
        job_id="job",
        mode=AnkiSyncMode.COLLECTION,
        code=code,
        message=code.value,
        retryable=code is not AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
    )


def _initial_account() -> AnkiAccount:
    return replace(
        _account(), registration_status="syncing",
        anki_profile_name="AnkiBuilderAccount-7-" + "a" * 32,
        registration_payload_json='{"ankiBuilderAccountBindingVersion":1}',
    )


def _account() -> AnkiAccount:
    return AnkiAccount(
        account_id="user-7",
        app_user_id=7,
        display_label="Account",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderUser-7",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


def _profile(language_pack_id: str) -> StudyProfile:
    return StudyProfile(
        profile_id=language_pack_id,
        display_name=language_pack_id.title(),
        anki_runtime_id="primary",
        deck_name=language_pack_id.title(),
        model_name="Model",
        language_pack_id=language_pack_id,
        owner_user_id=7,
    )


if __name__ == "__main__":
    unittest.main()

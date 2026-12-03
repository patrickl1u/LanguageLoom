"""Deterministic concurrency contract for the headless Anki sync add-on."""

from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from contextlib import contextmanager
import http.client
import http.server
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import ModuleType, SimpleNamespace
from typing import Any, Callable, Iterator
import unittest
from urllib.parse import urljoin, urlsplit
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
_FAKE_TERMINAL_MEDIA_PROGRESS = {
    "checked": "Checked: 3",
    "added": "Added: 0 up, 3 down",
    "removed": "Removed: 0 up, 0 down",
}
_FAKE_DOWNLOAD_ONLY_EVIDENCE = {
    "download_only_transport": "loopback-media-route-allowlist-v1",
    "media_begin_request_count": 1,
    "media_changes_request_count": 2,
    "media_download_request_count": 3,
    "media_sanity_request_count": 1,
    "media_upload_request_count": 0,
    "media_blocked_upload_request_count": 0,
    "media_transport_transcript_sha256": "a" * 64,
}
_FAKE_DOWNLOAD_ONLY_COLLECTION_EVIDENCE = {
    "collection_blocked_upload_request_count": 0,
    "collection_download_request_count": 1,
    "collection_transport_transcript_sha256": "b" * 64,
    "collection_upload_request_count": 0,
    "download_only_transport": "loopback-collection-route-allowlist-v1",
}


class SyncAddonJobTests(unittest.TestCase):
    def test_media_only_starts_once_without_collection_sync(self) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        start = self.namespace["ankiBuilderMediaSyncStart"]
        first = start(addon, "media-only")
        self.assertEqual(first["phase"], "media")
        self.assertEqual(start(addon, "media-only"), first)
        self.assertEqual(window.taskman.pending_uses_collection(), [False])
        window.taskman.run_next_worker()
        self.assertEqual(window.col.sync_collection_calls, [])
        self.assertEqual(window.col.sync_media_calls, [{"syncKey": "key"}])
        self.assertFalse(self.namespace["ankiBuilderSyncStatus"](addon, "media-only")["terminal"])
        window.taskman.run_next_main_callback()
        completed = self.namespace["ankiBuilderSyncStatus"](addon, "media-only")
        self.assertEqual(completed["phase"], "complete")
        self.assertEqual(completed["result"], {"mode": "media", "sync_output": {}})

    def test_media_only_abort_before_worker_never_starts_upload(self) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderMediaSyncStart"](addon, "media-abort")
        self.namespace["ankiBuilderSyncAbort"](addon, "media-abort")
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.assertEqual(window.col.sync_media_calls, [])
        self.assertEqual(self.namespace["ankiBuilderSyncStatus"](addon, "media-abort")["phase"], "cancelled")

    def test_media_only_failure_is_not_reported_as_completion(self) -> None:
        window = _window(self.roles, collection=_FakeCollection(
            self.roles, media_sync_status_error=RuntimeError("upload rejected")
        ))
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderMediaSyncStart"](addon, "media-error")
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        result = self.namespace["ankiBuilderSyncStatus"](addon, "media-error")
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["error"]["code"], "media_sync_failed")

    def test_media_abort_without_terminal_proof_keeps_the_job_fenced(self) -> None:
        window = _window(self.roles, collection=_FakeCollection(
            self.roles, media_statuses=[SimpleNamespace(active=True)]
        ))
        addon = _FakeAddon(window)
        self.namespace["_MEDIA_SYNC_TIMEOUT_SECONDS"] = 0
        self.namespace["_MEDIA_SYNC_ABORT_TIMEOUT_SECONDS"] = 0
        self.namespace["ankiBuilderMediaSyncStart"](addon, "unconfirmed-abort")
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        result = self.namespace["ankiBuilderSyncStatus"](addon, "unconfirmed-abort")
        self.assertFalse(result["terminal"])
        self.assertEqual(result["phase"], "aborting")
        with self.assertRaisesRegex(Exception, "already active"):
            self.namespace["ankiBuilderMediaSyncStart"](addon, "another-upload")

    def test_reauthentication_refreshes_only_the_same_account(self) -> None:
        window = _window(self.roles)
        window.pm.profile.update({"syncUser": "old@example.test"})
        window.pm.profiles_by_name["Unrelated"] = {"syncKey": "unrelated"}
        addon = _FakeAddon(window)
        result = self.namespace["ankiBuilderLoadExistingProfile"](
            addon, "User 1",
            {"syncUser": "OLD@example.test", "syncKey": "fresh", "hostNum": 28,
             "ankiBuilderAccountBindingVersion": 1},
        )
        self.assertEqual(result["sync_state"], "refreshed")
        self.assertEqual(window.pm.profile["syncKey"], "fresh")
        self.assertEqual(window.pm.profiles_by_name["Unrelated"], {"syncKey": "unrelated"})
        self.assertEqual(window.col.sync_collection_calls, [])

    def test_different_login_cannot_rebind_an_existing_collection(self) -> None:
        for new_state in (
            {"syncUser": "new@example.test", "syncKey": "fresh"},
            {"syncUser": "old@example.test", "syncKey": "key", "customSyncUrl": "https://other.test"},
            {"syncKey": "unknown"},
        ):
            with self.subTest(state=new_state):
                window = _window(self.roles)
                window.pm.profile.update({
                    "syncUser": "old@example.test", "autoSync": False,
                    "autoSyncMediaMinutes": 0,
                })
                before = dict(window.pm.profile)
                with self.assertRaisesRegex(Exception, "different AnkiWeb login"):
                    self.namespace["ankiBuilderLoadExistingProfile"](
                        _FakeAddon(window), "User 1",
                        {**new_state, "ankiBuilderAccountBindingVersion": 1},
                    )
                self.assertEqual(window.pm.profile, before)
                self.assertEqual(window.col.sync_collection_calls, [])

    def setUp(self) -> None:
        self.roles = _ThreadRoles()
        self.namespace, self.anki_connect_type = _load_sync_addon()
        self.clock = _Clock(self.roles)
        self.namespace["time"] = self.clock
        self.namespace["_DownloadOnlyCollectionProxy"] = (
            _FakeDownloadOnlyCollectionProxy
        )
        self.namespace["_DownloadOnlyMediaProxy"] = _FakeDownloadOnlyMediaProxy
        self.namespace["_pending_media_upload_count"] = lambda _collection: 0

    def test_collection_start_returns_before_worker_and_callback_run(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[
                _FakeSyncResult(
                    required=0,
                    server_usn=9,
                    host_number=31,
                    new_endpoint="https://sync31.example.test/",
                )
            ],
            sync_status=_FakeSyncResult(required=0, server_usn=9),
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        started = self.namespace["ankiBuilderSyncStart"](
            addon,
            "job-1",
            False,
        )

        self.assertEqual(
            started,
            _snapshot("job-1", "collection", "collection"),
        )
        self.assertEqual(collection.sync_collection_calls, [])
        self.assertEqual(window.taskman.pending_uses_collection(), [True])
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "job-1"),
            started,
        )
        self.assertEqual(self.clock.sleeps, [])

        window.taskman.run_next_worker()

        self.assertEqual(collection.sync_collection_roles, ["worker"])
        self.assertEqual(
            collection.sync_collection_calls,
            [({"syncKey": "key"}, False)],
        )
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "job-1")["phase"],
            "collection",
            "a completed Future must remain fenced until its main callback runs",
        )
        self.assertEqual(window.reset_calls, 0)
        self.assertEqual(collection.scheduler_reload_roles, [])
        self.assertEqual(window.pm.host_number_calls, [])
        self.assertEqual(window.pm.current_sync_url_calls, [])

        window.taskman.run_next_main_callback()

        completed = self.namespace["ankiBuilderSyncStatus"](addon, "job-1")
        self.assertEqual(completed["phase"], "complete")
        self.assertTrue(completed["terminal"])
        self.assertEqual(completed["result"]["mode"], "normal")
        self.assertEqual(completed["result"]["sync_output"]["server_usn"], 9)
        self.assertEqual(window.reset_roles, ["main"])
        self.assertEqual(collection.scheduler_reload_roles, ["main"])
        self.assertEqual(window.pm.host_number_calls, [(31, "main")])
        self.assertEqual(
            window.pm.current_sync_url_calls,
            [("https://sync31.example.test/", "main")],
        )
        self.assertEqual(
            self.roles.events,
            [
                "load_scheduler",
                "set_host_number",
                "set_current_sync_url",
                "reset",
            ],
        )
        info = self.namespace["ankiBuilderSyncInfo"](addon)
        self.assertEqual(info["server_usn"], 9)
        exported_state = self.namespace["ankiBuilderExportSyncState"](addon)
        self.assertEqual(exported_state["hostNum"], 31)
        self.assertEqual(
            exported_state["currentSyncUrl"],
            "https://sync31.example.test/",
        )

    def test_missing_auth_rejects_start_without_installing_a_job(self) -> None:
        profile_manager = _FakeProfileManager(
            self.roles,
            profiles={"User 1": {}},
        )
        window = _FakeAnkiWindow(
            self.roles,
            profile_manager,
            collection=_FakeCollection(self.roles),
        )
        addon = _FakeAddon(window)

        with self.assertRaisesRegex(Exception, "auth not configured"):
            self.namespace["ankiBuilderSyncStart"](addon, "missing-auth", False)

        self.assertIsNone(self.namespace["ankiBuilderSyncCurrent"](addon))
        self.assertEqual(window.taskman.pending_uses_collection(), [])

    def test_reset_requires_profile_reload_to_restore_download_auth(self) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        original_collection = window.col
        self.namespace["_remove_sqlite_database"] = mock.Mock()
        with mock.patch.object(self.namespace["shutil"], "rmtree"):
            reset = self.namespace["ankiBuilderResetRegistration"](addon)

        self.assertEqual(reset, {"reset": True})
        self.assertTrue(original_collection.closed)
        self.assertIsNone(window.pm.sync_auth())
        with self.assertRaisesRegex(Exception, "auth not configured"):
            self.namespace["ankiBuilderFullDownloadStart"](
                addon,
                "same-session-download",
            )

        loaded = self.namespace["ankiBuilderLoadExistingProfile"](
            addon,
            "User 1",
            {"syncKey": "restored-key"},
        )
        started = self.namespace["ankiBuilderFullDownloadStart"](
            addon,
            "reopened-download",
        )

        self.assertEqual(loaded["sync_state"], "applied")
        self.assertEqual(window.pm.sync_auth(), {"syncKey": "restored-key"})
        self.assertEqual(started["operation"], "full_download")

    def test_collection_and_media_monitor_never_sleep_on_main(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=1)],
            media_statuses=[
                SimpleNamespace(active=True),
                SimpleNamespace(active=True),
                SimpleNamespace(active=False),
            ],
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        started = self.namespace["ankiBuilderSyncStart"](
            addon,
            "job-media",
            True,
        )
        self.assertEqual(started["operation"], "collection_and_media")
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        self.assertEqual(
            collection.sync_collection_calls,
            [({"syncKey": "key"}, True)],
        )
        media = self.namespace["ankiBuilderSyncStatus"](addon, "job-media")
        self.assertEqual(media["phase"], "media")
        self.assertFalse(media["terminal"])
        self.assertIsNone(media["result"])
        self.assertIsNone(media["error"])
        self.assertEqual(window.taskman.pending_uses_collection(), [False])
        self.assertEqual(collection.media_sync_status_calls, 0)

        heartbeat = []
        heartbeat.append("main-responsive")
        self.assertEqual(heartbeat, ["main-responsive"])
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "job-media")["phase"],
            "media",
        )

        window.taskman.run_next_worker()

        self.assertEqual(
            collection.media_sync_status_roles,
            ["worker", "worker", "worker"],
        )
        self.assertEqual(
            self.clock.sleeps,
            [
                self.namespace["_MEDIA_SYNC_POLL_SECONDS"],
                self.namespace["_MEDIA_SYNC_POLL_SECONDS"],
            ],
        )
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "job-media")["phase"],
            "media",
            "media remains nonterminal until the worker callback runs on main",
        )
        window.taskman.run_next_main_callback()

        completed = self.namespace["ankiBuilderSyncStatus"](addon, "job-media")
        self.assertEqual(completed["phase"], "complete")
        self.assertEqual(completed["result"]["mode"], "normal")
        self.assertEqual(window.reset_roles, ["main"])

    def test_start_is_idempotent_and_rejects_conflicting_jobs(self) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        self.assertIsNone(self.namespace["ankiBuilderSyncCurrent"](addon))

        first = self.namespace["ankiBuilderSyncStart"](
            addon,
            "stable-id",
            False,
        )
        repeated = self.namespace["ankiBuilderSyncStart"](
            addon,
            "stable-id",
            False,
        )

        self.assertEqual(repeated, first)
        self.assertEqual(
            self.namespace["ankiBuilderSyncCurrent"](addon),
            first,
        )
        self.assertEqual(window.taskman.pending_uses_collection(), [True])
        with self.assertRaisesRegex(Exception, "different sync operation"):
            self.namespace["ankiBuilderSyncStart"](
                addon,
                "stable-id",
                True,
            )
        with self.assertRaisesRegex(Exception, "already active"):
            self.namespace["ankiBuilderSyncStart"](
                addon,
                "another-id",
                False,
            )

        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStart"](
                addon,
                "stable-id",
                False,
            )["phase"],
            "complete",
        )
        self.assertEqual(
            self.namespace["ankiBuilderSyncCurrent"](addon)["phase"],
            "complete",
        )
        self.namespace["ankiBuilderSyncStart"](
            addon,
            "another-id",
            False,
        )
        self.assertEqual(len(window.taskman.pending), 1)

    def test_collection_errors_are_structured_and_full_sync_is_typed(self) -> None:
        cases = (
            (
                _FakeCollection(
                    self.roles,
                    sync_outputs=[RuntimeError("collection unavailable")],
                ),
                "collection_sync_failed",
                "collection unavailable",
            ),
            (
                _FakeCollection(
                    self.roles,
                    sync_outputs=[_FakeSyncResult(required=2)],
                ),
                "full_sync_required",
                "server-authoritative recovery",
            ),
        )
        for index, (collection, code, message) in enumerate(cases):
            with self.subTest(code=code):
                window = _window(self.roles, collection=collection)
                addon = _FakeAddon(window)
                job_id = f"failure-{index}"
                self.namespace["ankiBuilderSyncStart"](
                    addon,
                    job_id,
                    False,
                )
                window.taskman.run_next_worker()
                window.taskman.run_next_main_callback()

                failed = self.namespace["ankiBuilderSyncStatus"](addon, job_id)
                self.assertEqual(failed["phase"], "failed")
                self.assertTrue(failed["terminal"])
                self.assertEqual(failed["error"]["code"], code)
                self.assertIn(message, failed["error"]["message"])
                self.assertIsNone(failed["result"])

    def test_media_error_is_terminal_and_does_not_report_success(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            media_sync_status_error=RuntimeError("media upload failed"),
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "media-failure", True)
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        failed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "media-failure",
        )
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "media_sync_failed")
        self.assertIn("media upload failed", failed["error"]["message"])
        self.assertIsNone(failed["result"])
        self.assertEqual(window.reset_calls, 0)

    def test_media_timeout_aborts_and_waits_entirely_on_worker(self) -> None:
        self.namespace["_MEDIA_SYNC_TIMEOUT_SECONDS"] = 0.5
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            media_statuses=[
                SimpleNamespace(active=True),
                SimpleNamespace(active=True),
                SimpleNamespace(active=True),
                SimpleNamespace(active=False),
            ],
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "media-timeout", True)
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        window.taskman.run_next_worker()

        self.assertEqual(collection.set_wants_abort_roles, ["worker"])
        self.assertEqual(collection.abort_media_sync_roles, ["worker"])
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](
                addon,
                "media-timeout",
            )["phase"],
            "media",
        )
        window.taskman.run_next_main_callback()

        failed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "media-timeout",
        )
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "media_sync_failed")
        self.assertIn("did not finish within 0.5 seconds", failed["error"]["message"])

    def test_abort_fences_profile_switch_until_collection_callback(self) -> None:
        collection = _FakeCollection(self.roles)
        profile_manager = _FakeProfileManager(
            self.roles,
            profiles={"User 1": {"syncKey": "key"}, "User 2": {}},
        )
        window = _FakeAnkiWindow(
            self.roles,
            profile_manager,
            collection=collection,
        )
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "abort-collection", False)

        status = self.namespace["ankiBuilderProfileSwitchStatus"](addon)
        self.assertFalse(status["ready"])
        self.assertEqual(status["background_operations"], 1)
        with self.assertRaisesRegex(Exception, "background operation is active"):
            self.namespace["_switch_profile"](window, "User 2")

        aborting = self.namespace["ankiBuilderSyncAbort"](
            addon,
            "abort-collection",
        )
        self.assertEqual(aborting["phase"], "aborting")
        self.assertEqual(collection.abort_sync_roles, ["main"])
        self.assertEqual(
            self.namespace["ankiBuilderSyncAbort"](
                addon,
                "abort-collection",
            ),
            aborting,
        )

        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        cancelled = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "abort-collection",
        )
        self.assertEqual(cancelled["phase"], "cancelled")
        self.assertTrue(cancelled["terminal"])
        self.assertEqual(cancelled["error"]["code"], "cancelled")
        self.assertTrue(
            self.namespace["ankiBuilderProfileSwitchStatus"](addon)["ready"]
        )

    def test_collection_abort_waits_for_possible_media_to_stop(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            media_statuses=[SimpleNamespace(active=False)],
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](
            addon,
            "abort-before-collection-finishes",
            True,
        )
        self.namespace["ankiBuilderSyncAbort"](
            addon,
            "abort-before-collection-finishes",
        )

        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        still_aborting = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "abort-before-collection-finishes",
        )
        self.assertEqual(still_aborting["phase"], "aborting")
        self.assertFalse(still_aborting["terminal"])
        self.assertEqual(window.taskman.pending_uses_collection(), [False])

        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](
                addon,
                "abort-before-collection-finishes",
            )["phase"],
            "cancelled",
        )

    def test_collection_failure_after_abort_is_cancelled(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[RuntimeError("collection stopped")],
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](
            addon,
            "abort-failed-collection",
            False,
        )
        self.namespace["ankiBuilderSyncAbort"](
            addon,
            "abort-failed-collection",
        )

        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        cancelled = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "abort-failed-collection",
        )
        self.assertEqual(cancelled["phase"], "cancelled")
        self.assertEqual(cancelled["error"]["code"], "cancelled")

    def test_media_abort_and_abort_failure_have_explicit_states(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            media_statuses=[SimpleNamespace(active=False)],
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "abort-media", True)
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        aborting = self.namespace["ankiBuilderSyncAbort"](addon, "abort-media")
        self.assertEqual(aborting["phase"], "aborting")
        self.assertEqual(collection.set_wants_abort_roles, ["main"])
        self.assertEqual(collection.abort_media_sync_roles, ["main"])
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "abort-media")["phase"],
            "cancelled",
        )

        failing_collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            abort_media_error=RuntimeError("abort backend failed"),
        )
        failing_window = _window(self.roles, collection=failing_collection)
        failing_addon = _FakeAddon(failing_window)
        self.namespace["ankiBuilderSyncStart"](
            failing_addon,
            "abort-failure",
            True,
        )
        failing_window.taskman.run_next_worker()
        failing_window.taskman.run_next_main_callback()
        with self.assertRaisesRegex(Exception, "abort backend failed"):
            self.namespace["ankiBuilderSyncAbort"](
                failing_addon,
                "abort-failure",
            )
        still_media = self.namespace["ankiBuilderSyncStatus"](
            failing_addon,
            "abort-failure",
        )
        self.assertEqual(still_media["phase"], "media")
        self.assertFalse(still_media["terminal"])

    def test_full_download_is_collection_only_when_profile_syncs_media(
        self,
    ) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=2)],
            sync_status=_FakeSyncResult(required=2, server_usn=14),
            media_statuses=[SimpleNamespace(active=False)],
        )
        window = _window(
            self.roles,
            collection=collection,
            media_syncing=True,
        )
        addon = _FakeAddon(window)

        started = self.namespace["ankiBuilderFullDownloadStart"](
            addon,
            "download-1",
        )
        self.assertEqual(started["operation"], "full_download")
        window.taskman.run_next_worker()
        self.assertEqual(collection.sync_status_roles, ["worker"])
        self.assertEqual(
            collection.sync_collection_calls,
            [({"syncKey": "key"}, False)],
        )
        window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](addon, "download-1")["phase"],
            "full_download",
        )
        self.assertEqual(window.taskman.pending_uses_collection(), [True])

        window.taskman.run_next_worker()
        self.assertEqual(collection.close_for_full_sync_roles, ["worker"])
        self.assertEqual(collection.full_download_roles, ["worker"])
        self.assertEqual(
            collection.full_download_calls,
            [
                {
                    "auth": {"syncKey": "key"},
                    "server_usn": None,
                    "upload": False,
                }
            ],
        )
        window.taskman.run_next_main_callback()
        self.assertEqual(window.reopen_roles, ["main"])
        self.assertEqual(window.taskman.pending_uses_collection(), [])
        self.assertEqual(collection.media_sync_status_roles, [])
        completed = self.namespace["ankiBuilderSyncStatus"](addon, "download-1")
        self.assertEqual(completed["phase"], "complete")
        self.assertEqual(completed["result"]["mode"], "full_download")
        self.assertEqual(
            completed["result"]["sync_output"]["sync_status"]["server_usn"],
            14,
        )
        self.assertEqual(window.reset_roles, ["main"])

    def test_recovery_collection_download_never_starts_ordinary_sync(self) -> None:
        collection = _FakeCollection(self.roles)
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        started = self.namespace["ankiBuilderServerDownloadCollectionStart"](
            addon, "recovery-collection"
        )

        self.assertEqual(started["phase"], "full_download")
        self.assertEqual(window.taskman.pending_uses_collection(), [True])
        window.taskman.run_next_worker()
        self.assertEqual(collection.sync_collection_calls, [])
        self.assertEqual(
            collection.full_download_calls,
            [
                {
                    "auth": {
                        "syncKey": "key",
                        "endpoint": _FakeDownloadOnlyCollectionProxy.endpoint,
                    },
                    "server_usn": None,
                    "upload": False,
                }
            ],
        )
        window.taskman.run_next_main_callback()

        completed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "recovery-collection",
        )
        self.assertEqual(completed["phase"], "complete")
        self.assertEqual(completed["result"]["mode"], "server_download_collection")
        self.assertEqual(
            completed["result"]["sync_output"],
            {
                "full_download_completed": True,
                "ordinary_sync": False,
                "upload": False,
                **_FAKE_DOWNLOAD_ONLY_COLLECTION_EVIDENCE,
            },
        )

    def test_recovery_collection_rejects_untrusted_sync_endpoint_before_network(
        self,
    ) -> None:
        collection = _FakeCollection(self.roles)
        window = _window(self.roles, collection=collection)
        window.pm.sync_auth = mock.Mock(
            return_value=_FakeSyncAuth(
                hkey="secret-sync-key",
                endpoint="http://custom-sync.example/",
            )
        )
        addon = _FakeAddon(window)

        failed = self.namespace["ankiBuilderServerDownloadCollectionStart"](
            addon,
            "untrusted-recovery-collection",
        )

        self.assertTrue(failed["terminal"])
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "full_download_failed")
        self.assertIn("AnkiWeb HTTPS", failed["error"]["message"])
        self.assertEqual(collection.sync_collection_calls, [])
        self.assertEqual(collection.full_download_calls, [])
        self.assertEqual(window.taskman.pending_uses_collection(), [])

    def test_recovery_media_purges_stale_state_before_direct_media_sync(
        self,
    ) -> None:
        collection = _FakeCollection(
            self.roles,
        )
        collection.stale_media_files.add("stale.mp3")
        collection.media_tombstones.add("deleted.mp3")
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["_remove_sqlite_database"] = mock.Mock(
            side_effect=lambda _path: collection.media_tombstones.clear()
        )
        self.namespace["shutil"].rmtree = mock.Mock(
            side_effect=lambda _path: collection.stale_media_files.clear()
        )
        self.namespace["os"].listdir = mock.Mock(return_value=[])
        wait_for_media = mock.Mock(wraps=self.namespace["_wait_for_media_sync"])
        self.namespace["_wait_for_media_sync"] = wait_for_media

        reset = self.namespace["ankiBuilderServerDownloadMediaReset"](addon)
        started = self.namespace["ankiBuilderServerDownloadMediaStart"](
            addon,
            "recovery-media",
            False,
        )

        self.assertEqual(
            reset,
            {
                "local_media_reset": True,
                "local_media_empty": True,
                "media_database_removed": True,
                "network_accessed": False,
            },
        )
        self.assertEqual(started["phase"], "media")
        self.assertEqual(window.taskman.pending_uses_collection(), [True])
        window.taskman.run_next_worker()
        self.assertEqual(collection.close_roles, ["main"])
        self.assertEqual(collection.reopen_roles, ["main"])
        self.assertEqual(collection.media_state_at_sync, [(set(), set())])
        self.assertEqual(
            collection.sync_media_calls,
            [
                {
                    "syncKey": "key",
                    "endpoint": _FakeDownloadOnlyMediaProxy.endpoint,
                }
            ],
        )
        self.assertEqual(collection.sync_collection_calls, [])
        wait_for_media.assert_called_once_with(
            collection,
            timeout_seconds=self.namespace[
                "_SERVER_DOWNLOAD_MEDIA_SYNC_TIMEOUT_SECONDS"
            ],
        )
        window.taskman.run_next_main_callback()

        completed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "recovery-media",
        )
        self.assertEqual(completed["phase"], "complete")
        self.assertEqual(
            completed["result"],
            {
                "mode": "server_download_media",
                "sync_output": {
                    "local_media_empty_before_sync": False,
                    "local_media_reset": False,
                    "media_download_completed": True,
                    "ordinary_sync": False,
                    "upload": False,
                    **_FAKE_DOWNLOAD_ONLY_EVIDENCE,
                    "local_pending_upload_count": 0,
                    "terminal_media_progress": _FAKE_TERMINAL_MEDIA_PROGRESS,
                },
            },
        )


    def test_recovery_media_cleanup_failure_reopens_and_cannot_prove_success(
        self,
    ) -> None:
        collection = _FakeCollection(self.roles)
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["_remove_sqlite_database"] = mock.Mock(
            side_effect=RuntimeError("media database purge failed")
        )

        with self.assertRaisesRegex(Exception, "media database purge failed"):
            self.namespace["ankiBuilderServerDownloadMediaReset"](addon)

        self.assertEqual(collection.close_roles, ["main"])
        self.assertEqual(collection.reopen_roles, ["main"])
        self.assertEqual(collection.sync_media_calls, [])
        self.assertIsNone(self.namespace["ankiBuilderSyncCurrent"](addon))

    def test_recovery_media_resume_preserves_downloaded_progress(self) -> None:
        collection = _FakeCollection(
            self.roles,
        )
        collection.stale_media_files.add("already-downloaded.mp3")
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        remove_database = mock.Mock()
        remove_directory = mock.Mock()
        self.namespace["_remove_sqlite_database"] = remove_database
        self.namespace["shutil"].rmtree = remove_directory

        self.namespace["ankiBuilderServerDownloadMediaStart"](
            addon,
            "recovery-media-resume",
            False,
        )
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        remove_database.assert_not_called()
        remove_directory.assert_not_called()
        self.assertEqual(
            collection.media_state_at_sync,
            [({"already-downloaded.mp3"}, set())],
        )
        completed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "recovery-media-resume",
        )
        self.assertEqual(
            completed["result"]["sync_output"],
            {
                "local_media_empty_before_sync": False,
                "local_media_reset": False,
                "media_download_completed": True,
                "ordinary_sync": False,
                "upload": False,
                **_FAKE_DOWNLOAD_ONLY_EVIDENCE,
                "local_pending_upload_count": 0,
                "terminal_media_progress": _FAKE_TERMINAL_MEDIA_PROGRESS,
            },
        )

    def test_recovery_media_reset_requires_empty_postcondition(self) -> None:
        collection = _FakeCollection(self.roles)
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["_remove_sqlite_database"] = mock.Mock()
        self.namespace["shutil"].rmtree = mock.Mock()
        self.namespace["os"].listdir = mock.Mock(return_value=[object()])

        with self.assertRaisesRegex(Exception, "directory changed"):
            self.namespace["ankiBuilderServerDownloadMediaReset"](addon)

        self.assertEqual(collection.sync_media_calls, [])
        self.assertIsNone(self.namespace["ankiBuilderSyncCurrent"](addon))

    def test_recovery_media_rejects_inline_reset_and_terminal_error(self) -> None:
        collection = _FakeCollection(
            self.roles,
            media_sync_status_error=RuntimeError("download interrupted"),
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        with self.assertRaisesRegex(Exception, "reset checkpoint"):
            self.namespace["ankiBuilderServerDownloadMediaStart"](
                addon,
                "inline-reset",
                True,
            )
        self.namespace["ankiBuilderServerDownloadMediaStart"](
            addon,
            "terminal-error",
            False,
        )
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        failed = self.namespace["ankiBuilderSyncStatus"](addon, "terminal-error")
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "media_sync_failed")
        self.assertIsNone(failed["result"])
        self.assertEqual(
            collection.sync_media_calls,
            [
                {
                    "syncKey": "key",
                    "endpoint": _FakeDownloadOnlyMediaProxy.endpoint,
                }
            ],
        )

    def test_full_download_failure_reopens_before_terminal_failure(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=2, server_usn=18)],
            full_download_error=RuntimeError("download failed"),
        )
        window = _window(
            self.roles,
            collection=collection,
            media_syncing=False,
        )
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderFullDownloadStart"](
            addon,
            "download-failure",
        )
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        failed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "download-failure",
        )
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "full_download_failed")
        self.assertEqual(window.reopen_roles, ["main"])
        self.assertEqual(window.reset_roles, ["main"])

    def test_full_download_requires_authoritative_server_usn(self) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=2)],
            sync_status=_FakeSyncResult(required=2),
        )
        window = _window(
            self.roles,
            collection=collection,
            media_syncing=False,
        )
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderFullDownloadStart"](
            addon,
            "download-no-usn",
        )
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()

        failed = self.namespace["ankiBuilderSyncStatus"](
            addon,
            "download-no-usn",
        )
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error"]["code"], "full_download_failed")
        self.assertIn("server_usn is unavailable", failed["error"]["message"])
        self.assertEqual(collection.close_for_full_sync_roles, [])

    def test_stale_callbacks_cannot_overwrite_the_authoritative_job(self) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "authoritative", False)
        authoritative = self.namespace["_current_sync_job"](window)
        stale = dict(authoritative)
        completed: Future = Future()
        completed.set_result(None)

        self.namespace["_complete_job"](window, stale, {"mode": "stale"})
        self.namespace["_fail_job"](
            window,
            stale,
            "collection_sync_failed",
            RuntimeError("stale failure"),
        )
        self.namespace["_cancel_job"](window, stale)
        self.namespace["_collection_sync_finished"](
            window,
            stale,
            completed,
        )
        self.namespace["_full_sync_finished"](
            window,
            stale,
            completed,
        )
        self.namespace["_media_monitor_finished"](
            window,
            stale,
            completed,
        )

        self.assertIs(self.namespace["_current_sync_job"](window), authoritative)
        self.assertEqual(authoritative["phase"], "collection")
        self.assertFalse(authoritative["terminal"])

    def test_scheduler_and_reset_failures_become_typed_terminal_jobs(self) -> None:
        reset_window = _window(self.roles)
        reset_window.reset_error = RuntimeError("reset failed")
        reset_addon = _FakeAddon(reset_window)
        self.namespace["ankiBuilderSyncStart"](reset_addon, "reset-failure", False)
        reset_window.taskman.run_next_worker()
        reset_window.taskman.run_next_main_callback()
        reset_job = self.namespace["ankiBuilderSyncStatus"](
            reset_addon,
            "reset-failure",
        )
        self.assertEqual(reset_job["phase"], "failed")
        self.assertEqual(reset_job["error"]["code"], "collection_sync_failed")
        self.assertIn("reset failed", reset_job["error"]["message"])

        collection_window = _window(self.roles)
        collection_window.taskman.schedule_error = RuntimeError(
            "collection scheduler unavailable"
        )
        collection_addon = _FakeAddon(collection_window)
        collection_job = self.namespace["ankiBuilderSyncStart"](
            collection_addon,
            "collection-schedule-failure",
            False,
        )
        self.assertEqual(collection_job["phase"], "failed")
        self.assertEqual(
            collection_job["error"]["code"],
            "collection_sync_failed",
        )

        full_window = _window(
            self.roles,
            collection=_FakeCollection(
                self.roles,
                sync_outputs=[_FakeSyncResult(required=2, server_usn=9)],
            ),
        )
        full_addon = _FakeAddon(full_window)
        self.namespace["ankiBuilderFullDownloadStart"](
            full_addon,
            "full-schedule-failure",
        )
        full_window.taskman.run_next_worker()
        full_window.taskman.schedule_error = RuntimeError(
            "full download scheduler unavailable"
        )
        full_window.taskman.run_next_main_callback()
        full_job = self.namespace["ankiBuilderSyncStatus"](
            full_addon,
            "full-schedule-failure",
        )
        self.assertEqual(full_job["error"]["code"], "full_download_failed")

        media_window = _window(self.roles)
        media_addon = _FakeAddon(media_window)
        self.namespace["ankiBuilderSyncStart"](
            media_addon,
            "media-schedule-failure",
            True,
        )
        media_window.taskman.run_next_worker()
        media_window.taskman.schedule_error = RuntimeError(
            "media monitor scheduler unavailable"
        )
        media_window.taskman.run_next_main_callback()
        media_job = self.namespace["ankiBuilderSyncStatus"](
            media_addon,
            "media-schedule-failure",
        )
        self.assertEqual(media_job["error"]["code"], "media_sync_failed")

    def test_full_download_reopen_and_abort_paths_are_fenced(self) -> None:
        reopen_window = _window(
            self.roles,
            collection=_FakeCollection(
                self.roles,
                sync_outputs=[_FakeSyncResult(required=2, server_usn=11)],
            ),
        )
        reopen_window.reopen_error = RuntimeError("reopen failed")
        reopen_addon = _FakeAddon(reopen_window)
        self.namespace["ankiBuilderFullDownloadStart"](
            reopen_addon,
            "reopen-failure",
        )
        reopen_window.taskman.run_next_worker()
        reopen_window.taskman.run_next_main_callback()
        reopen_window.taskman.run_next_worker()
        reopen_window.taskman.run_next_main_callback()
        reopen_job = self.namespace["ankiBuilderSyncStatus"](
            reopen_addon,
            "reopen-failure",
        )
        self.assertEqual(reopen_job["error"]["code"], "full_download_failed")
        self.assertIn("reopen failed", reopen_job["error"]["message"])

        for job_id, download_error in (
            ("abort-download-success", None),
            ("abort-download-failure", RuntimeError("download failed")),
        ):
            with self.subTest(job_id=job_id):
                window = _window(
                    self.roles,
                    collection=_FakeCollection(
                        self.roles,
                        sync_outputs=[_FakeSyncResult(required=2, server_usn=12)],
                        full_download_error=download_error,
                    ),
                )
                addon = _FakeAddon(window)
                self.namespace["ankiBuilderFullDownloadStart"](addon, job_id)
                window.taskman.run_next_worker()
                window.taskman.run_next_main_callback()
                self.namespace["ankiBuilderSyncAbort"](addon, job_id)
                window.taskman.run_next_worker()
                window.taskman.run_next_main_callback()

                cancelled = self.namespace["ankiBuilderSyncStatus"](addon, job_id)
                self.assertEqual(cancelled["phase"], "cancelled")
                self.assertEqual(window.reset_roles, ["main"])

        media_window = _window(
            self.roles,
            collection=_FakeCollection(
                self.roles,
                sync_outputs=[_FakeSyncResult(required=2, server_usn=13)],
                media_statuses=[SimpleNamespace(active=False)],
            ),
            media_syncing=True,
        )
        media_addon = _FakeAddon(media_window)
        self.namespace["ankiBuilderFullDownloadStart"](
            media_addon,
            "abort-download-media",
        )
        media_window.taskman.run_next_worker()
        media_window.taskman.run_next_main_callback()
        self.namespace["ankiBuilderSyncAbort"](
            media_addon,
            "abort-download-media",
        )
        media_window.taskman.run_next_worker()
        media_window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](
                media_addon,
                "abort-download-media",
            )["phase"],
            "cancelled",
        )
        self.assertEqual(media_window.taskman.pending_uses_collection(), [])
        self.assertEqual(
            media_window.col.media_sync_status_roles,
            [],
        )

    def test_aborted_media_failure_is_cancelled_and_invalid_phase_is_rejected(
        self,
    ) -> None:
        collection = _FakeCollection(
            self.roles,
            sync_outputs=[_FakeSyncResult(required=0)],
            media_sync_status_error=RuntimeError("media stopped with error"),
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)
        self.namespace["ankiBuilderSyncStart"](addon, "abort-media-error", True)
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.namespace["ankiBuilderSyncAbort"](addon, "abort-media-error")
        window.taskman.run_next_worker()
        window.taskman.run_next_main_callback()
        self.assertEqual(
            self.namespace["ankiBuilderSyncStatus"](
                addon,
                "abort-media-error",
            )["phase"],
            "cancelled",
        )

        invalid_window = _window(self.roles)
        invalid_addon = _FakeAddon(invalid_window)
        self.namespace["ankiBuilderSyncStart"](
            invalid_addon,
            "invalid-phase",
            False,
        )
        invalid_window._anki_builder_sync_job["phase"] = "unknown"
        with self.assertRaisesRegex(Exception, "cannot be aborted in phase"):
            self.namespace["ankiBuilderSyncAbort"](
                invalid_addon,
                "invalid-phase",
            )

    def test_ensure_note_cards_generates_in_place_and_is_idempotent(self) -> None:
        collection = _FakeCardRecreationCollection()
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        first = self.namespace["ankiBuilderEnsureNoteCards"](
            addon,
            101,
            "Chinese Model",
            "Key",
            "note-key-1",
        )
        repeated = self.namespace["ankiBuilderEnsureNoteCards"](
            addon,
            101,
            "Chinese Model",
            "Key",
            "note-key-1",
        )

        self.assertEqual(
            first,
            {"note_id": 101, "card_ids": [10_101], "created": True},
        )
        self.assertEqual(
            repeated,
            {"note_id": 101, "card_ids": [10_101], "created": False},
        )
        self.assertEqual(
            collection.after_note_updates_calls,
            [([101], False, True)],
        )
        self.assertEqual(collection.autosave_calls, 1)
        self.assertEqual(collection.get_note_calls, 3)

    def test_ensure_note_cards_reverifies_identity_after_generation(self) -> None:
        collection = _FakeCardRecreationCollection(
            note_key_after_generation="different-key",
        )
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        with self.assertRaisesRegex(
            Exception,
            "identity changed after card recreation",
        ):
            self.namespace["ankiBuilderEnsureNoteCards"](
                addon,
                101,
                "Chinese Model",
                "Key",
                "note-key-1",
            )

        self.assertEqual(collection.get_note_calls, 2)
        self.assertEqual(collection.autosave_calls, 1)
        self.assertEqual(collection.card_ids, [10_101])

    def test_ensure_note_cards_fails_when_anki_generates_no_cards(self) -> None:
        collection = _FakeCardRecreationCollection(generate_card=False)
        window = _window(self.roles, collection=collection)
        addon = _FakeAddon(window)

        with self.assertRaisesRegex(Exception, "did not generate a card"):
            self.namespace["ankiBuilderEnsureNoteCards"](
                addon,
                101,
                "Chinese Model",
                "Key",
                "note-key-1",
            )

        self.assertEqual(collection.after_note_updates_calls, [([101], False, True)])
        self.assertEqual(collection.get_note_calls, 2)

    def test_validation_and_exports_exclude_blocking_compatibility_actions(
        self,
    ) -> None:
        window = _window(self.roles)
        addon = _FakeAddon(window)
        with self.assertRaisesRegex(Exception, "jobId is required"):
            self.namespace["ankiBuilderSyncStart"](addon, " ", False)
        with self.assertRaisesRegex(Exception, "jobId is required"):
            self.namespace["ankiBuilderSyncStart"](addon, 7, False)
        with self.assertRaisesRegex(Exception, "syncMedia must be a boolean"):
            self.namespace["ankiBuilderSyncStart"](addon, "job", 1)
        with self.assertRaisesRegex(Exception, "sync job not found"):
            self.namespace["ankiBuilderSyncStatus"](addon, "missing")
        with self.assertRaisesRegex(Exception, "sync job not found"):
            self.namespace["ankiBuilderSyncAbort"](addon, "missing")

        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderSyncStart"))
        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderSyncCurrent"))
        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderFullDownloadStart"))
        self.assertNotIn("ankiBuilderFullUploadStart", self.namespace)
        self.assertFalse(hasattr(self.anki_connect_type, "ankiBuilderFullUploadStart"))
        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderSyncStatus"))
        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderSyncAbort"))
        self.assertTrue(hasattr(self.anki_connect_type, "ankiBuilderEnsureNoteCards"))
        self.assertFalse(hasattr(self.anki_connect_type, "ankiBuilderSync"))
        self.assertFalse(hasattr(self.anki_connect_type, "ankiBuilderFullDownload"))
        self.assertFalse(hasattr(self.anki_connect_type, "ankiBuilderFullUpload"))


class DownloadOnlyMediaProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.namespace, _anki_connect_type = _load_sync_addon()

    def test_only_download_routes_are_forwarded_with_content_free_evidence(
        self,
    ) -> None:
        with _media_upstream() as upstream:
            auth = _FakeSyncAuth(
                hkey="secret-sync-key",
                endpoint="https://sync31.ankiweb.net/",
                io_timeout_secs=5,
            )
            proxy = self.namespace["_DownloadOnlyMediaProxy"](auth)
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                self.assertEqual(auth.endpoint, "https://sync31.ankiweb.net/")
                self.assertNotEqual(proxy.auth.endpoint, auth.endpoint)
                for method in (
                    "begin",
                    "mediaChanges",
                    "downloadFiles",
                    "mediaSanity",
                ):
                    status, body = _post(
                        urljoin(proxy.endpoint, f"msync/{method}"),
                        b"private-request-body",
                        headers={"anki-sync": "secret-sync-key"},
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(body, b"private-response-body")
                evidence = proxy.completion_evidence()

        self.assertEqual(
            [request[0] for request in upstream.requests],
            [
                "/msync/begin",
                "/msync/mediaChanges",
                "/msync/downloadFiles",
                "/msync/mediaSanity",
            ],
        )
        self.assertTrue(
            all(request[1] == b"private-request-body" for request in upstream.requests)
        )
        self.assertTrue(
            all(request[2] == "secret-sync-key" for request in upstream.requests)
        )
        self.assertEqual(evidence["media_begin_request_count"], 1)
        self.assertEqual(evidence["media_changes_request_count"], 1)
        self.assertEqual(evidence["media_download_request_count"], 1)
        self.assertEqual(evidence["media_sanity_request_count"], 1)
        self.assertEqual(evidence["media_upload_request_count"], 0)
        self.assertEqual(evidence["media_blocked_upload_request_count"], 0)
        serialized = repr(evidence)
        self.assertNotIn("secret-sync-key", serialized)
        self.assertNotIn("private-request-body", serialized)
        self.assertNotIn("private-response-body", serialized)

    def test_upload_changes_is_blocked_before_the_upstream(self) -> None:
        with _media_upstream() as upstream:
            auth = _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
            with self.namespace["_DownloadOnlyMediaProxy"](auth) as proxy:
                status, _body = _post(
                    urljoin(proxy.endpoint, "msync/uploadChanges"),
                    b"must-not-leave-loopback",
                )
                self.assertEqual(status, 403)
                with self.assertRaisesRegex(Exception, "uploadChanges"):
                    proxy.raise_if_upload_was_attempted()
                with self.assertRaisesRegex(Exception, "uploadChanges"):
                    proxy.completion_evidence()
        self.assertEqual(upstream.requests, [])

    def test_chunked_anki_request_body_is_forwarded_without_reframing_ambiguity(
        self,
    ) -> None:
        with _media_upstream() as upstream:
            auth = _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
            proxy = self.namespace["_DownloadOnlyMediaProxy"](auth)
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                status, body = _post_chunked(
                    urljoin(proxy.endpoint, "msync/begin"),
                    (b"first-", b"second"),
                )
                self.assertEqual(status, 200)
                self.assertEqual(body, b"private-response-body")
                evidence = proxy.completion_evidence()
        self.assertEqual(upstream.requests[0][1], b"first-second")
        self.assertEqual(evidence["media_begin_request_count"], 1)

    def test_redirect_cannot_change_an_allowed_request_into_an_upload(self) -> None:
        def redirect_to_upload(path: str) -> tuple[int, dict[str, str], bytes]:
            self.assertEqual(path, "/msync/begin")
            return (
                308,
                {"Location": "/msync/uploadChanges"},
                b"",
            )

        with _media_upstream(responder=redirect_to_upload) as upstream:
            auth = _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
            proxy = self.namespace["_DownloadOnlyMediaProxy"](auth)
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                status, _body = _post(
                    urljoin(proxy.endpoint, "msync/begin"),
                    b"begin-request",
                )
                self.assertEqual(status, 502)
                with self.assertRaisesRegex(Exception, "did not complete cleanly"):
                    proxy.completion_evidence()
        self.assertEqual(len(upstream.requests), 1)

    def test_initial_endpoint_is_restricted_to_root_ankiweb_https(self) -> None:
        validate = self.namespace["_validated_media_sync_endpoint"]
        self.assertEqual(
            validate(_FakeSyncAuth(endpoint="")),
            "https://sync.ankiweb.net/",
        )
        self.assertEqual(
            validate(_FakeSyncAuth(endpoint="https://sync31.ankiweb.net:443/")),
            "https://sync31.ankiweb.net:443/",
        )
        for endpoint in (
            "http://sync.ankiweb.net/",
            "https://sync.ankiweb.net:444/",
            "https://sync.ankiweb.net/custom/",
            "https://sync.ankiweb.net/?next=elsewhere",
            "https://ankiweb.net.attacker.example/",
            "https://custom-sync.example/",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(Exception, "AnkiWeb|HTTPS port"):
                    validate(_FakeSyncAuth(endpoint=endpoint))

    def test_redirect_is_restricted_to_exact_ankiweb_media_route(self) -> None:
        proxy = self.namespace["_DownloadOnlyMediaProxy"](
            _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
        )
        with proxy:
            accepted = proxy._validated_target(
                "https://sync31.ankiweb.net:443/msync/downloadFiles",
                "downloadFiles",
            )
            self.assertEqual(accepted.hostname, "sync31.ankiweb.net")
            for target in (
                "http://sync31.ankiweb.net/msync/downloadFiles",
                "https://sync31.ankiweb.net:444/msync/downloadFiles",
                "https://custom-sync.example/msync/downloadFiles",
                "https://sync31.ankiweb.net/nested/msync/downloadFiles",
                "https://sync31.ankiweb.net/msync/uploadChanges",
            ):
                with self.subTest(target=target):
                    with self.assertRaisesRegex(
                        Exception,
                        "download-only route|sync auth",
                    ):
                        proxy._validated_target(target, "downloadFiles")

    def test_collection_proxy_forwards_only_the_pinned_download_route(self) -> None:
        response_body = b"collection-chunk" * 10_000

        def download_response(path: str) -> tuple[int, dict[str, str], bytes]:
            self.assertEqual(path, "/sync/download")
            return 200, {}, response_body

        with _media_upstream(responder=download_response) as upstream:
            auth = _FakeSyncAuth(
                hkey="secret-collection-key",
                endpoint="https://sync31.ankiweb.net/",
            )
            proxy = self.namespace["_DownloadOnlyCollectionProxy"](auth)
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                status, body = _post(
                    urljoin(proxy.endpoint, "sync/download"),
                    b"compressed-empty-request",
                    headers={"anki-sync": "secret-collection-key"},
                )
                self.assertEqual(status, 200)
                self.assertEqual(body, response_body)
                evidence = proxy.completion_evidence()

        self.assertEqual(
            upstream.requests,
            [
                (
                    "/sync/download",
                    b"compressed-empty-request",
                    "secret-collection-key",
                )
            ],
        )
        self.assertEqual(
            set(evidence),
            {
                "collection_blocked_upload_request_count",
                "collection_download_request_count",
                "collection_transport_transcript_sha256",
                "collection_upload_request_count",
                "download_only_transport",
            },
        )
        self.assertEqual(evidence["collection_download_request_count"], 1)
        self.assertEqual(evidence["collection_upload_request_count"], 0)
        self.assertEqual(evidence["collection_blocked_upload_request_count"], 0)
        serialized = repr(evidence)
        self.assertNotIn("secret-collection-key", serialized)
        self.assertNotIn("compressed-empty-request", serialized)
        self.assertNotIn("collection-chunk", serialized)

    def test_collection_proxy_blocks_upload_and_unknown_routes_before_upstream(
        self,
    ) -> None:
        with _media_upstream() as upstream:
            proxy = self.namespace["_DownloadOnlyCollectionProxy"](
                _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
            )
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                upload_status, _body = _post(
                    urljoin(proxy.endpoint, "sync/upload"),
                    b"must-not-leave-loopback",
                )
                unknown_status, _body = _post(
                    urljoin(proxy.endpoint, "sync/meta"),
                    b"must-not-leave-loopback",
                )
                self.assertEqual(upload_status, 403)
                self.assertEqual(unknown_status, 403)
                with self.assertRaisesRegex(Exception, "upload"):
                    proxy.completion_evidence()
        self.assertEqual(upstream.requests, [])

    def test_collection_redirect_is_restricted_to_exact_ankiweb_download_route(
        self,
    ) -> None:
        proxy = self.namespace["_DownloadOnlyCollectionProxy"](
            _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
        )
        with proxy:
            accepted = proxy._validated_target(
                "https://sync31.ankiweb.net:443/sync/download",
                "download",
            )
            self.assertEqual(accepted.hostname, "sync31.ankiweb.net")
            for target in (
                "http://sync31.ankiweb.net/sync/download",
                "https://sync31.ankiweb.net:444/sync/download",
                "https://custom-sync.example/sync/download",
                "https://sync31.ankiweb.net/nested/sync/download",
                "https://sync31.ankiweb.net/sync/upload",
            ):
                with self.subTest(target=target):
                    with self.assertRaisesRegex(
                        Exception,
                        "download-only route|sync auth",
                    ):
                        proxy._validated_target(target, "download")

    def test_collection_proxy_rejects_non_preserving_redirect_status(self) -> None:
        def unsafe_redirect(path: str) -> tuple[int, dict[str, str], bytes]:
            self.assertEqual(path, "/sync/download")
            return 302, {"Location": "https://sync31.ankiweb.net/sync/download"}, b""

        with _media_upstream(responder=unsafe_redirect) as upstream:
            proxy = self.namespace["_DownloadOnlyCollectionProxy"](
                _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
            )
            _connect_proxy_to_media_upstream(proxy, upstream)
            with proxy:
                status, _body = _post(
                    urljoin(proxy.endpoint, "sync/download"),
                    b"download-request",
                )
                self.assertEqual(status, 502)
                with self.assertRaisesRegex(Exception, "did not complete cleanly"):
                    proxy.completion_evidence()
        self.assertEqual(len(upstream.requests), 1)

    def test_collection_proxy_preserves_post_across_bounded_ankiweb_redirects(
        self,
    ) -> None:
        for redirect_status in (307, 308):
            with self.subTest(redirect_status=redirect_status):
                request_count = 0

                def preserving_redirect(
                    path: str,
                    _redirect_status: int = redirect_status,
                ) -> tuple[int, dict[str, str], bytes]:
                    nonlocal request_count
                    request_count += 1
                    self.assertEqual(path, "/sync/download")
                    if request_count == 1:
                        return (
                            _redirect_status,
                            {"Location": ("https://sync32.ankiweb.net/sync/download")},
                            b"",
                        )
                    return 200, {}, b"collection-response"

                with _media_upstream(responder=preserving_redirect) as upstream:
                    proxy = self.namespace["_DownloadOnlyCollectionProxy"](
                        _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
                    )
                    _connect_proxy_to_media_upstream(proxy, upstream)
                    with proxy:
                        status, body = _post(
                            urljoin(proxy.endpoint, "sync/download"),
                            b"download-request",
                        )
                        self.assertEqual(status, 200)
                        self.assertEqual(body, b"collection-response")
                        evidence = proxy.completion_evidence()
                self.assertEqual(len(upstream.requests), 2)
                self.assertTrue(
                    all(
                        request[1] == b"download-request"
                        for request in upstream.requests
                    )
                )
                self.assertEqual(evidence["collection_download_request_count"], 1)

    def test_collection_response_is_not_exposed_before_evidence_is_recorded(
        self,
    ) -> None:
        for response_body in (b"", b"collection-response"):
            with self.subTest(response_body=response_body):
                proxy = self.namespace["_DownloadOnlyCollectionProxy"](
                    _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
                )
                self.namespace["_read_proxy_request"] = lambda _handler: b"request"
                response = _FakeProxyResponse(response_body)
                connection = _FakeProxyConnection()
                proxy._forward_request = mock.Mock(  # type: ignore[method-assign]
                    return_value=(connection, response)
                )
                evidence_probe = _ProxyEvidenceProbe(proxy)
                handler = _FakeProxyHandler(
                    path=urlsplit(urljoin(proxy.endpoint, "sync/download")).path,
                    evidence_probe=evidence_probe,
                    response_is_empty=not response_body,
                )

                with proxy:
                    proxy._handle_post(handler)

                self.assertIsNone(evidence_probe.error)
                self.assertEqual(
                    evidence_probe.value["collection_download_request_count"],
                    1,
                )
                self.assertEqual(b"".join(handler.wfile.chunks), response_body)
                self.assertTrue(handler.wfile.flushed)
                self.assertTrue(response.closed)
                self.assertTrue(connection.closed)

    def test_final_response_write_failure_invalidates_recorded_evidence(self) -> None:
        proxy = self.namespace["_DownloadOnlyCollectionProxy"](
            _FakeSyncAuth(endpoint="https://sync.ankiweb.net/")
        )
        self.namespace["_read_proxy_request"] = lambda _handler: b"request"
        response = _FakeProxyResponse(b"collection-response")
        connection = _FakeProxyConnection()
        proxy._forward_request = (  # type: ignore[method-assign]
            lambda _method, _body, _headers: (connection, response)
        )
        evidence_probe = _ProxyEvidenceProbe(proxy)
        handler = _FakeProxyHandler(
            path=urlsplit(urljoin(proxy.endpoint, "sync/download")).path,
            evidence_probe=evidence_probe,
            fail_body_write=True,
        )

        with proxy:
            proxy._handle_post(handler)

        self.assertIsNone(evidence_probe.error)
        self.assertEqual(
            evidence_probe.value["collection_download_request_count"],
            1,
        )
        with self.assertRaisesRegex(Exception, "did not complete cleanly"):
            proxy.completion_evidence()
        self.assertTrue(response.closed)
        self.assertTrue(connection.closed)

    def test_terminal_media_database_must_have_no_pending_uploads(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            collection_path = str(Path(temp_dir) / "collection.anki2")
            media_database_path = f"{collection_path}.media.db2"
            connection = sqlite3.connect(media_database_path)
            try:
                connection.executescript(
                    """
                    CREATE TABLE media (
                      fname text NOT NULL PRIMARY KEY,
                      csum text,
                      mtime int NOT NULL,
                      dirty int NOT NULL
                    ) without rowid;
                    """
                )
                connection.execute(
                    "INSERT INTO media VALUES (?, ?, ?, ?)",
                    ("clean.mp3", "abc", 1, 0),
                )
                connection.commit()
            finally:
                connection.close()
            collection = SimpleNamespace(path=collection_path)

            self.assertEqual(
                self.namespace["_pending_media_upload_count"](collection),
                0,
            )
            connection = sqlite3.connect(media_database_path)
            try:
                connection.execute(
                    "INSERT INTO media VALUES (?, ?, ?, ?)",
                    ("pending.mp3", "def", 2, 1),
                )
                connection.commit()
            finally:
                connection.close()
            self.assertEqual(
                self.namespace["_pending_media_upload_count"](collection),
                1,
            )


class _FakeSyncAuth:
    def __init__(
        self,
        *,
        hkey: str = "sync-key",
        endpoint: str = "",
        io_timeout_secs: int = 5,
    ) -> None:
        self.hkey = hkey
        self.endpoint = endpoint
        self.io_timeout_secs = io_timeout_secs

    def CopyFrom(self, other: _FakeSyncAuth) -> None:
        self.hkey = other.hkey
        self.endpoint = other.endpoint
        self.io_timeout_secs = other.io_timeout_secs


class _MediaUpstream:
    def __init__(self, server: http.server.ThreadingHTTPServer) -> None:
        self.server = server
        self.requests: list[tuple[str, bytes, str | None]] = []
        host, port = server.server_address
        self.endpoint = f"http://{host}:{port}/sync-base/"


class _FakeProxyConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeProxyResponse:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body
        self._read = False
        self.closed = False

    def getheaders(self) -> list[tuple[str, str]]:
        return []

    def getheader(self, name: str) -> str | None:
        if name == "Content-Length":
            return str(len(self._body))
        return None

    def read(self, _size: int) -> bytes:
        if self._read:
            return b""
        self._read = True
        return self._body

    def close(self) -> None:
        self.closed = True


class _ProxyEvidenceProbe:
    def __init__(self, proxy: object) -> None:
        self._proxy = proxy
        self.value: dict[str, object] | None = None
        self.error: Exception | None = None

    def sample(self) -> None:
        try:
            self.value = self._proxy.completion_evidence()  # type: ignore[attr-defined]
        except Exception as error:
            self.error = error


class _FakeProxyWriter:
    def __init__(
        self,
        evidence_probe: _ProxyEvidenceProbe,
        *,
        fail_body_write: bool,
    ) -> None:
        self._evidence_probe = evidence_probe
        self._fail_body_write = fail_body_write
        self.chunks: list[bytes] = []
        self.flushed = False

    def write(self, chunk: bytes) -> None:
        self._evidence_probe.sample()
        if self._fail_body_write:
            raise BrokenPipeError("simulated client disconnect")
        self.chunks.append(chunk)

    def flush(self) -> None:
        self.flushed = True


class _FakeProxyHandler:
    def __init__(
        self,
        *,
        path: str,
        evidence_probe: _ProxyEvidenceProbe,
        response_is_empty: bool = False,
        fail_body_write: bool = False,
    ) -> None:
        self.path = path
        self.headers: dict[str, str] = {}
        self.close_connection = False
        self._evidence_probe = evidence_probe
        self._response_is_empty = response_is_empty
        self.wfile = _FakeProxyWriter(
            evidence_probe,
            fail_body_write=fail_body_write,
        )

    def send_response(self, _status: int) -> None:
        pass

    def send_header(self, _name: str, _value: str) -> None:
        pass

    def end_headers(self) -> None:
        if self._response_is_empty:
            self._evidence_probe.sample()


def _connect_proxy_to_media_upstream(proxy: object, upstream: _MediaUpstream) -> None:
    host, port = upstream.server.server_address
    proxy._open_connection = lambda _parsed: http.client.HTTPConnection(  # type: ignore[attr-defined]
        host,
        port,
        timeout=5,
    )


@contextmanager
def _media_upstream(
    responder: Callable[[str], tuple[int, dict[str, str], bytes]] | None = None,
) -> Iterator[_MediaUpstream]:
    state: _MediaUpstream | None = None

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            assert state is not None
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            state.requests.append((self.path, body, self.headers.get("anki-sync")))
            status, headers, response_body = (
                responder(self.path)
                if responder is not None
                else (200, {}, b"private-response-body")
            )
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(response_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(response_body)
            self.close_connection = True

        def log_message(self, _format: str, *args: object) -> None:
            del args

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    state = _MediaUpstream(server)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _post(
    url: str,
    body: bytes,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(
        parsed.hostname,
        parsed.port,
        timeout=5,
    )
    try:
        connection.request("POST", parsed.path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def _post_chunked(url: str, chunks: tuple[bytes, ...]) -> tuple[int, bytes]:
    parsed = urlsplit(url)
    connection = http.client.HTTPConnection(
        parsed.hostname,
        parsed.port,
        timeout=5,
    )
    try:
        connection.request(
            "POST",
            parsed.path,
            body=iter(chunks),
            encode_chunked=True,
        )
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def _snapshot(
    job_id: str,
    operation: str,
    phase: str,
    *,
    terminal: bool = False,
) -> dict[str, object]:
    return {
        "job_id": job_id,
        "operation": operation,
        "phase": phase,
        "terminal": terminal,
        "result": None,
        "error": None,
    }


def _load_sync_addon(*, source: str | None = None) -> tuple[dict[str, Any], type]:
    relative_path = "addons/anki-builder-sync-addon/__init__.py"
    if source is None:
        source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")

    class FakeAnkiConnect:
        pass

    def api():
        return lambda function: function

    anki_connect_module = ModuleType("AnkiConnectDev")
    anki_connect_module.AnkiConnect = FakeAnkiConnect
    anki_connect_module.util = SimpleNamespace(api=api)

    def media_paths_from_col_path(path: str) -> tuple[str, str]:
        return f"{path}.media", f"{path}.media.db2"

    anki_module = ModuleType("anki")
    anki_media_module = ModuleType("anki.media")
    anki_media_module.media_paths_from_col_path = media_paths_from_col_path
    anki_module.media = anki_media_module
    gui_hooks = SimpleNamespace(profile_did_open=[])
    aqt_module = ModuleType("aqt")
    aqt_module.gui_hooks = gui_hooks
    aqt_module.mw = None
    namespace: dict[str, Any] = {}
    with mock.patch.dict(
        sys.modules,
        {
            "AnkiConnectDev": anki_connect_module,
            "anki": anki_module,
            "anki.media": anki_media_module,
            "aqt": aqt_module,
        },
    ):
        exec(compile(source, relative_path, "exec"), namespace)
    for module_name in ("os", "shutil"):
        isolated_module = ModuleType(module_name)
        isolated_module.__dict__.update(vars(namespace[module_name]))
        namespace[module_name] = isolated_module
    return namespace, FakeAnkiConnect


class _ThreadRoles:
    def __init__(self) -> None:
        self.current = "main"
        self.events: list[str] = []

    @contextmanager
    def use(self, role: str) -> Iterator[None]:
        previous = self.current
        self.current = role
        try:
            yield
        finally:
            self.current = previous


class _Clock:
    def __init__(self, roles: _ThreadRoles) -> None:
        self.roles = roles
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        if self.roles.current != "worker":
            raise AssertionError("the Anki Qt main thread attempted to sleep")
        self.sleeps.append(seconds)
        self.now += seconds


class _PendingTask:
    def __init__(
        self,
        task: Callable[[], object],
        on_done: Callable[[Future], None] | None,
        uses_collection: bool,
    ) -> None:
        self.task = task
        self.on_done = on_done
        self.uses_collection = uses_collection


class _ManualTaskManager:
    def __init__(self, roles: _ThreadRoles) -> None:
        self.roles = roles
        self.pending: deque[_PendingTask] = deque()
        self.main_callbacks: deque[Callable[[], None]] = deque()
        self.schedule_error: Exception | None = None

    def run_in_background(
        self,
        task: Callable[[], object],
        on_done: Callable[[Future], None] | None = None,
        args: dict[str, object] | None = None,
        uses_collection: bool = True,
    ) -> Future:
        if self.roles.current != "main":
            raise AssertionError("background work was not scheduled from main")
        if self.schedule_error is not None:
            raise self.schedule_error
        if args:
            original = task

            def invoke_with_args() -> object:
                return original(**args)

            task = invoke_with_args
        future: Future = Future()
        pending = _PendingTask(task, on_done, uses_collection)
        pending.future = future
        self.pending.append(pending)
        return future

    def pending_uses_collection(self) -> list[bool]:
        return [task.uses_collection for task in self.pending]

    def run_next_worker(self) -> Future:
        pending = self.pending.popleft()
        future = pending.future
        with self.roles.use("worker"):
            try:
                future.set_result(pending.task())
            except BaseException as error:
                future.set_exception(error)
        if pending.on_done is not None:
            self.main_callbacks.append(lambda: pending.on_done(future))
        return future

    def run_next_main_callback(self) -> None:
        callback = self.main_callbacks.popleft()
        with self.roles.use("main"):
            callback()


class _FakeSyncResult:
    NO_CHANGES = 0
    NORMAL_SYNC = 1

    def __init__(
        self,
        *,
        required: int,
        server_usn: int | None = None,
        host_number: int = 0,
        new_endpoint: str | None = None,
    ) -> None:
        self.required = required
        self.server_usn = server_usn
        self.host_number = host_number
        self.new_endpoint = new_endpoint


class _FakeDownloadOnlyCollectionProxy:
    endpoint = "http://127.0.0.1:12344/test-collection-proof/"

    def __init__(self, auth: object) -> None:
        self.auth = dict(auth)
        self.auth["endpoint"] = self.endpoint

    def __enter__(self) -> _FakeDownloadOnlyCollectionProxy:
        return self

    def __exit__(self, *args: object) -> None:
        del args

    def completion_evidence(self) -> dict[str, object]:
        return dict(_FAKE_DOWNLOAD_ONLY_COLLECTION_EVIDENCE)


class _FakeDownloadOnlyMediaProxy:
    endpoint = "http://127.0.0.1:12345/test-proof/"

    def __init__(self, auth: object) -> None:
        self.auth = dict(auth)
        self.auth["endpoint"] = self.endpoint

    def __enter__(self) -> _FakeDownloadOnlyMediaProxy:
        return self

    def __exit__(self, *args: object) -> None:
        del args

    def raise_if_upload_was_attempted(self) -> None:
        return None

    def completion_evidence(self) -> dict[str, object]:
        return dict(_FAKE_DOWNLOAD_ONLY_EVIDENCE)


class _FakeCollection:
    def __init__(
        self,
        roles: _ThreadRoles,
        *,
        sync_outputs: list[object] | None = None,
        sync_status: object | None = None,
        media_statuses: list[object] | None = None,
        media_sync_status_error: Exception | None = None,
        full_download_error: Exception | None = None,
        abort_media_error: Exception | None = None,
    ) -> None:
        self.roles = roles
        self.sync_outputs = list(sync_outputs or [_FakeSyncResult(required=0)])
        self.sync_status_result = sync_status
        self.media_statuses = list(
            media_statuses
            or [
                SimpleNamespace(
                    active=False,
                    progress=SimpleNamespace(
                        **_FAKE_TERMINAL_MEDIA_PROGRESS,
                    ),
                )
            ]
        )
        self.media_sync_status_error = media_sync_status_error
        self.full_download_error = full_download_error
        self.abort_media_error = abort_media_error
        self.sync_collection_calls: list[tuple[object, bool]] = []
        self.sync_collection_roles: list[str] = []
        self.sync_status_roles: list[str] = []
        self.media_sync_status_roles: list[str] = []
        self.close_for_full_sync_roles: list[str] = []
        self.full_download_roles: list[str] = []
        self.full_download_calls: list[dict[str, object]] = []
        self.abort_sync_roles: list[str] = []
        self.set_wants_abort_roles: list[str] = []
        self.abort_media_sync_roles: list[str] = []
        self.scheduler_reload_roles: list[str] = []
        self.close_roles: list[str] = []
        self.reopen_roles: list[str] = []
        self.sync_media_roles: list[str] = []
        self.sync_media_calls: list[object] = []
        self.media_state_at_sync: list[tuple[set[str], set[str]]] = []
        self.stale_media_files: set[str] = set()
        self.media_tombstones: set[str] = set()
        self.path = "/tmp/anki-builder-sync-addon-test/collection.anki2"
        self.closed = False

    @property
    def media_sync_status_calls(self) -> int:
        return len(self.media_sync_status_roles)

    def close(self) -> None:
        self.close_roles.append(self.roles.current)
        self.closed = True

    def reopen(self) -> None:
        self.reopen_roles.append(self.roles.current)
        self.closed = False

    def sync_media(self, auth: object) -> None:
        self.sync_media_roles.append(self.roles.current)
        self.sync_media_calls.append(auth)
        self.media_state_at_sync.append(
            (set(self.stale_media_files), set(self.media_tombstones))
        )

    def _load_scheduler(self) -> None:
        self.scheduler_reload_roles.append(self.roles.current)
        self.roles.events.append("load_scheduler")

    def sync_collection(self, auth: object, media_syncing: bool) -> object:
        self.sync_collection_roles.append(self.roles.current)
        self.sync_collection_calls.append((auth, media_syncing))
        output = self.sync_outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return output

    def sync_status(self, auth: object) -> object:
        del auth
        self.sync_status_roles.append(self.roles.current)
        if self.sync_status_result is None:
            raise AssertionError("no fake sync status configured")
        return self.sync_status_result

    def media_sync_status(self) -> object:
        self.media_sync_status_roles.append(self.roles.current)
        if self.media_sync_status_error is not None:
            raise self.media_sync_status_error
        if len(self.media_statuses) > 1:
            return self.media_statuses.pop(0)
        return self.media_statuses[0]

    def close_for_full_sync(self) -> None:
        self.close_for_full_sync_roles.append(self.roles.current)

    def full_upload_or_download(
        self,
        *,
        auth: object,
        server_usn: int | None,
        upload: bool,
    ) -> None:
        self.full_download_roles.append(self.roles.current)
        self.full_download_calls.append(
            {"auth": auth, "server_usn": server_usn, "upload": upload}
        )
        if self.full_download_error is not None:
            raise self.full_download_error

    def abort_sync(self) -> None:
        self.abort_sync_roles.append(self.roles.current)

    def set_wants_abort(self) -> None:
        self.set_wants_abort_roles.append(self.roles.current)

    def abort_media_sync(self) -> None:
        self.abort_media_sync_roles.append(self.roles.current)
        if self.abort_media_error is not None:
            raise self.abort_media_error


class _FakeCardRecreationNote(dict[str, str]):
    def __init__(self, model_name: str, fields: dict[str, str]) -> None:
        super().__init__(fields)
        self.model_name = model_name

    def note_type(self) -> dict[str, str]:
        return {"name": self.model_name}


class _FakeCardRecreationCollection:
    def __init__(
        self,
        *,
        note_key_after_generation: str | None = None,
        generate_card: bool = True,
    ) -> None:
        self.model_name = "Chinese Model"
        self.fields = {"Key": "note-key-1"}
        self.card_ids: list[int] = []
        self.note_key_after_generation = note_key_after_generation
        self.generate_card = generate_card
        self.get_note_calls = 0
        self.after_note_updates_calls: list[tuple[list[int], bool, bool]] = []
        self.autosave_calls = 0

    def get_note(self, note_id: int) -> _FakeCardRecreationNote:
        if note_id != 101:
            raise RuntimeError(f"note not found: {note_id}")
        self.get_note_calls += 1
        return _FakeCardRecreationNote(self.model_name, dict(self.fields))

    def card_ids_of_note(self, note_id: int) -> list[int]:
        if note_id != 101:
            raise RuntimeError(f"note not found: {note_id}")
        return list(self.card_ids)

    def after_note_updates(
        self,
        note_ids: list[int],
        mark_modified: bool,
        generate_cards: bool = True,
    ) -> None:
        self.after_note_updates_calls.append(
            (list(note_ids), mark_modified, generate_cards)
        )
        if note_ids != [101] or mark_modified or not generate_cards:
            raise AssertionError("unexpected after_note_updates arguments")
        if self.generate_card:
            self.card_ids = [10_101]
        if self.note_key_after_generation is not None:
            self.fields["Key"] = self.note_key_after_generation

    def autosave(self) -> None:
        self.autosave_calls += 1


class _FakeProfileManager:
    def __init__(
        self,
        roles: _ThreadRoles,
        *,
        profiles: dict[str, dict[str, object]],
        media_syncing: bool = False,
    ) -> None:
        self.roles = roles
        self.profiles_by_name = profiles
        self.name = next(iter(profiles))
        self.profile: dict[str, object] | None = profiles[self.name]
        self.media_syncing = media_syncing
        self.save_calls = 0
        self.host_number_calls: list[tuple[int, str]] = []
        self.current_sync_url_calls: list[tuple[str, str]] = []

    def sync_auth(self) -> object | None:
        if self.profile is None or not self.profile.get("syncKey"):
            return None
        return {"syncKey": self.profile["syncKey"]}

    def clear_sync_auth(self) -> None:
        if self.profile is not None:
            self.profile.pop("syncKey", None)

    def collectionPath(self) -> str:
        return "/tmp/anki-builder-sync-addon-test/collection.anki2"

    def media_syncing_enabled(self) -> bool:
        return self.media_syncing

    def check_for_updates(self) -> bool:
        return False

    def set_update_check(self, enabled: bool) -> None:
        if enabled:
            raise AssertionError("recovery enabled update checks")

    def set_host_number(self, host_number: int) -> None:
        self.host_number_calls.append((host_number, self.roles.current))
        self.roles.events.append("set_host_number")
        if self.profile is not None:
            self.profile["hostNum"] = host_number

    def set_current_sync_url(self, endpoint: str) -> None:
        self.current_sync_url_calls.append((endpoint, self.roles.current))
        self.roles.events.append("set_current_sync_url")
        if self.profile is not None:
            self.profile["currentSyncUrl"] = endpoint

    def profiles(self) -> list[str]:
        return list(self.profiles_by_name)

    def create(self, name: str) -> None:
        self.profiles_by_name[name] = {}

    def load(self, name: str) -> None:
        self.name = name
        self.profile = self.profiles_by_name[name]

    def save(self) -> None:
        self.save_calls += 1


class _FakeMediaSyncer:
    def is_syncing(self) -> bool:
        return False


class _FakeAnkiWindow:
    def __init__(
        self,
        roles: _ThreadRoles,
        profile_manager: _FakeProfileManager,
        *,
        collection: _FakeCollection,
    ) -> None:
        self.roles = roles
        self.pm = profile_manager
        self.col = collection
        self.taskman = _ManualTaskManager(roles)
        self.media_syncer = _FakeMediaSyncer()
        self._background_op_count = 0
        self.reset_calls = 0
        self.reset_roles: list[str] = []
        self.reopen_roles: list[str] = []
        self.reset_error: Exception | None = None
        self.reopen_error: Exception | None = None

    def reset(self) -> None:
        self.reset_calls += 1
        self.reset_roles.append(self.roles.current)
        self.roles.events.append("reset")
        if self.reset_error is not None:
            raise self.reset_error

    def reopen(self, *, after_full_sync: bool) -> None:
        if not after_full_sync:
            raise AssertionError("full download did not request a full-sync reopen")
        self.reopen_roles.append(self.roles.current)
        if self.reopen_error is not None:
            raise self.reopen_error

    def loadCollection(self) -> bool:
        self.col = _FakeCollection(self.roles)
        return True


class _FakeAddon:
    def __init__(self, window: _FakeAnkiWindow) -> None:
        self._window = window

    def window(self) -> _FakeAnkiWindow:
        return self._window


def _window(
    roles: _ThreadRoles,
    *,
    collection: _FakeCollection | None = None,
    media_syncing: bool = False,
) -> _FakeAnkiWindow:
    profile_manager = _FakeProfileManager(
        roles,
        profiles={"User 1": {"syncKey": "key"}},
        media_syncing=media_syncing,
    )
    return _FakeAnkiWindow(
        roles,
        profile_manager,
        collection=collection or _FakeCollection(roles),
    )


if __name__ == "__main__":
    unittest.main()

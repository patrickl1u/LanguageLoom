"""Tests for additive, manifest-bound local Anki media recovery."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationValidationError,
)
from anki_builder_app.administration.local_media_recovery import (
    FilesystemAnkiProfileOperationLock,
    FilesystemLocalMediaRecoveryEvidence,
    LocalAnkiMediaRecoveryService,
    LocalAnkiProfilePaths,
    LocalMediaRecoveryManifest,
    LocalMediaRecoveryReceipt,
    LocalMediaRecoverySource,
    MediaSourceProvenance,
    _ensure_media_scan_signal,
    _looks_like_anki_process,
    _repair_media_file_access,
    _windows_parent_acl_inheritance_enabled,
    _windows_processes_from_json,
    fsync_directory,
    manifest_from_payload,
)


class LocalAnkiMediaRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.profile = root / "User 1"
        self.profile.mkdir()
        self.media = self.profile / "collection.media"
        self.trash = self.profile / "media.trash"
        self.media.mkdir()
        self.trash.mkdir()
        self.existing_bytes = b"existing image"
        (self.media / "existing.png").write_bytes(self.existing_bytes)
        self.missing_bytes = b"recovered audio bytes"
        self.source = self.trash / "missing.mp3"
        self.source.write_bytes(self.missing_bytes)
        self._create_collection()
        self._create_media_database()
        self.probe = _ProcessProbe(False)
        self.profile_guard = _ProfileAccessGuard()
        self.operation_lock = _OperationLock()
        self.service = LocalAnkiMediaRecoveryService(
            LocalAnkiProfilePaths.from_profile_dir(self.profile),
            process_probe=self.probe,
            profile_guard=self.profile_guard,
            operation_lock=self.operation_lock,
        )

    def test_plan_binds_exact_missing_reference_source_and_provenance(self) -> None:
        manifest = self.service.plan([self._source()])

        self.assertEqual([entry.filename for entry in manifest.entries], ["missing.mp3"])
        self.assertEqual(manifest.entries[0].sha256, _sha256(self.missing_bytes))
        self.assertEqual(manifest.baseline.live_file_count, 1)
        self.assertEqual(manifest.baseline.trash_file_count, 1)
        self.assertEqual(manifest.collection_identity.referenced_media_count, 2)
        self.assertEqual(
            manifest.confirmation_token,
            f"RESTORE-ANKI-MEDIA-{manifest.manifest_sha256}",
        )
        loaded = manifest_from_payload(manifest.payload())
        self.assertEqual(loaded, manifest)

    def test_filesystem_operation_lock_excludes_other_processes(self) -> None:
        lock = FilesystemAnkiProfileOperationLock()
        code = "\n".join(
            (
                "import sys",
                "from pathlib import Path",
                "from anki_builder_app.administration.errors import AdministrationBusyError",
                "from anki_builder_app.administration.local_media_recovery import FilesystemAnkiProfileOperationLock",
                "try:",
                "    with FilesystemAnkiProfileOperationLock().hold(Path(sys.argv[1])):",
                "        pass",
                "except AdministrationBusyError:",
                "    raise SystemExit(23)",
            )
        )

        with lock.hold(self.profile):
            pass
        lock_path = self.profile / ".anki-builder-media-operation.lock"
        self.assertEqual(lock_path.read_bytes(), b"\0")
        with lock.hold(self.profile):
            blocked = subprocess.run(
                [sys.executable, "-c", code, os.fspath(self.profile)],
                check=False,
                capture_output=True,
                timeout=10.0,
            )
        released = subprocess.run(
            [sys.executable, "-c", code, os.fspath(self.profile)],
            check=False,
            capture_output=True,
            timeout=10.0,
        )

        self.assertEqual(blocked.returncode, 23, blocked.stderr.decode(errors="replace"))
        self.assertEqual(released.returncode, 0, released.stderr.decode(errors="replace"))

    def test_filesystem_operation_lock_rejects_invalid_sentinel(self) -> None:
        lock_path = self.profile / ".anki-builder-media-operation.lock"
        lock_path.write_bytes(b"invalid")

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "contents are invalid",
        ):
            with FilesystemAnkiProfileOperationLock().hold(self.profile):
                self.fail("invalid lock sentinel must never be acquired")

        lock_path.unlink()
        lock_path.mkdir()
        with self.assertRaisesRegex(
            AdministrationBusyError,
            "could not be opened",
        ):
            with FilesystemAnkiProfileOperationLock().hold(self.profile):
                self.fail("invalid lock type must never be acquired")

    def test_plan_ignores_unread_unicase_table_during_scoped_integrity_check(self) -> None:
        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            with self.assertRaisesRegex(sqlite3.OperationalError, "unicase"):
                connection.execute("PRAGMA quick_check").fetchall()

        manifest = self.service.plan([self._source()])

        self.assertEqual(manifest.collection_identity.note_count, 1)

    def test_plan_rejects_corrupt_col_index(self) -> None:
        self._alias_index_root_to_table("col", "ix_col_crt")

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "col table failed its integrity check",
        ):
            self.service.plan([self._source()])

    def test_plan_rejects_corrupt_notes_index(self) -> None:
        self._alias_index_root_to_table("notes", "ix_notes_flds")

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "notes table failed its integrity check",
        ):
            self.service.plan([self._source()])

    def test_plan_requires_exact_missing_set_and_zero_dirty_rows(self) -> None:
        with self.assertRaisesRegex(AdministrationValidationError, "nonempty"):
            self.service.plan([])

        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                ("other.mp3", hashlib.sha1(b"other").hexdigest(), 4, 1),
            )
        with self.assertRaisesRegex(AdministrationConflictError, "zero dirty rows"):
            self.service.plan([self._source()])

    def test_manifest_digest_rejects_tampering(self) -> None:
        payload = self.service.plan([self._source()]).payload()
        payload["entries"][0]["size"] += 1  # type: ignore[index]

        with self.assertRaisesRegex(AdministrationValidationError, "digest"):
            manifest_from_payload(payload)

    def test_restore_defaults_to_dry_run_and_apply_is_idempotent(self) -> None:
        manifest = self.service.plan([self._source()])

        preview = self.service.restore(manifest)
        self.assertEqual(preview.status, "dry-run")
        self.assertFalse((self.media / "missing.mp3").exists())
        with self.assertRaisesRegex(AdministrationValidationError, "confirmation"):
            self.service.restore(manifest, apply=True, confirmation="wrong")

        applied = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("applied.json"),
        )
        self.assertEqual(applied.restored_count, 1)
        self.assertEqual((self.media / "missing.mp3").read_bytes(), self.missing_bytes)
        self.assertEqual(self.source.read_bytes(), self.missing_bytes)

        retried = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("retried.json"),
        )
        self.assertEqual(retried.restored_count, 0)
        self.assertEqual(retried.already_present_count, 1)
        self.assertEqual(retried.manifest_sha256, manifest.manifest_sha256)

    def test_restore_guard_covers_evidence_reservation_and_success_finalization(
        self,
    ) -> None:
        manifest = self.service.plan([self._source()])
        delegate = self._evidence("guarded-finalization.json")
        evidence = _GuardCheckingEvidence(
            delegate=delegate,
            profile_guard=self.profile_guard,
            operation_lock=self.operation_lock,
        )

        receipt = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=evidence,
        )

        self.assertEqual(receipt.status, "applied")
        self.assertEqual(evidence.events, ["reserve", "success"])

    def test_restore_repairs_access_for_new_and_existing_manifest_files(self) -> None:
        manifest = self.service.plan([self._source()])
        access_target = self.media / "missing.mp3"

        with patch(
            "anki_builder_app.administration.local_media_recovery."
            "_repair_media_file_access"
        ) as repair:
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=self._evidence("access-new.json"),
            )

        repair.assert_called_once_with(access_target)

        with patch(
            "anki_builder_app.administration.local_media_recovery."
            "_repair_media_file_access"
        ) as repair:
            retried = self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=self._evidence("access-existing.json"),
            )

        self.assertEqual(retried.restored_count, 0)
        repair.assert_called_once_with(access_target)

    @unittest.skipUnless(os.name == "nt", "requires native Windows ACLs")
    def test_windows_access_repair_enables_parent_inheritance_without_byte_drift(
        self,
    ) -> None:
        destination = self.media / "protected.mp3"
        content = b"exact protected DACL regression"
        destination.write_bytes(content)
        _protect_windows_dacl(destination)
        self.assertFalse(_windows_parent_acl_inheritance_enabled(destination))

        _repair_media_file_access(destination)

        self.assertTrue(_windows_parent_acl_inheritance_enabled(destination))
        self.assertEqual(destination.read_bytes(), content)
        self.assertEqual(_sha256(destination.read_bytes()), _sha256(content))

    def test_restore_refuses_running_anki_sidecars_and_conflicting_destination(self) -> None:
        manifest = self.service.plan([self._source()])
        self.probe.running = True
        with self.assertRaisesRegex(AdministrationBusyError, "fully closed"):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=self._evidence("running.json"),
            )
        self.probe.running = False
        sidecar = self.profile / "collection.anki2-wal"
        sidecar.write_bytes(b"open")
        with self.assertRaisesRegex(AdministrationBusyError, "sidecars"):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=self._evidence("sidecar.json"),
            )
        sidecar.unlink()
        (self.media / "missing.mp3").write_bytes(b"conflict")
        with self.assertRaisesRegex(AdministrationConflictError, "existing destination"):
            self.service.restore(manifest)

    def test_plan_refuses_rollback_journals_for_both_databases(self) -> None:
        for database_name in ("collection.anki2", "collection.media.db2"):
            with self.subTest(database_name=database_name):
                journal = self.profile / f"{database_name}-journal"
                journal.write_bytes(b"open")
                try:
                    with self.assertRaisesRegex(
                        AdministrationBusyError,
                        "sidecars",
                    ):
                        self.service.plan([self._source()])
                finally:
                    journal.unlink()

    def test_restore_fails_closed_if_anki_starts_during_publication(self) -> None:
        manifest = self.service.plan([self._source()])
        probe = _SequencedProcessProbe([False, False, True])
        service = LocalAnkiMediaRecoveryService(
            LocalAnkiProfilePaths.from_profile_dir(self.profile),
            process_probe=probe,
            profile_guard=self.profile_guard,
            operation_lock=self.operation_lock,
        )

        with self.assertRaisesRegex(AdministrationBusyError, "fully closed"):
            service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=self._evidence("interrupted.json"),
            )

        self.assertFalse((self.media / "missing.mp3").exists())
        self.assertEqual(self.source.read_bytes(), self.missing_bytes)
        self.probe.running = False
        retried = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("interrupted-retry.json"),
        )
        self.assertEqual(retried.restored_count, 1)
        self.assertEqual(retried.already_present_count, 0)

    def test_restore_refuses_collection_source_and_trash_drift(self) -> None:
        manifest = self.service.plan([self._source()])
        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            connection.execute(
                "UPDATE notes SET flds = flds || ? WHERE id = 1",
                ("\x1f[sound:new.mp3]",),
            )
        with self.assertRaisesRegex(AdministrationConflictError, "identity drifted"):
            self.service.restore(manifest)

        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            connection.execute(
                "UPDATE notes SET flds = ? WHERE id = 1",
                ('word\x1f[sound:missing.mp3]\x1f<img src="existing.png">',),
            )
        self.source.write_bytes(b"changed")
        with self.assertRaisesRegex(AdministrationConflictError, "manifest source"):
            self.service.restore(manifest)

        self.source.write_bytes(self.missing_bytes)
        (self.trash / "unplanned.mp3").write_bytes(b"extra")
        with self.assertRaisesRegex(AdministrationConflictError, "trash"):
            self.service.restore(manifest)

    def test_pre_and_post_sync_audits_require_exact_positive_rows(self) -> None:
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("sync.json"),
        )
        entry = manifest.entries[0]

        pre_sync = self.service.audit_sync_state(manifest, stage="pre-sync")
        self.assertEqual(pre_sync.status, "verified")
        self.assertEqual(pre_sync.predicted_additions, ("missing.mp3",))
        self.assertEqual(pre_sync.observed_dirty_additions, ())
        self.assertEqual(pre_sync.observed_dirty_deletions, ())
        with self.assertRaisesRegex(AdministrationConflictError, "post-sync clean row"):
            self.service.audit_sync_state(manifest, stage="post-sync")

        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                (
                    entry.filename,
                    entry.sha1,
                    int((self.media / entry.filename).stat().st_mtime),
                    0,
                ),
            )
        post_sync = self.service.audit_sync_state(manifest, stage="post-sync")
        self.assertEqual(post_sync.predicted_additions, ())
        self.assertEqual(post_sync.observed_dirty_additions, ())
        self.assertEqual(post_sync.observed_dirty_deletions, ())

        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                ("unrelated.mp3", hashlib.sha1(b"other").hexdigest(), 1, 0),
            )
        with self.assertRaisesRegex(AdministrationConflictError, "non-manifest"):
            self.service.audit_sync_state(manifest, stage="post-sync")

    def test_pre_sync_audit_rejects_any_dirty_database_row(self) -> None:
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("dirty.json"),
        )
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                ("deleted.mp3", None, 0, 1),
            )

        with self.assertRaisesRegex(AdministrationConflictError, "zero dirty rows"):
            self.service.audit_sync_state(manifest, stage="pre-sync")

    def test_pre_sync_audit_rejects_clean_database_drift(self) -> None:
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("db-drift.json"),
        )
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute('UPDATE meta SET "lastUsn" = "lastUsn" + 1')

        with self.assertRaisesRegex(AdministrationConflictError, "clean manifest baseline"):
            self.service.audit_sync_state(manifest, stage="pre-sync")

    def test_pre_sync_audit_rejects_unexpected_filesystem_delta(self) -> None:
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("fs-drift.json"),
        )
        (self.media / "unexpected.mp3").write_bytes(b"unexpected")

        with self.assertRaisesRegex(AdministrationConflictError, "baseline live media"):
            self.service.audit_sync_state(manifest, stage="pre-sync")

    def test_unsafe_filename_and_case_collision_fail_closed(self) -> None:
        unsafe = replace(self._source(), filename="../missing.mp3")
        with self.assertRaisesRegex(AdministrationValidationError, "unsafe"):
            self.service.plan([unsafe])

        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            connection.execute(
                "UPDATE notes SET flds = flds || ? WHERE id = 1",
                ('\x1f<img src="EXISTING.png">',),
            )
        with self.assertRaisesRegex(AdministrationConflictError, "case-insensitive"):
            self.service.plan([self._source()])

    def test_plan_uses_immutable_reads_without_creating_wal_sidecars(self) -> None:
        databases = (
            self.profile / "collection.anki2",
            self.profile / "collection.media.db2",
        )
        for database in databases:
            with _sqlite_connection(database) as connection:
                connection.execute("PRAGMA journal_mode = WAL").fetchone()
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        sidecars = tuple(
            Path(f"{database}{suffix}")
            for database in databases
            for suffix in ("-wal", "-shm")
        )
        for sidecar in sidecars:
            sidecar.unlink(missing_ok=True)
        self.assertFalse(any(path.exists() for path in sidecars))

        self.service.plan([self._source()])

        self.assertFalse(any(path.exists() for path in sidecars))

    def test_restore_detects_full_collection_content_and_scheduling_drift(self) -> None:
        mutations = (
            ("UPDATE col SET conf = '{\"changed\": true}'", "identity"),
            ("UPDATE notes SET guid = 'changed' WHERE id = 1", "identity"),
            ("UPDATE cards SET due = due + 1 WHERE id = 10", "identity"),
            ("UPDATE revlog SET ease = ease + 1 WHERE id = 20", "identity"),
        )
        for statement, expected in mutations:
            with self.subTest(statement=statement):
                manifest = self.service.plan([self._source()])
                with _sqlite_connection(
                    self.profile / "collection.anki2"
                ) as connection:
                    connection.execute(statement)
                with self.assertRaisesRegex(AdministrationConflictError, expected):
                    self.service.restore(manifest)
                self._create_collection(replace_existing=True)

    def test_plan_rejects_media_database_schema_and_meta_drift(self) -> None:
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute("DROP INDEX idx_media_dirty")
        with self.assertRaisesRegex(AdministrationConflictError, "indexes"):
            self.service.plan([self._source()])

        (self.profile / "collection.media.db2").unlink()
        self._create_media_database()
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute("INSERT INTO meta VALUES (100, 9)")
        with self.assertRaisesRegex(AdministrationConflictError, "metadata"):
            self.service.plan([self._source()])

    def test_pre_sync_prediction_rejects_scan_skip_and_deletion(self) -> None:
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("scan-skip.json"),
        )
        metadata = self.media.stat()
        os.utime(
            self.media,
            ns=(metadata.st_atime_ns, manifest.baseline.media_dir_mod * 1_000_000),
        )
        with self.assertRaisesRegex(AdministrationConflictError, "scan would be skipped"):
            self.service.audit_sync_state(manifest, stage="pre-sync")

        (self.media / "missing.mp3").unlink()
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, 0)",
                ("ghost.mp3", hashlib.sha1(b"ghost").hexdigest(), 1),
            )
        # Plan a fresh state after restoring the authorized source location only.
        fresh_manifest = self.service.plan([self._source()])
        self.service.restore(
            fresh_manifest,
            apply=True,
            confirmation=fresh_manifest.confirmation_token,
            evidence=self._evidence("deletion.json"),
        )
        with self.assertRaisesRegex(AdministrationConflictError, "deletions"):
            self.service.audit_sync_state(fresh_manifest, stage="pre-sync")

    def test_forced_media_scan_signal_is_durable(self) -> None:
        metadata = self.media.stat()
        previous_dir_mod = metadata.st_mtime_ns // 1_000_000
        os.utime(
            self.media,
            ns=(metadata.st_atime_ns, previous_dir_mod * 1_000_000),
        )

        with patch(
            "anki_builder_app.administration.local_media_recovery.fsync_directory",
            wraps=fsync_directory,
        ) as flush:
            _ensure_media_scan_signal(
                self.media,
                previous_dir_mod=previous_dir_mod,
            )

        flush.assert_called_once_with(self.media)
        self.assertNotEqual(
            self.media.stat().st_mtime_ns // 1_000_000,
            previous_dir_mod,
        )

    def test_pre_sync_prediction_uses_mtime_sha1_and_syncable_files(self) -> None:
        (self.media / "empty.mp3").write_bytes(b"")
        manifest = self.service.plan([self._source()])
        self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("mtime.json"),
        )
        existing = self.media / "existing.png"
        metadata = existing.stat()
        os.utime(
            existing,
            ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 3_000_000_000),
        )

        verified = self.service.audit_sync_state(manifest, stage="pre-sync")

        self.assertEqual(verified.predicted_additions, ("missing.mp3",))

    def test_cross_inventory_case_collision_is_rejected(self) -> None:
        (self.media / "existing.png").rename(self.media / "EXISTING.png")
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "UPDATE media SET fname = 'EXISTING.png' WHERE fname = 'existing.png'"
            )

        with self.assertRaisesRegex(AdministrationConflictError, "case-insensitive"):
            self.service.plan([self._source()])

    def test_apply_reserves_evidence_before_profile_mutation(self) -> None:
        manifest = self.service.plan([self._source()])
        invalid = Path(self.temporary.name) / "invalid-evidence.json"
        invalid.write_text("{}", encoding="utf-8")

        with self.assertRaises(AdministrationValidationError):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
            )
        with self.assertRaises((AdministrationConflictError, AdministrationValidationError)):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=FilesystemLocalMediaRecoveryEvidence(
                    invalid,
                    forbidden_root=self.profile,
                ),
            )

        self.assertFalse((self.media / "missing.mp3").exists())
        self.assertFalse(
            (self.profile / ".anki-builder-media-recovery-staging").exists()
        )

    def test_evidence_rejects_ancestor_alias_into_profile(self) -> None:
        manifest = self.service.plan([self._source()])
        alias = Path(self.temporary.name) / "profile-parent-alias"
        try:
            alias.symlink_to(self.profile.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlinks are unavailable: {exc}")
        evidence = FilesystemLocalMediaRecoveryEvidence(
            alias / self.profile.name / "inside-profile.json",
            forbidden_root=self.profile,
        )

        with self.assertRaisesRegex(
            AdministrationValidationError,
            "outside the Anki profile",
        ):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=evidence,
            )

        self.assertFalse((self.media / "missing.mp3").exists())

    def test_failed_apply_is_preserved_and_retry_uses_new_evidence(self) -> None:
        manifest = self.service.plan([self._source()])
        evidence_path = Path(self.temporary.name) / "failed.json"
        evidence = FilesystemLocalMediaRecoveryEvidence(
            evidence_path,
            forbidden_root=self.profile,
        )
        with patch(
            "anki_builder_app.administration.local_media_recovery._stage_recovery_copy",
            side_effect=AdministrationConflictError("copy failed"),
        ):
            with self.assertRaisesRegex(AdministrationConflictError, "copy failed"):
                self.service.restore(
                    manifest,
                    apply=True,
                    confirmation=manifest.confirmation_token,
                    evidence=evidence,
                )
        failure = json.loads(evidence_path.read_text(encoding="utf-8"))
        self.assertEqual(failure["state"], "failed")
        self.assertEqual(failure["manifest_sha256"], manifest.manifest_sha256)
        self.assertFalse((self.media / "missing.mp3").exists())

        retry_evidence = self._evidence("failed-retry.json")
        receipt = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=retry_evidence,
        )
        self.assertEqual(receipt.status, "applied")
        retry_path = Path(self.temporary.name) / "failed-retry.json"
        self.assertEqual(
            json.loads(retry_path.read_text(encoding="utf-8")),
            receipt.payload(),
        )
        self.assertEqual(
            json.loads(evidence_path.read_text(encoding="utf-8"))["state"],
            "failed",
        )

    def test_pending_intent_is_preserved_and_new_attempt_cleans_staging(self) -> None:
        manifest = self.service.plan([self._source()])
        evidence = self._evidence("pending.json")
        evidence.reserve(manifest)
        staging = (
            self.profile
            / ".anki-builder-media-recovery-staging"
            / manifest.manifest_sha256
        )
        staging.mkdir(parents=True)
        stage_file = staging / hashlib.sha256(b"missing.mp3").hexdigest()
        stage_file.write_bytes(self.missing_bytes)
        (self.media / "missing.mp3").write_bytes(self.missing_bytes)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "new receipt path",
        ):
            self.service.restore(
                manifest,
                apply=True,
                confirmation=manifest.confirmation_token,
                evidence=evidence,
            )
        receipt = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("pending-retry.json"),
        )

        self.assertEqual(receipt.restored_count, 0)
        self.assertEqual(receipt.already_present_count, 1)
        self.assertFalse(stage_file.exists())
        self.assertFalse(
            any(path.name.startswith(".part-") for path in self.media.iterdir())
        )

    def test_finalization_failure_preserves_pending_and_retry_uses_new_path(self) -> None:
        manifest = self.service.plan([self._source()])
        evidence_path = Path(self.temporary.name) / "finalize.json"
        evidence = FilesystemLocalMediaRecoveryEvidence(
            evidence_path,
            forbidden_root=self.profile,
        )
        with patch(
            "anki_builder_app.administration.local_media_recovery._replace_durable",
            side_effect=AdministrationConflictError("evidence unavailable"),
        ):
            with self.assertRaisesRegex(
                AdministrationConflictError,
                "evidence remained pending",
            ):
                self.service.restore(
                    manifest,
                    apply=True,
                    confirmation=manifest.confirmation_token,
                    evidence=evidence,
                )
        self.assertEqual(
            json.loads(evidence_path.read_text(encoding="utf-8"))["state"],
            "pending",
        )
        self.assertEqual((self.media / "missing.mp3").read_bytes(), self.missing_bytes)

        receipt = self.service.restore(
            manifest,
            apply=True,
            confirmation=manifest.confirmation_token,
            evidence=self._evidence("finalize-retry.json"),
        )

        self.assertEqual(receipt.already_present_count, 1)
        self.assertEqual(
            json.loads(evidence_path.read_text(encoding="utf-8"))["state"],
            "pending",
        )
        self.assertEqual(
            json.loads(
                (Path(self.temporary.name) / "finalize-retry.json").read_text(
                    encoding="utf-8"
                )
            ),
            receipt.payload(),
        )

    def test_evidence_reservation_rejects_unwritable_destination(self) -> None:
        manifest = self.service.plan([self._source()])
        evidence = self._evidence("unwritable.json")
        with patch(
            "anki_builder_app.administration.local_media_recovery.os.open",
            side_effect=PermissionError,
        ):
            with self.assertRaisesRegex(
                AdministrationValidationError,
                "could not be reserved",
            ):
                evidence.reserve(manifest)

    def test_process_parser_detects_anki_python_launcher(self) -> None:
        payload = json.dumps(
            {
                "ProcessId": 44,
                "Name": "pythonw.exe",
                "ExecutablePath": r"C:\Users\u\AppData\Local\AnkiProgramFiles\python.exe",
                "CommandLine": "pythonw.exe -c import aqt; aqt.run()",
            }
        ).encode()
        processes = _windows_processes_from_json(payload)

        self.assertEqual(processes[0][0], 44)
        self.assertTrue(
            _looks_like_anki_process(
                name=processes[0][1],
                executable_path=processes[0][2],
                command_line=processes[0][3],
            )
        )
        self.assertFalse(
            _looks_like_anki_process(
                name="python.exe",
                executable_path=r"C:\Python\python.exe",
                command_line="python unrelated.py",
            )
        )
        self.assertFalse(
            _looks_like_anki_process(
                name="python.exe",
                executable_path=(
                    r"C:\Users\u\AppData\Local\AnkiProgramFiles\python\python.exe"
                ),
                command_line=(
                    "python.exe -m "
                    "anki_builder_app.tools.recover_local_anki_media plan"
                ),
            )
        )
        self.assertTrue(
            _looks_like_anki_process(
                name="python.exe",
                executable_path=(
                    r"C:\Users\u\AppData\Local\AnkiProgramFiles\python\python.exe"
                ),
                command_line=(
                    "python.exe C:\\Users\\u\\AppData\\Local\\AnkiProgramFiles\\"
                    ".venv\\Scripts\\ankiw.exe"
                ),
            )
        )

    def _source(self) -> LocalMediaRecoverySource:
        return LocalMediaRecoverySource(
            filename="missing.mp3",
            source_path=self.source,
            size=len(self.missing_bytes),
            sha256=_sha256(self.missing_bytes),
            provenance=(
                MediaSourceProvenance(
                    kind="archive_match",
                    label="validated historical package",
                    container_sha256="a" * 64,
                ),
            ),
        )

    def _evidence(self, name: str) -> FilesystemLocalMediaRecoveryEvidence:
        return FilesystemLocalMediaRecoveryEvidence(
            Path(self.temporary.name) / name,
            forbidden_root=self.profile,
        )

    def _create_collection(self, *, replace_existing: bool = False) -> None:
        if replace_existing:
            (self.profile / "collection.anki2").unlink()
        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            connection.create_collation(
                "unicase",
                lambda left, right: (left.casefold() > right.casefold())
                - (left.casefold() < right.casefold()),
            )
            connection.execute(
                "CREATE TABLE col ("
                "id INTEGER PRIMARY KEY, crt INTEGER NOT NULL, mod INTEGER NOT NULL, "
                "scm INTEGER NOT NULL, ver INTEGER NOT NULL, dty INTEGER NOT NULL, "
                "usn INTEGER NOT NULL, ls INTEGER NOT NULL, conf TEXT NOT NULL, "
                "models TEXT NOT NULL, decks TEXT NOT NULL, dconf TEXT NOT NULL, "
                "tags TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO col VALUES (1, 1234, 1, 1, 18, 0, 0, 0, "
                "'{}', '{}', '{}', '{}', '{}')"
            )
            connection.execute("CREATE INDEX ix_col_crt ON col(crt)")
            connection.execute(
                "CREATE TABLE notes ("
                "id INTEGER PRIMARY KEY, guid TEXT NOT NULL, mid INTEGER NOT NULL, "
                "mod INTEGER NOT NULL, usn INTEGER NOT NULL, tags TEXT NOT NULL, "
                "flds TEXT NOT NULL, sfld INTEGER NOT NULL, csum INTEGER NOT NULL, "
                "flags INTEGER NOT NULL, data TEXT NOT NULL)"
            )
            connection.execute("CREATE INDEX ix_notes_flds ON notes(flds)")
            connection.execute(
                "INSERT INTO notes VALUES "
                "(?, 'guid', 1, 1, 0, '', ?, 'word', 0, 0, '')",
                (
                    1,
                    'word\x1f[sound:missing.mp3]\x1f<img src="existing.png">',
                ),
            )
            connection.execute(
                "CREATE TABLE cards ("
                "id INTEGER PRIMARY KEY, nid INTEGER NOT NULL, did INTEGER NOT NULL, "
                "ord INTEGER NOT NULL, mod INTEGER NOT NULL, usn INTEGER NOT NULL, "
                "type INTEGER NOT NULL, queue INTEGER NOT NULL, due INTEGER NOT NULL, "
                "ivl INTEGER NOT NULL, factor INTEGER NOT NULL, reps INTEGER NOT NULL, "
                "lapses INTEGER NOT NULL, left INTEGER NOT NULL, odue INTEGER NOT NULL, "
                "odid INTEGER NOT NULL, flags INTEGER NOT NULL, data TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO cards VALUES "
                "(10, 1, 1, 0, 1, 0, 2, 2, 3, 4, 2500, 5, 0, 0, 0, 0, 0, '')"
            )
            connection.execute(
                "CREATE TABLE revlog ("
                "id INTEGER PRIMARY KEY, cid INTEGER NOT NULL, usn INTEGER NOT NULL, "
                "ease INTEGER NOT NULL, ivl INTEGER NOT NULL, lastIvl INTEGER NOT NULL, "
                "factor INTEGER NOT NULL, time INTEGER NOT NULL, type INTEGER NOT NULL)"
            )
            connection.execute(
                "INSERT INTO revlog VALUES (20, 10, 0, 3, 4, 3, 2500, 100, 1)"
            )
            connection.execute(
                "CREATE TABLE unrelated_unicase "
                "(name TEXT PRIMARY KEY COLLATE unicase) WITHOUT ROWID"
            )
            connection.execute("INSERT INTO unrelated_unicase VALUES ('value')")

    def _alias_index_root_to_table(self, table: str, index: str) -> None:
        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            table_root = connection.execute(
                "SELECT rootpage FROM sqlite_schema WHERE name = ?",
                (table,),
            ).fetchone()[0]
            connection.execute("PRAGMA writable_schema = ON")
            connection.execute(
                "UPDATE sqlite_schema SET rootpage = ? WHERE name = ?",
                (table_root, index),
            )

    def _create_media_database(self) -> None:
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute('CREATE TABLE meta ("dirMod" INTEGER, "lastUsn" INTEGER)')
            connection.execute("INSERT INTO meta VALUES (100, 9)")
            connection.execute(
                "CREATE TABLE media ("
                "fname TEXT NOT NULL PRIMARY KEY, csum TEXT, "
                "mtime INT NOT NULL, dirty INT NOT NULL) WITHOUT ROWID"
            )
            connection.execute(
                "CREATE INDEX idx_media_dirty ON media(dirty) WHERE dirty = 1"
            )
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                (
                    "existing.png",
                    hashlib.sha1(self.existing_bytes).hexdigest(),
                    int((self.media / "existing.png").stat().st_mtime),
                    0,
                ),
            )


class _GuardCheckingEvidence:
    def __init__(
        self,
        *,
        delegate: FilesystemLocalMediaRecoveryEvidence,
        profile_guard: _ProfileAccessGuard,
        operation_lock: _OperationLock,
    ) -> None:
        self.delegate = delegate
        self.profile_guard = profile_guard
        self.operation_lock = operation_lock
        self.events: list[str] = []

    def reserve(self, manifest: LocalMediaRecoveryManifest) -> None:
        self._require_guards()
        self.events.append("reserve")
        self.delegate.reserve(manifest)

    def finalize_success(self, receipt: LocalMediaRecoveryReceipt) -> None:
        self._require_guards()
        self.events.append("success")
        self.delegate.finalize_success(receipt)

    def finalize_failure(
        self,
        manifest: LocalMediaRecoveryManifest,
        *,
        error_type: str,
    ) -> None:
        self._require_guards()
        self.events.append("failure")
        self.delegate.finalize_failure(manifest, error_type=error_type)

    def _require_guards(self) -> None:
        if not self.profile_guard.active or not self.operation_lock.active:
            raise AssertionError("restore evidence must finalize under both guards")


class _ProcessProbe:
    def __init__(self, running: bool) -> None:
        self.running = running

    def is_running(self) -> bool:
        return self.running


class _ProfileAccessGuard:
    def __init__(self) -> None:
        self.active = False
        self.hold_count = 0

    @contextmanager
    def hold(self, _paths: LocalAnkiProfilePaths) -> Iterator[None]:
        self.hold_count += 1
        self.active = True
        try:
            yield
        finally:
            self.active = False


class _OperationLock:
    def __init__(self) -> None:
        self.active = False
        self.hold_count = 0

    @contextmanager
    def hold(self, _profile_dir: Path) -> Iterator[None]:
        self.hold_count += 1
        self.active = True
        try:
            yield
        finally:
            self.active = False


class _SequencedProcessProbe:
    def __init__(self, results: list[bool]) -> None:
        self.results = iter(results)

    def is_running(self) -> bool:
        return next(self.results)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _protect_windows_dacl(path: Path) -> None:
    """Give a test file a protected DACL without changing its entries."""

    import ctypes
    from ctypes import wintypes

    security_descriptor = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_named_security_info = advapi32.GetNamedSecurityInfoW
    get_named_security_info.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    get_named_security_info.restype = wintypes.DWORD
    set_named_security_info = advapi32.SetNamedSecurityInfoW
    set_named_security_info.argtypes = (
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    set_named_security_info.restype = wintypes.DWORD
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    result = get_named_security_info(
        os.fspath(path),
        1,  # SE_FILE_OBJECT
        0x00000004,  # DACL_SECURITY_INFORMATION
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(security_descriptor),
    )
    if result:
        raise ctypes.WinError(result)
    try:
        result = set_named_security_info(
            os.fspath(path),
            1,  # SE_FILE_OBJECT
            0x00000004 | 0x80000000,
            # DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
            None,
            None,
            dacl,
            None,
        )
        if result:
            raise ctypes.WinError(result)
    finally:
        local_free(security_descriptor)


@contextmanager
def _sqlite_connection(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()

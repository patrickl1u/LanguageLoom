"""SQLite ownership and restart-safe work quanta for existing-note audio."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
import json
import secrets
import sqlite3
from typing import Literal, cast

from anki_builder_app.audio.voices import CHINESE_DEFAULT_VOICE, voice_preset
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.sqlite_base import SqliteRepository

from .models import (
    AUDIO_REFRESH_LEASE_SECONDS,
    AudioGenerationState,
    AudioRefreshClaim,
    AudioRefreshCounts,
    AudioRefreshItem,
    AudioRefreshItemResult,
    AudioRefreshJob,
    AudioRefreshLeaseLostError,
    AudioRefreshSnapshot,
    AudioRefreshState,
    AudioRefreshStoppedError,
    AudioRecording,
    AudioRefreshSyncState,
    audio_refresh_sync_state,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SqliteAudioRefreshRepository(SqliteRepository):
    """Claims serialize globally; every mutating worker call checks its lease."""

    def __init__(
        self, database: RuntimeDatabase, connection: sqlite3.Connection | None = None,
        *, clock: Callable[[], datetime] = _utc_now,
        lease_seconds: int = AUDIO_REFRESH_LEASE_SECONDS,
    ) -> None:
        super().__init__(database, connection)
        if lease_seconds <= 0:
            raise ValueError("audio refresh lease must be positive")
        self.clock = clock
        self.lease_seconds = lease_seconds

    def _now(self) -> str:
        return self.clock().astimezone(UTC).isoformat(timespec="microseconds")

    def _after(self, seconds: int) -> str:
        return (self.clock().astimezone(UTC) + timedelta(seconds=seconds)).isoformat(timespec="microseconds")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self.connection() as connection:
            owned = self._transaction_connection is None
            if owned:
                connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                if owned:
                    connection.rollback()
                raise
            self.commit(connection)

    def enqueue(self, snapshot: AudioRefreshSnapshot) -> AudioRefreshJob:
        voice_preset(snapshot.voice_id, "zh")
        with self._write() as connection:
            self._validate_snapshot(connection, snapshot)
            row = connection.execute(
                "SELECT * FROM audio_refresh_jobs WHERE profile_id=? "
                "AND state IN ('queued','running','waiting_sync','cancel_requested','blocked')",
                (snapshot.profile_id,),
            ).fetchone()
            if row is not None:
                job = self._job(connection, row)
                if job.snapshot.app_user_id != snapshot.app_user_id:
                    raise PermissionError("audio refresh job belongs to another owner")
                if replace(job.snapshot, settings_revision=snapshot.settings_revision) != snapshot or job.cancel_requested:
                    raise AudioRefreshStoppedError("the previous refresh must stop first")
                return job
            now = self._now()
            job_id = secrets.token_urlsafe(18)
            connection.execute(
                "INSERT INTO audio_refresh_jobs(id,app_user_id,profile_id,snapshot_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (job_id, snapshot.app_user_id, snapshot.profile_id,
                 json.dumps(asdict(snapshot), sort_keys=True, separators=(",", ":")), now, now),
            )
            return self._required_job(connection, job_id)

    def get_job(self, job_id: str) -> AudioRefreshJob | None:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM audio_refresh_jobs WHERE id=?", (job_id,)).fetchone()
            return self._job(connection, row) if row is not None else None

    def latest_for_owner(self, app_user_id: int, profile_id: str) -> AudioRefreshJob | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM audio_refresh_jobs WHERE app_user_id=? AND profile_id=? "
                "ORDER BY created_at DESC,id DESC LIMIT 1", (app_user_id, profile_id),
            ).fetchone()
            return self._job(connection, row) if row is not None else None

    def list_jobs(
        self, *, limit: int = 25, offset: int = 0,
        state: str | None = None, app_user_id: int | None = None,
    ) -> tuple[AudioRefreshJob, ...]:
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError("audio refresh page bounds are invalid")
        clauses: list[str] = []
        values: list[object] = []
        if state is not None:
            clauses.append("state=?")
            values.append(state)
        if app_user_id is not None:
            clauses.append("app_user_id=?")
            values.append(app_user_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM audio_refresh_jobs" + where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                (*values, limit, offset),
            ).fetchall()
            return tuple(self._job(connection, row) for row in rows)

    def cancel(self, job_id: str, *, app_user_id: int, reason_code: str = "cancelled_by_owner") -> AudioRefreshJob:
        _validate_reason(reason_code)
        with self._write() as connection:
            job = self._required_job(connection, job_id)
            if job.snapshot.app_user_id != app_user_id:
                raise PermissionError("audio refresh job belongs to another owner")
            self._cancel(connection, job_id, reason_code)
            return self._required_job(connection, job_id)

    def cancel_for_profile(self, profile_id: str, *, app_user_id: int, reason_code: str) -> None:
        _validate_reason(reason_code)
        with self._write() as connection:
            rows = connection.execute(
                "SELECT id FROM audio_refresh_jobs WHERE profile_id=? AND app_user_id=? "
                "AND state IN ('queued','running','waiting_sync','cancel_requested','blocked')",
                (profile_id, app_user_id),
            ).fetchall()
            for row in rows:
                self._cancel(connection, str(row["id"]), reason_code)

    def cancel_claim(self, claim: AudioRefreshClaim, *, reason_code: str) -> AudioRefreshJob:
        """Persist a worker stop only while it still owns this exact lease."""

        _validate_reason(reason_code)
        with self._write() as connection:
            job = self._assert_claim(connection, claim, allow_cancelled=True)
            if not job.cancel_requested:
                self._cancel(connection, job.id, reason_code)
            return self._required_job(connection, job.id)

    def _cancel(self, connection: sqlite3.Connection, job_id: str, reason: str) -> None:
        connection.execute(
            "UPDATE audio_refresh_jobs SET cancel_requested=1, "
            "state=CASE WHEN lease_token='' THEN 'cancelled' ELSE 'cancel_requested' END, "
            "reason_code=?,updated_at=? WHERE id=? "
            "AND state IN ('queued','running','waiting_sync','cancel_requested','blocked')",
            (reason, self._now(), job_id),
        )

    def retry_failed(self, job_id: str, *, app_user_id: int) -> AudioRefreshJob:
        with self._write() as connection:
            job = self._required_job(connection, job_id)
            if job.snapshot.app_user_id != app_user_id:
                raise PermissionError("audio refresh job belongs to another owner")
            if job.state != "completed_with_errors" or job.cancel_requested:
                raise ValueError("only a settled refresh with failed items can be retried")
            self._validate_snapshot(connection, job.snapshot)
            if job.sync_state not in {"not_required", "synchronized"}:
                raise ValueError("mutation recovery must settle before retrying generation")
            conflict = connection.execute(
                "SELECT 1 FROM audio_refresh_jobs WHERE profile_id=? AND id<>? "
                "AND state IN ('queued','running','waiting_sync','cancel_requested','blocked')",
                (job.snapshot.profile_id, job.id),
            ).fetchone()
            if conflict is not None:
                raise ValueError("another audio refresh is active for this profile")
            # Successful fields are recognized as current on the next attempt.
            # Only notes that actually contain failed clips re-enter generation.
            changed = connection.execute(
                "UPDATE audio_refresh_items SET generation_state='pending',sync_state='not_required',"
                "updated_clips=0,current_clips=0,preserved_clips=0,failed_clips=0,"
                "mutation_id='',sync_job_id='',reason_code='',planned_result_json='',prepared_recordings_json='' "
                "WHERE job_id=? AND failed_clips>0 "
                "AND generation_state<>'uncertain' AND sync_state IN ('not_required','synchronized')",
                (job_id,),
            ).rowcount
            if not changed:
                raise ValueError("there are no safely retryable failed items")
            connection.execute(
                "UPDATE audio_refresh_jobs SET state='queued',not_before_at='',reason_code='',updated_at=? WHERE id=?",
                (self._now(), job_id),
            )
            return self._required_job(connection, job_id)

    def claim_next(self) -> AudioRefreshClaim | None:
        with self._write() as connection:
            now = self._now()
            self._recover_expired(connection, now)
            recovered = connection.execute(
                "SELECT DISTINCT j.id FROM audio_refresh_jobs j JOIN audio_refresh_items i ON i.job_id=j.id "
                "JOIN anki_mutation_outcomes o ON o.mutation_id=i.mutation_id AND o.app_user_id=j.app_user_id "
                "WHERE j.state IN ('blocked','cancelled') AND j.lease_token='' AND o.commit_state='committed' "
                "AND ((i.generation_state='uncertain' AND i.planned_result_json<>'' "
                "AND o.sync_state IN ('media_pending','synchronized')) "
                "OR (i.generation_state<>'uncertain' AND i.sync_state<>o.sync_state "
                "AND o.sync_state IN ('pending','media_pending','synchronized'))) LIMIT 100",
            ).fetchall()
            for row in recovered:
                job_id = str(row["id"])
                self._reconcile_sync(connection, job_id)
                self._settle(connection, job_id)
            if connection.execute("SELECT 1 FROM audio_refresh_jobs WHERE lease_token<>'' LIMIT 1").fetchone():
                return None
            rows = connection.execute(
                "SELECT id FROM audio_refresh_jobs WHERE state IN ('queued','waiting_sync') "
                "AND cancel_requested=0 AND (not_before_at='' OR not_before_at<=?) "
                "ORDER BY last_claim_sequence,created_at,id", (now,),
            ).fetchall()
            for row in rows:
                job_id = str(row["id"])
                self._reconcile_sync(connection, job_id)
                job = self._settle(connection, job_id)
                if job.state not in {"queued", "waiting_sync"}:
                    continue
                try:
                    self._validate_snapshot(connection, job.snapshot)
                except AudioRefreshStoppedError:
                    self._cancel(connection, job_id, "target_changed")
                    continue
                token = secrets.token_urlsafe(32)
                expires = self._after(self.lease_seconds)
                sequence = int(connection.execute(
                    "SELECT COALESCE(MAX(last_claim_sequence),0)+1 FROM audio_refresh_jobs"
                ).fetchone()[0])
                connection.execute(
                    "UPDATE audio_refresh_jobs SET state='running',lease_token=?,lease_expires_at=?,"
                    "last_claim_sequence=?,updated_at=? WHERE id=?",
                    (token, expires, sequence, now, job_id),
                )
                return AudioRefreshClaim(self._required_job(connection, job_id), token, expires)
            return None

    def assert_claim(self, claim: AudioRefreshClaim, *, allow_cancelled: bool = False) -> AudioRefreshJob:
        with self.connection() as connection:
            return self._assert_claim(connection, claim, allow_cancelled=allow_cancelled)

    def _assert_claim(
        self, connection: sqlite3.Connection, claim: AudioRefreshClaim, *, allow_cancelled: bool = False,
    ) -> AudioRefreshJob:
        row = connection.execute(
            "SELECT * FROM audio_refresh_jobs WHERE id=? AND lease_token=? "
            "AND lease_token<>'' AND lease_expires_at>?",
            (claim.job.id, claim.lease_token, self._now()),
        ).fetchone()
        if row is None:
            raise AudioRefreshLeaseLostError("audio refresh lease is no longer owned")
        job = self._job(connection, row)
        if job.snapshot != claim.job.snapshot:
            raise AudioRefreshLeaseLostError("audio refresh claim snapshot changed")
        if not allow_cancelled:
            if job.cancel_requested:
                raise AudioRefreshStoppedError("audio refresh has been stopped")
            self._validate_snapshot(connection, job.snapshot)
        return job

    def renew_lease(self, claim: AudioRefreshClaim) -> AudioRefreshClaim:
        with self._write() as connection:
            job = self._assert_claim(connection, claim, allow_cancelled=True)
            expires = self._after(self.lease_seconds)
            connection.execute("UPDATE audio_refresh_jobs SET lease_expires_at=? WHERE id=?", (expires, job.id))
            return AudioRefreshClaim(job, claim.lease_token, expires)

    def bind_recipe(self, claim: AudioRefreshClaim, recipe_id: str) -> None:
        """Pin synthesis configuration once; a changed backend stops this job."""

        if not recipe_id or len(recipe_id) > 200 or any(
            character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-" for character in recipe_id
        ):
            raise ValueError("audio refresh recipe identity is invalid")
        stopped = False
        with self._write() as connection:
            job = self._assert_claim(connection, claim)
            row = connection.execute("SELECT recipe_id FROM audio_refresh_jobs WHERE id=?", (job.id,)).fetchone()
            assert row is not None
            existing = str(row[0])
            if existing and existing != recipe_id:
                self._cancel(connection, job.id, "voice_configuration_changed")
                stopped = True
            elif not existing:
                connection.execute("UPDATE audio_refresh_jobs SET recipe_id=?,updated_at=? WHERE id=?", (recipe_id, self._now(), job.id))
        if stopped:
            raise AudioRefreshStoppedError("voice_configuration_changed")

    def set_inventory(self, claim: AudioRefreshClaim, note_ids: Iterable[int]) -> AudioRefreshJob:
        ids = tuple(note_ids)
        if any(type(note_id) is not int or note_id <= 0 for note_id in ids):
            raise ValueError("audio refresh inventory requires positive note ids")
        ids = tuple(sorted(set(ids)))
        with self._write() as connection:
            job = self._assert_claim(connection, claim)
            if job.total_notes is not None:
                existing = tuple(int(row[0]) for row in connection.execute(
                    "SELECT note_id FROM audio_refresh_items WHERE job_id=? ORDER BY note_id", (job.id,),
                ))
                if existing != ids:
                    raise ValueError("audio refresh inventory is already frozen")
                return job
            connection.executemany(
                "INSERT INTO audio_refresh_items(job_id,note_id) VALUES(?,?)",
                ((job.id, note_id) for note_id in ids),
            )
            connection.execute("UPDATE audio_refresh_jobs SET inventory_complete=1,updated_at=? WHERE id=?", (self._now(), job.id))
            return self._required_job(connection, job.id)

    def next_item(self, claim: AudioRefreshClaim) -> AudioRefreshItem | None:
        with self._write() as connection:
            job = self._assert_claim(connection, claim)
            self._reconcile_sync(connection, job.id)
            pending_sync = connection.execute(
                "SELECT * FROM audio_refresh_items WHERE job_id=? AND mutation_id<>'' "
                "AND sync_state NOT IN ('not_required','media_pending','synchronized') ORDER BY note_id LIMIT 1",
                (job.id,),
            ).fetchone()
            if pending_sync is not None:
                return _item(pending_sync)
            running = connection.execute(
                "SELECT * FROM audio_refresh_items WHERE job_id=? AND generation_state='running' LIMIT 1", (job.id,),
            ).fetchone()
            if running is not None:
                return _item(running)
            row = connection.execute(
                "SELECT * FROM audio_refresh_items WHERE job_id=? AND generation_state='pending' ORDER BY note_id LIMIT 1",
                (job.id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE audio_refresh_items SET generation_state='running',attempts=attempts+1 WHERE job_id=? AND note_id=?",
                (job.id, int(row["note_id"])),
            )
            return self._required_item(connection, job.id, int(row["note_id"]))

    def begin_mutation(
        self, claim: AudioRefreshClaim, item: AudioRefreshItem, mutation_id: str,
        *, planned_result: AudioRefreshItemResult | None = None,
        recordings: Mapping[str, AudioRecording] | None = None,
    ) -> AudioRefreshItem:
        if not mutation_id or mutation_id != mutation_id.strip() or len(mutation_id) > 160:
            raise ValueError("audio refresh mutation identity is invalid")
        if planned_result is not None and planned_result.mutation_id != mutation_id:
            raise ValueError("planned audio outcome must bind its mutation identity")
        prepared = recordings or {}
        if any(recording.mutation_id != mutation_id for recording in prepared.values()):
            raise ValueError("prepared recordings must bind the note mutation")
        with self._write() as connection:
            self._assert_claim(connection, claim)
            current = self._owned_item(connection, claim, item)
            if current.generation_state != "running":
                raise ValueError("audio refresh note is not owned for generation")
            if current.mutation_id and current.mutation_id != mutation_id:
                raise ValueError("audio refresh mutation identity cannot be replaced")
            if current.mutation_id:
                saved = connection.execute(
                    "SELECT planned_result_json,prepared_recordings_json FROM audio_refresh_items WHERE job_id=? AND note_id=?",
                    (item.job_id, item.note_id),
                ).fetchone()
                assert saved is not None
                if planned_result is not None and json.loads(str(saved[0]) or "null") != asdict(planned_result):
                    raise ValueError("a prepared audio mutation outcome cannot be replaced")
                if recordings is not None and json.loads(str(saved[1]) or "{}") != {role: asdict(value) for role, value in prepared.items()}:
                    raise ValueError("prepared audio recordings cannot be replaced")
                return current
            connection.execute(
                "UPDATE audio_refresh_items SET mutation_id=?,sync_state='unknown',planned_result_json=?,prepared_recordings_json=? "
                "WHERE job_id=? AND note_id=?",
                (mutation_id, json.dumps(asdict(planned_result)) if planned_result is not None else "",
                 json.dumps({role: asdict(value) for role, value in prepared.items()}, sort_keys=True), item.job_id, item.note_id),
            )
            return self._required_item(connection, item.job_id, item.note_id)

    def record_item(self, claim: AudioRefreshClaim, item: AudioRefreshItem, result: AudioRefreshItemResult) -> AudioRefreshJob:
        with self._write() as connection:
            self._assert_claim(connection, claim, allow_cancelled=True)
            current = self._owned_item(connection, claim, item)
            if current.generation_state not in {"running", "completed", "failed", "preserved"}:
                raise ValueError("audio refresh note is not owned for completion")
            if current.mutation_id and current.mutation_id != result.mutation_id:
                raise ValueError("audio refresh completion cannot discard a persisted mutation")
            if result.mutation_id and not current.mutation_id:
                raise ValueError("audio refresh mutation must be fenced before writing")
            connection.execute(
                "UPDATE audio_refresh_items SET generation_state=?,sync_state=?,updated_clips=?,current_clips=?,"
                "preserved_clips=?,failed_clips=?,mutation_id=?,sync_job_id=?,reason_code=? WHERE job_id=? AND note_id=?",
                (result.generation_state, result.sync_state, result.counts.updated, result.counts.current,
                 result.counts.preserved, result.counts.failed, result.mutation_id, result.sync_job_id,
                 result.reason_code, item.job_id, item.note_id),
            )
            connection.execute("UPDATE audio_refresh_jobs SET updated_at=? WHERE id=?", (self._now(), item.job_id))
            return self._required_job(connection, item.job_id)

    def clear_unstarted_mutation(self, claim: AudioRefreshClaim, item: AudioRefreshItem) -> AudioRefreshItem:
        """Clear a known pre-write rejection, never an armed/committed outcome."""

        with self._write() as connection:
            self._assert_claim(connection, claim, allow_cancelled=True)
            current = self._owned_item(connection, claim, item)
            if current.generation_state != "running":
                raise ValueError("only the current note may clear a rejected write")
            outcome = connection.execute(
                "SELECT commit_state FROM anki_mutation_outcomes WHERE mutation_id=?", (current.mutation_id,),
            ).fetchone()
            if outcome is not None and str(outcome[0]) != "no_changes":
                raise ValueError("an armed or committed mutation cannot be cleared")
            connection.execute(
                "UPDATE audio_refresh_items SET mutation_id='',sync_job_id='',sync_state='not_required',planned_result_json='',"
                "prepared_recordings_json='' WHERE job_id=? AND note_id=?",
                (item.job_id, item.note_id),
            )
            return self._required_item(connection, item.job_id, item.note_id)

    def reconcile_sync(self, claim: AudioRefreshClaim) -> AudioRefreshJob:
        """Project authoritative recovery without running any synchronization."""

        with self._write() as connection:
            self._assert_claim(connection, claim, allow_cancelled=True)
            self._reconcile_sync(connection, claim.job.id)
            return self._required_job(connection, claim.job.id)

    def defer(self, claim: AudioRefreshClaim, *, delay_seconds: int = 5, reason_code: str = "") -> AudioRefreshJob:
        _validate_reason(reason_code)
        if type(delay_seconds) is not int or delay_seconds < 0:
            raise ValueError("audio refresh delay must be nonnegative")
        with self._write() as connection:
            self._assert_claim(connection, claim, allow_cancelled=True)
            # Work may be retried only while no write has been fenced.
            connection.execute(
                "UPDATE audio_refresh_items SET generation_state='pending' WHERE job_id=? "
                "AND generation_state='running' AND mutation_id=''", (claim.job.id,),
            )
            inflight = connection.execute(
                "SELECT 1 FROM audio_refresh_items WHERE job_id=? AND generation_state='running' AND mutation_id<>'' LIMIT 1",
                (claim.job.id,),
            ).fetchone()
            if inflight is not None:
                connection.execute(
                    "UPDATE audio_refresh_items SET generation_state='uncertain',sync_state='unknown',reason_code='mutation_recovery_required' "
                    "WHERE job_id=? AND generation_state='running' AND mutation_id<>''", (claim.job.id,),
                )
            connection.execute(
                "UPDATE audio_refresh_jobs SET lease_token='',lease_expires_at='',not_before_at=?,"
                "reason_code=CASE WHEN cancel_requested=1 THEN reason_code ELSE ? END,updated_at=? WHERE id=?",
                (self._after(delay_seconds) if delay_seconds else "", reason_code, self._now(), claim.job.id),
            )
            self._reconcile_sync(connection, claim.job.id)
            return self._settle(connection, claim.job.id)

    def release(self, claim: AudioRefreshClaim) -> AudioRefreshJob:
        return self.defer(claim, delay_seconds=0)

    def recordings_for_note(self, snapshot: AudioRefreshSnapshot, note_id: int) -> dict[str, AudioRecording]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT r.* FROM audio_refresh_recordings r LEFT JOIN anki_mutation_outcomes o "
                "ON o.mutation_id=r.mutation_id AND o.app_user_id=r.app_user_id "
                "WHERE r.app_user_id=? AND r.profile_id=? AND r.account_id=? AND r.note_id=? "
                "AND (r.origin<>'generated' OR (o.commit_state='committed' AND o.sync_state IN ('media_pending','synchronized')))",
                (snapshot.app_user_id, snapshot.profile_id, snapshot.account_id, note_id),
            ).fetchall()
            return {str(row["role"]): AudioRecording(
                origin=cast(Literal["generated", "manual", "imported"], str(row["origin"])),
                recipe_id=str(row["recipe_id"]), voice_id=str(row["voice_id"]),
                field_sha256=str(row["field_sha256"]), media_sha256=str(row["media_sha256"]),
                request_sha256=str(row["request_sha256"]), mutation_id=str(row["mutation_id"]),
            ) for row in rows}

    def record_recordings(self, claim: AudioRefreshClaim, item: AudioRefreshItem, recordings: Mapping[str, AudioRecording]) -> None:
        with self._write() as connection:
            job = self._assert_claim(connection, claim, allow_cancelled=True)
            current = self._owned_item(connection, claim, item)
            if not current.mutation_id or any(recording.mutation_id != current.mutation_id for recording in recordings.values()):
                raise ValueError("audio recording must belong to the note mutation")
            self._store_recordings(connection, job.snapshot, item.note_id, recordings)
            connection.execute(
                "UPDATE audio_refresh_items SET prepared_recordings_json='' WHERE job_id=? AND note_id=?",
                (item.job_id, item.note_id),
            )

    def record_confirmed_recordings(
        self, snapshot: AudioRefreshSnapshot, note_id: int, recordings: Mapping[str, AudioRecording],
    ) -> None:
        """Record ordinary audio edits only after a known owned local commit."""

        with self._write() as connection:
            self._validate_snapshot(connection, snapshot)
            self._store_recordings(connection, snapshot, note_id, recordings)

    def prepare_manual_recordings(
        self, snapshot: AudioRefreshSnapshot, note_id: int, recordings: Mapping[str, AudioRecording],
    ) -> None:
        """Preserve exact manual bytes even if acknowledgement is lost after write."""

        if type(note_id) is not int or note_id <= 0:
            raise ValueError("manual audio guard requires a positive note id")
        with self._write() as connection:
            self._validate_snapshot(connection, snapshot)
            for role, recording in recordings.items():
                if not role or len(role) > 80 or recording.origin != "manual":
                    raise ValueError("pre-write audio guards require manual recordings")
                key = (snapshot.app_user_id, snapshot.profile_id, snapshot.account_id, note_id, role, recording.mutation_id)
                existing = connection.execute(
                    "SELECT * FROM audio_refresh_manual_guards WHERE app_user_id=? AND profile_id=? AND account_id=? "
                    "AND note_id=? AND role=? AND mutation_id=?", key,
                ).fetchone()
                if existing is not None:
                    if _recording(existing) != recording:
                        raise ValueError("a prepared manual audio guard cannot be replaced")
                    continue
                connection.execute(
                    "INSERT INTO audio_refresh_manual_guards(app_user_id,profile_id,account_id,note_id,role,mutation_id,"
                    "origin,recipe_id,voice_id,field_sha256,media_sha256,request_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (*key, recording.origin, recording.recipe_id, recording.voice_id,
                     recording.field_sha256, recording.media_sha256, recording.request_sha256),
                )

    def manual_guards_for_note(self, snapshot: AudioRefreshSnapshot, note_id: int) -> dict[str, tuple[AudioRecording, ...]]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM audio_refresh_manual_guards WHERE app_user_id=? AND profile_id=? AND account_id=? AND note_id=? "
                "ORDER BY role,mutation_id", (snapshot.app_user_id, snapshot.profile_id, snapshot.account_id, note_id),
            ).fetchall()
            grouped: dict[str, list[AudioRecording]] = {}
            for row in rows:
                grouped.setdefault(str(row["role"]), []).append(_recording(row))
            return {role: tuple(records) for role, records in grouped.items()}

    @staticmethod
    def _store_recordings(
        connection: sqlite3.Connection, snapshot: AudioRefreshSnapshot, note_id: int,
        recordings: Mapping[str, AudioRecording],
    ) -> None:
        if type(note_id) is not int or note_id <= 0:
            raise ValueError("audio recording requires a positive note id")
        for role, recording in recordings.items():
            if not role or len(role) > 80:
                raise ValueError("audio recording role is invalid")
            committed = connection.execute(
                "SELECT 1 FROM anki_mutation_outcomes WHERE mutation_id=? AND app_user_id=? AND commit_state='committed'",
                (recording.mutation_id, snapshot.app_user_id),
            ).fetchone()
            if committed is None:
                raise ValueError("audio recording requires a confirmed owned local commit")
            connection.execute(
                    "INSERT INTO audio_refresh_recordings(app_user_id,profile_id,account_id,note_id,role,origin,recipe_id,voice_id,"
                    "field_sha256,media_sha256,request_sha256,mutation_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(app_user_id,profile_id,account_id,note_id,role) DO UPDATE SET origin=excluded.origin,"
                    "recipe_id=excluded.recipe_id,voice_id=excluded.voice_id,field_sha256=excluded.field_sha256,"
                    "media_sha256=excluded.media_sha256,request_sha256=excluded.request_sha256,mutation_id=excluded.mutation_id "
                    "WHERE (SELECT rowid FROM anki_mutation_outcomes WHERE mutation_id=excluded.mutation_id) "
                    ">= COALESCE((SELECT rowid FROM anki_mutation_outcomes WHERE mutation_id=audio_refresh_recordings.mutation_id),-1)",
                    (snapshot.app_user_id, snapshot.profile_id, snapshot.account_id, note_id,
                     role, recording.origin, recording.recipe_id, recording.voice_id, recording.field_sha256,
                     recording.media_sha256, recording.request_sha256, recording.mutation_id),
                )

    def _owned_item(self, connection: sqlite3.Connection, claim: AudioRefreshClaim, item: AudioRefreshItem) -> AudioRefreshItem:
        if item.job_id != claim.job.id:
            raise PermissionError("audio refresh item belongs to another job")
        return self._required_item(connection, item.job_id, item.note_id)

    @staticmethod
    def _required_item(connection: sqlite3.Connection, job_id: str, note_id: int) -> AudioRefreshItem:
        row = connection.execute("SELECT * FROM audio_refresh_items WHERE job_id=? AND note_id=?", (job_id, note_id)).fetchone()
        if row is None:
            raise LookupError("audio refresh note is not in the frozen inventory")
        return _item(row)

    def _recover_expired(self, connection: sqlite3.Connection, now: str) -> None:
        rows = connection.execute(
            "SELECT id FROM audio_refresh_jobs WHERE lease_token<>'' AND lease_expires_at<=?", (now,),
        ).fetchall()
        for row in rows:
            job_id = str(row["id"])
            connection.execute(
                "UPDATE audio_refresh_items SET generation_state=CASE WHEN mutation_id='' THEN 'pending' ELSE 'uncertain' END,"
                "reason_code='worker_lease_expired' WHERE job_id=? AND generation_state='running'", (job_id,),
            )
            connection.execute(
                "UPDATE audio_refresh_jobs SET lease_token='',lease_expires_at='',reason_code='worker_lease_expired',updated_at=? WHERE id=?",
                (now, job_id),
            )
            self._reconcile_sync(connection, job_id)
            self._settle(connection, job_id)

    def _reconcile_sync(self, connection: sqlite3.Connection, job_id: str) -> None:
        rows = connection.execute(
            "SELECT i.note_id,i.generation_state,i.planned_result_json,i.prepared_recordings_json,"
            "o.sync_state,o.sync_job_id FROM audio_refresh_items i "
            "JOIN audio_refresh_jobs j ON j.id=i.job_id JOIN anki_mutation_outcomes o "
            "ON o.mutation_id=i.mutation_id AND o.app_user_id=j.app_user_id "
            "WHERE i.job_id=? AND o.commit_state='committed'",
            (job_id,),
        ).fetchall()
        for row in rows:
            state = audio_refresh_sync_state(str(row["sync_state"]))
            if str(row["generation_state"]) in {"running", "uncertain"} and state in {"media_pending", "synchronized"}:
                planned_json = str(row["planned_result_json"])
                if not planned_json:
                    continue
                payload = json.loads(planned_json)
                counts = AudioRefreshCounts(**payload.pop("counts"))
                planned = AudioRefreshItemResult(counts=counts, **payload)
                connection.execute(
                    "UPDATE audio_refresh_items SET generation_state=?,updated_clips=?,current_clips=?,preserved_clips=?,"
                    "failed_clips=?,reason_code=? WHERE job_id=? AND note_id=?",
                    (planned.generation_state, counts.updated, counts.current, counts.preserved, counts.failed,
                     planned.reason_code, job_id, int(row["note_id"])),
                )
                connection.execute("UPDATE audio_refresh_jobs SET updated_at=? WHERE id=?", (self._now(), job_id))
            if state in {"not_required", "unknown", "pending", "media_pending", "synchronized", "blocked", "remote_state_conflict", "discarded_by_server_recovery"}:
                changed = connection.execute(
                    "UPDATE audio_refresh_items SET sync_state=?,sync_job_id=? WHERE job_id=? AND note_id=? "
                    "AND (sync_state<>? OR sync_job_id<>?)",
                    (state, str(row["sync_job_id"]), job_id, int(row["note_id"]), state, str(row["sync_job_id"])),
                ).rowcount
                if changed:
                    connection.execute("UPDATE audio_refresh_jobs SET updated_at=? WHERE id=?", (self._now(), job_id))
                if state in {"media_pending", "synchronized"} and str(row["prepared_recordings_json"]):
                    prepared = {role: AudioRecording(**value) for role, value in json.loads(str(row["prepared_recordings_json"])).items()}
                    snapshot_row = connection.execute("SELECT snapshot_json FROM audio_refresh_jobs WHERE id=?", (job_id,)).fetchone()
                    assert snapshot_row is not None
                    snapshot = AudioRefreshSnapshot(**json.loads(str(snapshot_row[0])))
                    self._store_recordings(connection, snapshot, int(row["note_id"]), prepared)
                    connection.execute(
                        "UPDATE audio_refresh_items SET prepared_recordings_json='' WHERE job_id=? AND note_id=?",
                        (job_id, int(row["note_id"])),
                    )

    def _settle(self, connection: sqlite3.Connection, job_id: str) -> AudioRefreshJob:
        job = self._required_job(connection, job_id)
        if job.cancel_requested:
            state = "cancelled"
        elif job.generation_state == "uncertain" or job.sync_state in {"unknown", "blocked", "remote_state_conflict", "discarded_by_server_recovery"}:
            state = "blocked"
        elif job.sync_state == "pending":
            state = "waiting_sync"
        elif job.total_notes is None or job.processed_notes < job.total_notes:
            state = "queued"
        elif job.sync_state == "media_pending":
            state = "waiting_sync"
        else:
            state = "completed_with_errors" if job.counts.failed else "completed"
        connection.execute("UPDATE audio_refresh_jobs SET state=?,updated_at=? WHERE id=? AND state<>?", (state, self._now(), job_id, state))
        return self._required_job(connection, job_id)

    def _required_job(self, connection: sqlite3.Connection, job_id: str) -> AudioRefreshJob:
        row = connection.execute("SELECT * FROM audio_refresh_jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise LookupError("audio refresh job was not found")
        return self._job(connection, row)

    def _job(self, connection: sqlite3.Connection, row: sqlite3.Row) -> AudioRefreshJob:
        items = connection.execute("SELECT * FROM audio_refresh_items WHERE job_id=?", (str(row["id"]),)).fetchall()
        states = {str(item["generation_state"]) for item in items}
        sync_states = {str(item["sync_state"]) for item in items}
        # Progress reads may observe newer authoritative recovery without mutating it.
        recovered = connection.execute(
            "SELECT i.note_id,o.sync_state FROM audio_refresh_items i JOIN anki_mutation_outcomes o ON o.mutation_id=i.mutation_id "
            "AND o.app_user_id=? WHERE i.job_id=? AND o.commit_state='committed'",
            (int(row["app_user_id"]), str(row["id"])),
        ).fetchall()
        if recovered:
            authoritative = {int(value["note_id"]): audio_refresh_sync_state(str(value["sync_state"])) for value in recovered}
            sync_states = {
                authoritative.get(int(item["note_id"]), str(item["sync_state"]))
                if str(item["generation_state"]) != "uncertain" else str(item["sync_state"])
                for item in items
            }
        generation = next((value for value in ("uncertain", "running", "pending", "failed") if value in states), "completed")
        if not bool(row["inventory_complete"]):
            generation = "pending"
        if bool(row["cancel_requested"]) and generation not in {"running", "uncertain"}:
            generation = "cancelled"
        sync = next((value for value in (
            "unknown", "blocked", "remote_state_conflict", "discarded_by_server_recovery", "pending", "media_pending", "synchronized",
        ) if value in sync_states), "not_required")
        return AudioRefreshJob(
            id=str(row["id"]), snapshot=AudioRefreshSnapshot(**json.loads(str(row["snapshot_json"]))),
            state=cast(AudioRefreshState, str(row["state"])), generation_state=cast(AudioGenerationState, generation),
            sync_state=cast(AudioRefreshSyncState, sync),
            counts=AudioRefreshCounts(*(sum(
                int(item[column]) for item in items if str(item["generation_state"]) in {"completed", "failed", "preserved"}
            ) for column in (
                "updated_clips", "current_clips", "preserved_clips", "failed_clips",
            ))),
            total_notes=len(items) if bool(row["inventory_complete"]) else None,
            processed_notes=sum(str(item["generation_state"]) in {"completed", "failed", "preserved"} for item in items),
            cancel_requested=bool(row["cancel_requested"]), reason_code=str(row["reason_code"]),
            created_at=str(row["created_at"]), updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _validate_snapshot(connection: sqlite3.Connection, snapshot: AudioRefreshSnapshot) -> None:
        row = connection.execute(
            "SELECT u.status,t.*,a.account_id,a.anki_runtime_id,a.anki_profile_name,a.registration_status,"
            "r.enabled AS runtime_enabled,COALESCE(p.voice_id,v.preset_id,?) AS current_voice "
            "FROM study_targets t JOIN app_users u ON u.id=t.app_user_id "
            "JOIN anki_accounts a ON a.account_id=t.anki_account_id AND a.app_user_id=t.app_user_id "
            "JOIN anki_runtimes r ON r.runtime_id=a.anki_runtime_id "
            "LEFT JOIN profile_preferences p ON p.target_id=t.target_id "
            "LEFT JOIN user_voice_preferences v ON v.app_user_id=t.app_user_id AND v.language_id='zh' WHERE t.target_id=?",
            (CHINESE_DEFAULT_VOICE.preset_id, snapshot.profile_id),
        ).fetchone()
        expected = {
            "app_user_id": snapshot.app_user_id, "account_id": snapshot.account_id,
            "anki_runtime_id": snapshot.runtime_id, "anki_profile_name": snapshot.anki_profile_name,
            "deck_name": snapshot.deck_name, "model_name": snapshot.model_name,
            "card_template_id": snapshot.card_template_id, "language_pack_id": "chinese",
            "current_voice": snapshot.voice_id, "enabled": 1, "runtime_enabled": 1,
            "status": "active", "registration_status": "registered",
        }
        if row is None or any(row[key] != value for key, value in expected.items()):
            raise AudioRefreshStoppedError("audio refresh ownership, target, or voice changed")


def _validate_reason(reason: str) -> None:
    if len(reason) > 80 or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in reason):
        raise ValueError("audio refresh reason must be a bounded content-free code")


def _item(row: sqlite3.Row) -> AudioRefreshItem:
    return AudioRefreshItem(
        job_id=str(row["job_id"]), note_id=int(row["note_id"]),
        generation_state=cast(AudioGenerationState, str(row["generation_state"])),
        sync_state=cast(AudioRefreshSyncState, str(row["sync_state"])),
        counts=AudioRefreshCounts(*(int(row[column]) for column in (
            "updated_clips", "current_clips", "preserved_clips", "failed_clips",
        ))),
        mutation_id=str(row["mutation_id"]), sync_job_id=str(row["sync_job_id"]),
        reason_code=str(row["reason_code"]), attempts=int(row["attempts"]),
    )


def _recording(row: sqlite3.Row) -> AudioRecording:
    return AudioRecording(
        origin=cast(Literal["generated", "manual", "imported"], str(row["origin"])),
        recipe_id=str(row["recipe_id"]), voice_id=str(row["voice_id"]),
        field_sha256=str(row["field_sha256"]), media_sha256=str(row["media_sha256"]),
        request_sha256=str(row["request_sha256"]), mutation_id=str(row["mutation_id"]),
    )

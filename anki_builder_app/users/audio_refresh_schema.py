"""Durable refresh inventory, claims, and exact audio provenance."""

import sqlite3


def create_audio_refresh_tables(connection: sqlite3.Connection) -> None:
    statements = (
        """
        CREATE TABLE audio_refresh_jobs (
            id TEXT PRIMARY KEY,
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            profile_id TEXT NOT NULL REFERENCES study_targets(target_id) ON DELETE CASCADE,
            snapshot_json TEXT NOT NULL,
            recipe_id TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'queued',
            inventory_complete INTEGER NOT NULL DEFAULT 0,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            reason_code TEXT NOT NULL DEFAULT '',
            lease_token TEXT NOT NULL DEFAULT '',
            lease_expires_at TEXT NOT NULL DEFAULT '',
            last_claim_sequence INTEGER NOT NULL DEFAULT 0,
            not_before_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE UNIQUE INDEX uq_audio_refresh_active_profile
        ON audio_refresh_jobs(profile_id)
        WHERE state IN ('queued','running','waiting_sync','cancel_requested','blocked')
        """,
        """
        CREATE UNIQUE INDEX uq_audio_refresh_global_claim
        ON audio_refresh_jobs((1)) WHERE lease_token <> ''
        """,
        """
        CREATE INDEX idx_audio_refresh_owner_history
        ON audio_refresh_jobs(app_user_id, profile_id, created_at DESC)
        """,
        """
        CREATE INDEX idx_audio_refresh_ready
        ON audio_refresh_jobs(state, not_before_at, last_claim_sequence)
        """,
        """
        CREATE TABLE audio_refresh_items (
            job_id TEXT NOT NULL REFERENCES audio_refresh_jobs(id) ON DELETE CASCADE,
            note_id INTEGER NOT NULL CHECK(note_id > 0),
            generation_state TEXT NOT NULL DEFAULT 'pending',
            sync_state TEXT NOT NULL DEFAULT 'not_required',
            updated_clips INTEGER NOT NULL DEFAULT 0 CHECK(updated_clips >= 0),
            current_clips INTEGER NOT NULL DEFAULT 0 CHECK(current_clips >= 0),
            preserved_clips INTEGER NOT NULL DEFAULT 0 CHECK(preserved_clips >= 0),
            failed_clips INTEGER NOT NULL DEFAULT 0 CHECK(failed_clips >= 0),
            mutation_id TEXT NOT NULL DEFAULT '',
            sync_job_id TEXT NOT NULL DEFAULT '',
            reason_code TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            planned_result_json TEXT NOT NULL DEFAULT '',
            prepared_recordings_json TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(job_id, note_id)
        )
        """,
        """
        CREATE UNIQUE INDEX uq_audio_refresh_mutation
        ON audio_refresh_items(mutation_id) WHERE mutation_id <> ''
        """,
        """
        CREATE TABLE audio_refresh_recordings (
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            profile_id TEXT NOT NULL REFERENCES study_targets(target_id) ON DELETE CASCADE,
            account_id TEXT NOT NULL,
            note_id INTEGER NOT NULL CHECK(note_id > 0),
            role TEXT NOT NULL,
            origin TEXT NOT NULL CHECK(origin IN ('generated','manual','imported')),
            recipe_id TEXT NOT NULL,
            voice_id TEXT NOT NULL,
            field_sha256 TEXT NOT NULL,
            media_sha256 TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            mutation_id TEXT NOT NULL,
            PRIMARY KEY(app_user_id, profile_id, account_id, note_id, role)
        )
        """,
        """
        CREATE TABLE audio_refresh_manual_guards (
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            profile_id TEXT NOT NULL REFERENCES study_targets(target_id) ON DELETE CASCADE,
            account_id TEXT NOT NULL,
            note_id INTEGER NOT NULL CHECK(note_id > 0),
            role TEXT NOT NULL,
            origin TEXT NOT NULL CHECK(origin='manual'),
            recipe_id TEXT NOT NULL,
            voice_id TEXT NOT NULL,
            field_sha256 TEXT NOT NULL,
            media_sha256 TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            mutation_id TEXT NOT NULL,
            PRIMARY KEY(app_user_id,profile_id,account_id,note_id,role,mutation_id)
        )
        """,
    )
    for statement in statements:
        connection.execute(statement)

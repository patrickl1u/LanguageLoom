"""Persistence schema for admin-approved user onboarding."""

from __future__ import annotations

import sqlite3


def create_onboarding_schema(connection: sqlite3.Connection) -> None:
    """Create durable approval and capability-session state."""

    connection.execute(
        """
        CREATE TABLE user_onboarding_requests (
            app_user_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'requested'
                CHECK(status IN (
                    'requested', 'approved', 'denied',
                    'configuring', 'syncing', 'completed'
                )),
            selected_language_pack_id TEXT NOT NULL DEFAULT '',
            target_id TEXT NOT NULL DEFAULT '',
            approved_by_app_user_id INTEGER,
            approved_at TEXT NOT NULL DEFAULT '',
            claim_token_hash TEXT NOT NULL DEFAULT '',
            claim_expires_at INTEGER NOT NULL DEFAULT 0,
            browser_session_hash TEXT NOT NULL DEFAULT '',
            browser_session_expires_at INTEGER NOT NULL DEFAULT 0,
            csrf_token_hash TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE,
            FOREIGN KEY(approved_by_app_user_id)
                REFERENCES app_users(id) ON DELETE SET NULL
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_user_onboarding_requests_status
        ON user_onboarding_requests(status, created_at)
        """
    )

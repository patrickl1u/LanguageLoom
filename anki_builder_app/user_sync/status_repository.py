"""SQLite status reads without queue claims or Anki side effects."""

from anki_builder_app.users.sqlite_base import SqliteRepository
from .status import UserSyncStatus


class SqliteUserSyncStatusReader(SqliteRepository):
    def read(
        self, *, provider: str, subject: str, mutation_id: str | None
    ) -> UserSyncStatus | None:
        with self.connection() as connection:
            connection.execute("BEGIN")
            owner = connection.execute(
                """
                SELECT u.id, a.registration_status, a.sync_status, a.last_sync_error
                FROM external_identities AS i
                JOIN app_users AS u ON u.id = i.app_user_id AND u.status = 'active'
                LEFT JOIN anki_accounts AS a ON a.app_user_id = u.id
                WHERE i.provider = ? AND i.provider_subject = ?
                """, (provider, subject),
            ).fetchone()
            if owner is None:
                return None if mutation_id is not None else UserSyncStatus("not_connected")
            if mutation_id is not None:
                receipt = connection.execute(
                    """
                    SELECT m.sync_state, m.commit_state, q.status, q.error_text
                    FROM anki_mutation_outcomes AS m
                    LEFT JOIN anki_user_sync_queue AS q
                      ON q.id = m.sync_job_id AND q.app_user_id = m.app_user_id
                    WHERE m.app_user_id = ? AND m.mutation_id = ?
                    """, (owner["id"], mutation_id),
                ).fetchone()
                if receipt is None:
                    return None
                state = str(receipt["sync_state"])
                if receipt["commit_state"] == "armed":
                    state = "pending"
                return UserSyncStatus(
                    state, mutation_id,
                    retrying=receipt["status"] == "pending" and bool(receipt["error_text"]),
                )
            if owner["registration_status"] not in {"registered", "syncing"}:
                return UserSyncStatus("not_connected")
            state = str(owner["sync_status"])
            state = {"succeeded": "synchronized", "running": "pending", "failed": "blocked"}.get(state, state)
            return UserSyncStatus(state, retrying=state in {"pending", "media_pending"} and bool(owner["last_sync_error"]))

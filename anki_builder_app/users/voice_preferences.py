"""Read-only legacy voice seed used to initialize profile preferences."""

from .sqlite_base import SqliteRepository


class SqliteVoicePreferenceRepository(SqliteRepository):
    def get(self, app_user_id: int, language_id: str) -> str | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT preset_id FROM user_voice_preferences WHERE app_user_id = ? AND language_id = ?",
                (app_user_id, language_id),
            ).fetchone()
        return str(row[0]) if row is not None else None

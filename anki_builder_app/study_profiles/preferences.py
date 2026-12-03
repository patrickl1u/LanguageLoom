"""Canonical profile preferences; difficulty remains owned by study targets."""

from dataclasses import dataclass
from typing import Literal

from anki_builder_app.users.sqlite_base import SqliteRepository

ChineseDisplayMode = Literal["both", "simplified", "traditional"]


@dataclass(frozen=True, slots=True)
class ProfilePreferences:
    voice_id: str
    chinese_display: ChineseDisplayMode = "both"
    revision: int = 0


class SqliteProfilePreferenceRepository(SqliteRepository):
    def get(self, target_id: str) -> ProfilePreferences | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT voice_id, chinese_display, revision FROM profile_preferences WHERE target_id = ?",
                (target_id,),
            ).fetchone()
        return ProfilePreferences(*row) if row is not None else None

    def save(self, target_id: str, preferences: ProfilePreferences) -> None:
        with self.connection() as connection:
            connection.execute(
                "INSERT INTO profile_preferences (target_id, voice_id, chinese_display, revision) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(target_id) DO UPDATE SET "
                "voice_id = excluded.voice_id, chinese_display = excluded.chinese_display, "
                "revision = excluded.revision",
                (
                    target_id,
                    preferences.voice_id,
                    preferences.chinese_display,
                    preferences.revision,
                ),
            )
            self.commit(connection)

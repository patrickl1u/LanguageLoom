"""SQLite adapter for canonical study targets and selections."""

from __future__ import annotations

import sqlite3

from anki_builder_app.users.sqlite_base import SqliteRepository
from anki_builder_app.users.sqlite_rows import required_text

from .models import StudyTarget
from .sqlite_rows import optional_int_text, target_from_row


class SqliteStudyTargetRepository(SqliteRepository):
    """Persist study targets, language defaults, and active selections."""

    def upsert_target(self, target: StudyTarget) -> StudyTarget:
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT app_user_id, anki_account_id
                FROM study_targets
                WHERE target_id = ?
                """,
                (required_text(target.target_id, "target id"),),
            ).fetchone()
            if existing is not None and (
                existing["app_user_id"] != target.app_user_id
                or str(existing["anki_account_id"]) != target.anki_account_id
            ):
                if owns_transaction:
                    connection.rollback()
                raise PermissionError(
                    f"study target ownership cannot be changed: {target.target_id}"
                )
            if target.default_for_language and target.enabled:
                _clear_language_default(connection, target)
            connection.execute(
                """
                INSERT INTO study_targets (
                    target_id, app_user_id, anki_account_id, display_name,
                    source_language, target_language, language_pack_id,
                    card_template_id, deck_name, lookup_deck_name, model_name,
                    enabled, default_for_language, guild_id, channel_id,
                    example_difficulty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_id) DO UPDATE SET
                    app_user_id = excluded.app_user_id,
                    anki_account_id = excluded.anki_account_id,
                    display_name = excluded.display_name,
                    source_language = excluded.source_language,
                    target_language = excluded.target_language,
                    language_pack_id = excluded.language_pack_id,
                    card_template_id = excluded.card_template_id,
                    deck_name = excluded.deck_name,
                    lookup_deck_name = excluded.lookup_deck_name,
                    model_name = excluded.model_name,
                    enabled = excluded.enabled,
                    default_for_language = excluded.default_for_language,
                    guild_id = excluded.guild_id,
                    channel_id = excluded.channel_id,
                    example_difficulty = excluded.example_difficulty,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    required_text(target.target_id, "target id"),
                    target.app_user_id,
                    required_text(target.anki_account_id, "Anki account id"),
                    required_text(target.display_name, "target display name"),
                    required_text(target.source_language, "source language"),
                    target.target_language.strip(),
                    required_text(target.language_pack_id, "language pack id"),
                    required_text(target.card_template_id, "card template id"),
                    required_text(target.deck_name, "deck name"),
                    target.lookup_deck_name.strip(),
                    required_text(target.model_name, "model name"),
                    int(target.enabled),
                    int(target.default_for_language),
                    optional_int_text(target.guild_id),
                    optional_int_text(target.channel_id),
                    target.example_difficulty,
                ),
            )
            row = connection.execute(
                "SELECT * FROM study_targets WHERE target_id = ?",
                (target.target_id,),
            ).fetchone()
            self.commit(connection)
        return target_from_row(row)

    def set_example_difficulty(self, target_id: str, difficulty: str) -> None:
        if difficulty not in {"beginner", "advanced"}:
            raise ValueError("Unsupported example difficulty.")
        with self.connection() as connection:
            result = connection.execute(
                "UPDATE study_targets SET example_difficulty = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE target_id = ? AND enabled = 1",
                (difficulty, target_id),
            )
            if result.rowcount != 1:
                raise LookupError("Enabled study profile not found.")
            self.commit(connection)

    def target_by_id(self, target_id: str) -> StudyTarget | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM study_targets WHERE target_id = ? LIMIT 1",
                (target_id.strip(),),
            ).fetchone()
        return target_from_row(row) if row is not None else None

    def targets_for_user(self, app_user_id: int) -> list[StudyTarget]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM study_targets
                WHERE app_user_id = ? AND enabled = 1
                ORDER BY language_pack_id, default_for_language DESC,
                         display_name, target_id
                """,
                (int(app_user_id),),
            ).fetchall()
        return [target_from_row(row) for row in rows]

    def list_targets(
        self,
        *,
        include_disabled: bool = False,
    ) -> list[StudyTarget]:
        where = "" if include_disabled else "WHERE enabled = 1"
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM study_targets
                {where}
                ORDER BY app_user_id IS NOT NULL, app_user_id,
                         language_pack_id, default_for_language DESC,
                         display_name, target_id
                """
            ).fetchall()
        return [target_from_row(row) for row in rows]

    def set_default_target(self, target_id: str) -> None:
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM study_targets "
                "WHERE target_id = ? AND enabled = 1",
                (target_id.strip(),),
            ).fetchone()
            if row is None:
                if owns_transaction:
                    connection.rollback()
                raise LookupError(f"enabled study target not found: {target_id}")
            target = target_from_row(row)
            _clear_language_default(connection, target)
            connection.execute(
                """
                UPDATE study_targets
                SET default_for_language = 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE target_id = ?
                """,
                (target.target_id,),
            )
            self.commit(connection)

    def delete_targets(self, target_ids: tuple[str, ...]) -> None:
        cleaned = tuple(
            target_id.strip() for target_id in target_ids if target_id.strip()
        )
        if not cleaned:
            return
        placeholders = ", ".join("?" for _ in cleaned)
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            groups = connection.execute(
                f"""
                SELECT DISTINCT app_user_id, language_pack_id
                FROM study_targets
                WHERE target_id IN ({placeholders})
                  AND app_user_id IS NOT NULL
                """,
                cleaned,
            ).fetchall()
            connection.execute(
                f"DELETE FROM study_targets "
                f"WHERE target_id IN ({placeholders})",
                cleaned,
            )
            for app_user_id, language_pack_id in groups:
                has_default = connection.execute(
                    """
                    SELECT 1 FROM study_targets
                    WHERE app_user_id = ? AND language_pack_id = ?
                      AND enabled = 1 AND default_for_language = 1
                    LIMIT 1
                    """,
                    (app_user_id, language_pack_id),
                ).fetchone()
                if has_default is not None:
                    continue
                replacement = connection.execute(
                    """
                    SELECT target_id FROM study_targets
                    WHERE app_user_id = ? AND language_pack_id = ?
                      AND enabled = 1
                    ORDER BY target_id LIMIT 1
                    """,
                    (app_user_id, language_pack_id),
                ).fetchone()
                if replacement is not None:
                    connection.execute(
                        """
                        UPDATE study_targets
                        SET default_for_language = 1,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE target_id = ?
                        """,
                        (str(replacement[0]),),
                    )
            self.commit(connection)

    def delete_targets_for_user(self, app_user_id: int) -> tuple[str, ...]:
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT target_id FROM study_targets
                WHERE app_user_id = ?
                ORDER BY target_id
                """,
                (int(app_user_id),),
            ).fetchall()
            connection.execute(
                "DELETE FROM study_targets WHERE app_user_id = ?",
                (int(app_user_id),),
            )
            self.commit(connection)
        return tuple(str(row[0]) for row in rows)

    def select_target(self, app_user_id: int, target_id: str) -> None:
        with self.connection() as connection:
            target = connection.execute(
                """
                SELECT app_user_id, enabled FROM study_targets
                WHERE target_id = ?
                """,
                (target_id.strip(),),
            ).fetchone()
            if target is None:
                raise LookupError(f"study target not found: {target_id}")
            if target["app_user_id"] not in (
                None,
                int(app_user_id),
            ) or not bool(target["enabled"]):
                raise PermissionError(
                    f"study target not available to user: {target_id}"
                )
            connection.execute(
                """
                INSERT INTO study_target_selections (app_user_id, target_id)
                VALUES (?, ?)
                ON CONFLICT(app_user_id) DO UPDATE SET
                    target_id = excluded.target_id,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (int(app_user_id), target_id.strip()),
            )
            self.commit(connection)

    def selected_target(self, app_user_id: int) -> StudyTarget | None:
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT t.*
                FROM study_target_selections s
                JOIN study_targets t ON t.target_id = s.target_id
                WHERE s.app_user_id = ? AND t.enabled = 1
                LIMIT 1
                """,
                (int(app_user_id),),
            ).fetchone()
        return target_from_row(row) if row is not None else None

    def clear_selection(self, app_user_id: int) -> None:
        with self.connection() as connection:
            connection.execute(
                "DELETE FROM study_target_selections WHERE app_user_id = ?",
                (int(app_user_id),),
            )
            self.commit(connection)


def _clear_language_default(
    connection: sqlite3.Connection,
    target: StudyTarget,
) -> None:
    if target.app_user_id is None:
        connection.execute(
            """
            UPDATE study_targets
            SET default_for_language = 0,
                updated_at = CURRENT_TIMESTAMP
            WHERE app_user_id IS NULL
              AND language_pack_id = ?
              AND target_id <> ?
            """,
            (target.language_pack_id, target.target_id),
        )
        return
    connection.execute(
        """
        UPDATE study_targets
        SET default_for_language = 0,
            updated_at = CURRENT_TIMESTAMP
        WHERE app_user_id = ?
          AND language_pack_id = ?
          AND target_id <> ?
        """,
        (
            target.app_user_id,
            target.language_pack_id,
            target.target_id,
        ),
    )

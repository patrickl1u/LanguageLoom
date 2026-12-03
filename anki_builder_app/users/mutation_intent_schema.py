"""Schema guard for globally exclusive in-flight Anki mutation intents."""

from __future__ import annotations

import sqlite3


MUTATION_INTENT_INDEX = "idx_anki_mutation_outcomes_user_armed"


def add_mutation_intent_fence(connection: sqlite3.Connection) -> None:
    """Reject ambiguous legacy state, then enforce one armed intent per user."""

    duplicate = connection.execute(
        """
        SELECT app_user_id
        FROM anki_mutation_outcomes
        WHERE commit_state = 'armed'
          AND sync_state <> 'discarded_by_server_recovery'
        GROUP BY app_user_id
        HAVING COUNT(*) > 1
        LIMIT 1
        """
    ).fetchone()
    if duplicate is not None:
        raise RuntimeError(
            "cannot install the mutation-intent fence while a user has "
            "multiple unresolved armed mutations"
        )
    connection.execute(
        f"""
        CREATE UNIQUE INDEX {MUTATION_INTENT_INDEX}
        ON anki_mutation_outcomes(app_user_id)
        WHERE commit_state = 'armed'
          AND sync_state <> 'discarded_by_server_recovery'
        """
    )

"""Schema migration for durable Anki mutation postconditions."""

from __future__ import annotations

import sqlite3


MUTATION_POSTCONDITION_JOB_INDEX = (
    "idx_anki_mutation_outcomes_sync_job"
)


def add_mutation_postconditions(connection: sqlite3.Connection) -> None:
    """Persist versioned post-sync proof envelopes on mutation outcomes."""

    connection.execute(
        """
        ALTER TABLE anki_mutation_outcomes
        ADD COLUMN postcondition_json TEXT NOT NULL DEFAULT ''
        """
    )
    connection.execute(
        f"""
        CREATE INDEX {MUTATION_POSTCONDITION_JOB_INDEX}
        ON anki_mutation_outcomes(sync_job_id)
        """
    )

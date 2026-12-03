"""Async admission for dictionary workers, independent of Anki waits."""

from __future__ import annotations

from .config import LookupWorkConfig
from .fair import FairWorkExecutor


class LookupExecutor(FairWorkExecutor):
    """One event-loop owner, bounded queue, and no worker spent waiting for admission."""

    def __init__(self, config: LookupWorkConfig) -> None:
        super().__init__(
            config,
            lane_name="lookup",
            busy_message="Dictionary lookup capacity is full; retry shortly.",
        )

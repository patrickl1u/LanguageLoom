"""Named provider and mutation execution lanes."""

from __future__ import annotations

from .config import MutationWorkConfig, ProviderWorkConfig
from .fair import FairWorkExecutor


class ProviderExecutor(FairWorkExecutor):
    """Bound provider work so model/network waits cannot consume control threads."""

    def __init__(self, config: ProviderWorkConfig) -> None:
        super().__init__(
            config,
            lane_name="provider",
            busy_message="Provider capacity is full; retry shortly.",
        )


class MutationExecutor(FairWorkExecutor):
    """Bound active and waiting user mutations by the configured limits."""

    def __init__(self, config: MutationWorkConfig) -> None:
        super().__init__(
            config,
            lane_name="mutation",
            busy_message="A card operation is already active or waiting; retry shortly.",
        )

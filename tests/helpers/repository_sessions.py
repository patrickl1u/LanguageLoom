"""Repository-session test doubles."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator


class FixedRepositorySessions:
    """Open one fixed repository while recording session ownership."""

    def __init__(self, repository: object) -> None:
        self.repository = repository
        self.open_count = 0

    @contextmanager
    def open(self) -> Iterator[object]:
        self.open_count += 1
        yield self.repository

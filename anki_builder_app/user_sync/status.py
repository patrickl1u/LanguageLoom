"""Read-only synchronization status, independent of Anki runtime admission."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class UserSyncStatus:
    """Content-free status of an account or one owner-bound mutation."""

    state: str
    mutation_id: str = ""
    retrying: bool = False

    @property
    def pending(self) -> bool:
        return self.state in {"pending", "media_pending"}


class UserSyncStatusReader(Protocol):
    def read(
        self, *, provider: str, subject: str, mutation_id: str | None
    ) -> UserSyncStatus | None: ...


@dataclass(frozen=True, slots=True)
class UserSyncStatusService:
    reader: UserSyncStatusReader

    def for_discord_user(
        self, user_id: int, *, mutation_id: str | None = None
    ) -> UserSyncStatus | None:
        """Resolve ownership on every read, including after queue coalescing."""

        if user_id <= 0 or (mutation_id is not None and not mutation_id.strip()):
            raise ValueError("sync status requires an owner and a nonempty mutation id")
        return self.reader.read(
            provider="discord", subject=str(user_id), mutation_id=mutation_id
        )

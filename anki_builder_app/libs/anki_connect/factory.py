"""Factory for real or fake Anki clients."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.external.http import ExternalHttpClient

from .client import AnkiConnectClient, AnkiConnectSettings
from .fake_client import FakeAnkiConnectClient
from .models import CARD_DUE_BATCH_SIZE, ExistingNote, MediaStoreReceipt


class AnkiClientProtocol(Protocol):
    """Protocol shared by real and fake Anki clients."""

    def invoke(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any: ...
    def find_cards(self, query: str) -> list[int]: ...
    def set_card_due_values(self, due_by_card_id: dict[int, int], *, batch_size: int = CARD_DUE_BATCH_SIZE) -> int: ...
    def ensure_ready(
        self,
        deck_name: str,
        model_name: str,
        required_fields: Iterable[str],
    ) -> None: ...
    def store_media_file(self, asset: MediaAsset) -> MediaStoreReceipt: ...
    def store_media_path(
        self, path: Path, filename: str | None = None
    ) -> MediaStoreReceipt: ...
    def store_media_data(self, filename: str, data: str) -> MediaStoreReceipt: ...
    def store_media_batch(
        self, entries: Iterable[tuple[str, bytes]]
    ) -> list[MediaStoreReceipt]: ...
    def retrieve_media_file(self, filename: str) -> bytes | None: ...
    def build_note_index(
        self,
        deck_name: str,
        model_name: str,
        note_key_field: str,
    ) -> dict[str, ExistingNote]: ...
    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None: ...
    def ensure_note_cards(
        self,
        note_id: int,
        *,
        expected_model_name: str,
        note_key_field: str,
        expected_note_key: str,
    ) -> list[int]: ...
    def note_card_ids(self, note_id: int) -> list[int]: ...
    def notes_info(self, note_ids: list[int]) -> list[dict[str, Any]]: ...
    def cards_info(self, card_ids: list[int]) -> list[dict[str, Any]]: ...
    def add_tags(self, note_id: int, tags: Iterable[str]) -> None: ...
    def remove_tags(self, note_ids: Iterable[int], tags: Iterable[str]) -> None: ...
    def change_deck(self, card_ids: list[int], deck_name: str) -> None: ...
    def suspend_cards(self, card_ids: list[int]) -> int: ...
    def unsuspend_cards(self, card_ids: list[int]) -> int: ...
    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]: ...
    def can_add_notes(self, notes: list[dict[str, Any]]) -> list[bool]: ...
    def add_notes(self, notes: list[dict[str, Any]]) -> list[int | None]: ...
    def delete_notes(self, note_ids: list[int]) -> None: ...
    def sync_full(self) -> None: ...


@dataclass(frozen=True, slots=True)
class AnkiClientFactory:
    """Create real or fake Anki clients based on environment mode."""

    settings: AnkiConnectSettings
    http_client: ExternalHttpClient
    dry_run: bool

    def create(self) -> AnkiClientProtocol:
        """Return a new Anki client for one workflow operation."""
        if self.dry_run:
            return FakeAnkiConnectClient(url=self.settings.url)
        return AnkiConnectClient(self.settings, self.http_client)


@dataclass(frozen=True, slots=True)
class AnkiClientFactoryBuilder:
    """Bind application transport policy to endpoint-scoped client factories."""

    timeout_seconds: float
    http_client: ExternalHttpClient
    dry_run: bool

    def for_url(self, url: str) -> AnkiClientFactory:
        """Return an explicit client factory for one validated endpoint."""

        return AnkiClientFactory(
            AnkiConnectSettings(url, self.timeout_seconds),
            self.http_client,
            dry_run=self.dry_run,
        )

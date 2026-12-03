"""AnkiConnect infrastructure adapter exports."""

from anki_builder_app.deck_content.models import MediaAsset
from anki_builder_app.deck_content.schema import DEFAULT_REQUIRED_MODEL_FIELDS

from .client import (
    AnkiConnectClient,
    AnkiConnectError,
    AnkiConnectSettings,
    MediaStoreRecoveryRequiredError,
    escape_anki_query_value,
)
from .factory import AnkiClientFactory, AnkiClientFactoryBuilder, AnkiClientProtocol
from .fake_client import FakeAnkiConnectClient
from .models import ExistingNote, MediaStoreAttemptOutcome, MediaStoreReceipt
from .repository import AnkiNoteRepository

__all__ = [
    "AnkiClientFactory",
    "AnkiClientFactoryBuilder",
    "AnkiClientProtocol",
    "AnkiConnectClient",
    "AnkiConnectError",
    "AnkiConnectSettings",
    "AnkiNoteRepository",
    "DEFAULT_REQUIRED_MODEL_FIELDS",
    "ExistingNote",
    "FakeAnkiConnectClient",
    "MediaAsset",
    "MediaStoreAttemptOutcome",
    "MediaStoreReceipt",
    "MediaStoreRecoveryRequiredError",
    "escape_anki_query_value",
]

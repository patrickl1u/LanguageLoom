"""Configured Kaikki Wiktionary access for Chinese dictionary data."""

from __future__ import annotations

import json
import logging
import threading
import urllib.parse
from dataclasses import dataclass

from anki_builder_app.content.dictionaries.entry_cache import DictionaryEntryCache
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureCode,
    ExternalCallFailureKind,
    external_call_failure_details,
)
from anki_builder_app.external.http import (
    ExternalHttpClient,
    ExternalHttpRequest,
    ExternalHttpResponse,
)


logger = logging.getLogger(__name__)
KAIKKI_PROVIDER_ID = "kaikki_chinese"
KAIKKI_USER_AGENT = "ChineseAnkiBuilder/0.2"


@dataclass(frozen=True)
class KaikkiSettings:
    """Shared runtime settings for Kaikki HTTP sources."""

    verify_ssl: bool
    timeout_seconds: float

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("Kaikki timeout_seconds must be greater than zero")


class ChineseKaikkiSource:
    """Fetch and cache Chinese Kaikki JSONL entries."""

    def __init__(self, settings: KaikkiSettings, http_client: ExternalHttpClient) -> None:
        self._settings = settings
        self._http_client = http_client
        self._entry_cache = DictionaryEntryCache()
        self._lock = threading.RLock()
        self._ssl_warning_printed = False

    def fetch_entries(self, term: str) -> list[dict]:
        """Return cached Kaikki entries for a term."""

        try:
            return self._entry_cache.get(term, lambda: self._load_entries(term))
        except ExternalCallError as exc:
            self._record_failure(term, exc)
            return []

    def _load_entries(self, term: str) -> list[dict]:
        response = self._fetch_jsonl(term)
        payload = response.decode_text(encoding="utf-8", errors="replace")
        if response.status_code == 404 or not payload.strip():
            return []
        return _parse_jsonl(payload, term=term)

    def _fetch_jsonl(self, term: str) -> ExternalHttpResponse:
        """Return the Kaikki JSONL response for a term."""

        return self._http_client.execute(
            ExternalHttpRequest(
                provider_id=KAIKKI_PROVIDER_ID,
                operation="dictionary_lookup",
                method="GET",
                url=kaikki_jsonl_url(term),
                timeout_seconds=self._settings.timeout_seconds,
                accepted_statuses=frozenset({200, 404}),
                headers={"User-Agent": KAIKKI_USER_AGENT},
                verify_ssl=self._settings.verify_ssl,
            )
        )

    def html_url(self, term: str) -> str:
        """Return the human-readable Kaikki page URL for a Chinese term."""

        return kaikki_html_url(term)

    def _record_failure(self, term: str, error: ExternalCallError) -> None:
        details = external_call_failure_details(error) | {"term": term}
        logger.warning("Kaikki Chinese lookup failed", extra=details)
        if error.failure_code is not ExternalCallFailureCode.TLS_VERIFICATION_FAILED:
            return
        with self._lock:
            if self._ssl_warning_printed:
                return
            self._ssl_warning_printed = True
        logger.warning(
            "Set KAIKKI_VERIFY_SSL=false only if insecure Kaikki HTTPS fetches are acceptable"
        )


def _parse_jsonl(payload: str, *, term: str) -> list[dict]:
    try:
        rows = [json.loads(line) for line in payload.splitlines() if line.strip()]
    except (TypeError, ValueError) as exc:
        raise ExternalCallError(
            provider_id=KAIKKI_PROVIDER_ID,
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"Kaikki Chinese lookup returned invalid JSONL for {term!r}",
            retryable=False,
        ) from exc
    if any(not isinstance(row, dict) for row in rows):
        raise ExternalCallError(
            provider_id=KAIKKI_PROVIDER_ID,
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"Kaikki Chinese lookup returned non-object JSONL for {term!r}",
            retryable=False,
        )
    return rows


def kaikki_jsonl_url(term: str) -> str:
    """Return the Kaikki JSONL URL for a Chinese term."""

    query, first, first_two = _encoded_path_parts(term)
    return f"https://kaikki.org/dictionary/Chinese/meaning/{first}/{first_two}/{query}.jsonl"


def kaikki_html_url(term: str) -> str:
    """Return the human-readable Kaikki page URL for a Chinese term."""

    query, first, first_two = _encoded_path_parts(term)
    return f"https://kaikki.org/dictionary/Chinese/meaning/{first}/{first_two}/{query}.html"


def _encoded_path_parts(term: str) -> tuple[str, str, str]:
    query = urllib.parse.quote(term, safe="")
    first = urllib.parse.quote(term[:1], safe="")
    first_two = urllib.parse.quote(term[:2] if len(term) >= 2 else term[:1], safe="")
    return query, first, first_two

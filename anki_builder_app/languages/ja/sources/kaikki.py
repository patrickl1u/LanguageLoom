"""Configured Kaikki source adapter for Japanese dictionary data."""

from __future__ import annotations

import json
import logging
import urllib.parse
from typing import Any

from anki_builder_app.content.dictionaries.entry_cache import DictionaryEntryCache
from anki_builder_app.content.dictionaries.kaikki import KaikkiSettings
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
    external_call_failure_details,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.languages.ja.analysis.text import is_kana
from anki_builder_app.languages.ja.sources.entry_access import entry_with_source
from anki_builder_app.languages.ja.sources.labels import SOURCE_KAIKKI

logger = logging.getLogger(__name__)
KAIKKI_PROVIDER_ID = "kaikki_japanese"
KAIKKI_USER_AGENT = "AnkiBuilderJapanese/0.1"


class JapaneseKaikkiSource:
    """Fetch, normalize, and cache Japanese Kaikki entries."""

    def __init__(self, settings: KaikkiSettings, http_client: ExternalHttpClient) -> None:
        self._settings = settings
        self._http_client = http_client
        self._entry_cache = DictionaryEntryCache()

    def fetch_entries(self, term: str) -> list[dict[str, Any]]:
        """Return Japanese entries, following Kaikki soft redirects."""

        entries = self.normalized_entries(term)
        redirect_target = soft_redirect_target(entries)
        if redirect_target and redirect_target != term:
            redirected = self.normalized_entries(redirect_target)
            if redirected:
                for entry in redirected:
                    entry["_matched_term"] = term
                    if not is_kana(term):
                        entry["_display_word"] = term
                return redirected
        return entries

    def normalized_entries(self, term: str) -> list[dict[str, Any]]:
        """Return cached Kaikki JSONL entries tagged as Japanese."""

        cleaned = term.strip()
        if not cleaned:
            return []
        try:
            return self._entry_cache.get(
                cleaned, lambda: self._load_entries(cleaned)
            )
        except ExternalCallError as exc:
            logger.warning(
                "Kaikki Japanese lookup failed",
                extra=external_call_failure_details(exc) | {"term": cleaned},
            )
            return []

    def _load_entries(self, term: str) -> list[dict[str, Any]]:
        response = self._http_client.execute(
            ExternalHttpRequest(
                provider_id=KAIKKI_PROVIDER_ID,
                operation="dictionary_lookup",
                method="GET",
                url=jsonl_url(term),
                timeout_seconds=self._settings.timeout_seconds,
                accepted_statuses=frozenset({200, 404}),
                headers={"User-Agent": KAIKKI_USER_AGENT},
                verify_ssl=self._settings.verify_ssl,
            )
        )
        payload = response.decode_text(encoding="utf-8", errors="replace")
        if response.status_code == 404 or not payload.strip():
            return []
        return [
            entry_with_source(row, SOURCE_KAIKKI)
            for row in _parse_jsonl(payload, term=term)
            if row.get("lang_code") == "ja" or row.get("lang") == "Japanese"
        ]

    def html_url(self, term: str) -> str:
        """Return the human-readable Kaikki page URL for a Japanese term."""

        return html_url(term)


def soft_redirect_target(entries: list[dict[str, Any]]) -> str:
    """Return the redirect target when every Kaikki entry is a soft redirect."""

    if not entries:
        return ""
    if any(str(entry.get("pos") or "").casefold() != "soft-redirect" for entry in entries):
        return ""
    for entry in entries:
        redirects = entry.get("redirects") or []
        if redirects:
            return str(redirects[0]).strip()
        redirect = str(entry.get("redirect") or "").strip()
        if redirect:
            return redirect
    return ""


def _parse_jsonl(payload: str, *, term: str) -> list[dict[str, Any]]:
    try:
        rows = [json.loads(line) for line in payload.splitlines() if line.strip()]
    except (TypeError, ValueError) as exc:
        raise ExternalCallError(
            provider_id=KAIKKI_PROVIDER_ID,
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"Kaikki Japanese lookup returned invalid JSONL for {term!r}",
            retryable=False,
        ) from exc
    if any(not isinstance(row, dict) for row in rows):
        raise ExternalCallError(
            provider_id=KAIKKI_PROVIDER_ID,
            operation="dictionary_lookup",
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"Kaikki Japanese lookup returned non-object JSONL for {term!r}",
            retryable=False,
        )
    return rows


def jsonl_url(term: str) -> str:
    """Return the Kaikki JSONL URL for a Japanese term."""

    query, first, first_two = _encoded_path_parts(term)
    return f"https://kaikki.org/dictionary/Japanese/meaning/{first}/{first_two}/{query}.jsonl"


def html_url(term: str) -> str:
    """Return the human-readable Kaikki page URL for a Japanese term."""

    query, first, first_two = _encoded_path_parts(term)
    return f"https://kaikki.org/dictionary/Japanese/meaning/{first}/{first_two}/{query}.html"


def _encoded_path_parts(term: str) -> tuple[str, str, str]:
    query = urllib.parse.quote(term, safe="")
    first = urllib.parse.quote(term[:1], safe="")
    first_two = urllib.parse.quote(term[:2] if len(term) >= 2 else term[:1], safe="")
    return query, first, first_two
